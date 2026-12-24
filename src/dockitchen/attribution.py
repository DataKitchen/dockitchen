"""Paid attribution (0.6.2): one model call after a writing step matches each of its changes to the review point or
comment that asked for it, or flags it "No point or comment asked for this".

It builds on the free causes (changes.step_changes, 0.6.1): only a change no free cause explains is sent, so an apply
step that applied one point, or a revise whose every change sits on a commented paragraph, makes no call.

Settings: the workspace's `defaults.attribution`, off by default:

    defaults:
      attribution: true                    # or a mapping:
      attribution: {on: true, model: anthropic:claude-haiku-4-5}

The model: `attribution.model` (a cheaper one), else the workspace's review model (the `reviewer` role,
backends.resolve_model).

Which steps (`wants`): an `apply-review` step, and a `revise` or `rewrite` that applied comments. `calls` is what a
plan counts for one: 1 when attribution is on, else 0. Replay, loop and branch plans add these to what they show
(`replay.plan_*`, `loops.plan_loop`, `branches.plan_branch`: `attribution_calls`); a call is skipped when the free
causes explain every change, so a plan's count is the most it makes.

When: after the step commits, outside the busy lock. On a server, when a job that ran such steps settles, the
executor queues an `attribute` job on no document (`dockitchen attribute <doc> <steps> --after-job`), asked by the
same person on the same backend: it passes the daily budget and the monthly API cap at submit and at claim like every
job, its calls count in the person's usage and its cost in the job's `cost_usd`. A budget or the cap that refuses it
stores `failed` with the reason, so the canvas offers Retry. Without a server, a job's worker (jobs.run) runs it after
the job has let go of the document, and a step command at a terminal after its commit (engine/cli.main). Retry:
`dockitchen attribute <doc> <step>`, or the app's `POST /api/docs/<doc>/attribution` (the same kind of job).

Kept per run, never committed: `<doc>/.state/attribution/<step>/<run>.json`
`{state: matching | done | failed, step, run, model, calls, error?, changes: [{para, kind, refs: [...]}]}`.
`status` is what the canvas shows: off, matching, failed (with Retry) or done; a `matching` that has not finished
within STALE seconds reads as failed, so Retry is offered.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Optional

STALE = 15 * 60          # seconds after which a match that never finished reads as failed
ACTIONS = ("apply-review", "revise", "rewrite")
TEXT_MAX = 1500          # characters of one paragraph's old or new text sent in the prompt
NONE_LINE = "No point or comment asked for this"

SYSTEM = ("You match each change an editor made to a document to the review point or reader comment that asked for "
          "it. You see the points and comments the editor was given, then each change with its text before and "
          "after. A change can answer more than one. When nothing in the list asked for a change, say none: do not "
          "guess. Answer only in the format asked for.")


class AttributionError(Exception):
    """Attribution cannot run (it is off, or the step has nothing to match)."""


# -- settings -----------------------------------------------------------------------------------------------------

def config() -> dict:
    """{"on": bool, "model": str | None (the configured one, before the review model)}."""
    from dockitchen.workspace import current
    s = current()
    raw = (s.defaults.get("attribution") if s is not None else None)
    if isinstance(raw, bool):
        return {"on": raw, "model": None}
    if isinstance(raw, dict):
        return {"on": bool(raw.get("on", True)), "model": str(raw["model"]) if raw.get("model") else None}
    return {"on": False, "model": None}


def enabled() -> bool:
    try:
        return config()["on"]
    except Exception:  # noqa: BLE001 - a workspace that does not read: attribution is off
        return False


def model() -> str:
    """The model of the matching call: `defaults.attribution.model`, else the review model."""
    from dockitchen.backends import configured_model, resolve_model
    return config()["model"] or configured_model("reviewer") or resolve_model("reviewer")


def wants(doc: str, st) -> bool:
    """Does `st` get a matching call: an apply-review step, or a revise or rewrite that applied comments."""
    if st is None or st.action not in ACTIONS:
        return False
    if st.action == "apply-review":
        return True
    from dockitchen import changes
    return bool(changes.comments_used(doc, st))


def calls(doc: str, st) -> int:
    """The calls a plan counts for one run of `st`: 1 when attribution is on and the step wants one."""
    return 1 if enabled() and wants(doc, st) else 0


# -- the stored result, per run -----------------------------------------------------------------------------------

def path(doc: str, step: str, run: str) -> Path:
    from dockitchen.engine.config import doc_paths
    return doc_paths(doc).root / ".state" / "attribution" / step / f"{run}.json"


def _write(p: Path, data: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def read(doc: str, step: str, run: Optional[str] = None) -> Optional[dict]:
    """The stored result for `run` (default: the step's latest run), or None."""
    if run is None:
        from dockitchen.engine.store import latest_run
        r = latest_run(doc, step)
        if r is None:
            return None
        run = r.name
    p = path(doc, step, run)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    data["_age"] = time.time() - p.stat().st_mtime
    return data


def status(doc: str, st) -> Optional[dict]:
    """What the canvas shows for `st`'s latest run: {state: off | matching | failed | done, error?, model?}, or None
    for a step that gets no matching. A result already there shows even when attribution is off now."""
    from dockitchen.engine.store import latest_run
    if st is None or st.action not in ACTIONS:
        return None
    run = latest_run(doc, st.id)
    if run is None:
        return None
    got = read(doc, st.id, run.name)
    if got is not None and got.get("state") == "done":
        return {"state": "done", "model": got.get("model"), "calls": got.get("calls", 0)}
    if not enabled():
        return {"state": "off"}
    if not wants(doc, st):
        return None
    if got is not None and got.get("state") == "failed":
        return {"state": "failed", "error": str(got.get("error") or "the matching call failed")}
    age = got["_age"] if got is not None else time.time() - _mtime(run)
    if age > STALE:
        return {"state": "failed", "error": "the matching did not finish" if got is not None
                else "the matching did not run"}
    return {"state": "matching"}


def _mtime(run: Path) -> float:
    try:
        return (run / "call.md").stat().st_mtime
    except OSError:
        return run.stat().st_mtime


def _fail(doc: str, step: str, error: str) -> None:
    from dockitchen.engine.store import latest_run
    run = latest_run(doc, step)
    if run is not None:
        _write(path(doc, step, run.name), {"state": "failed", "step": step, "run": run.name, "calls": 0,
                                           "error": " ".join(error.split())[:300] or "no model backend"})


def mark(doc: str, step: str) -> Optional[Path]:
    """Write `matching` for the step's latest run (the canvas shows it while the call runs). None when it has no run."""
    from dockitchen.engine.store import latest_run
    run = latest_run(doc, step)
    if run is None:
        return None
    p = path(doc, step, run.name)
    _write(p, {"state": "matching", "step": step, "run": run.name, "started_at": time.time()})
    return p


# -- merging into the free causes ---------------------------------------------------------------------------------

def _key(e: dict) -> str:
    return f"{e['kind']}:{e['para']}"


def merge(doc: str, st, ch: dict, info: dict) -> None:
    """Give each change of `ch` (changes.step_changes) that has no free cause the causes the matching found, marked
    `paid: true`; one nothing asked for gets {"kind": "none"}. `ch["attribution"]` says the state."""
    from dockitchen import changes
    state = status(doc, st)
    if state is None:
        return
    ch["attribution"] = state
    if state["state"] != "done":
        return
    got = read(doc, st.id) or {}
    found = {str(c.get("key")): c.get("refs") or [] for c in got.get("changes") or [] if isinstance(c, dict)}
    comments = {c["id"]: c for c in ch.get("comments") or []}
    for e in ch["entries"]:
        if e["kind"] == "same" or e["causes"] or _key(e) not in found:
            continue
        causes = []
        for ref in found[_key(e)]:
            ref = str(ref)
            if ref.startswith("comment "):
                c = comments.get(ref.split(" ", 1)[1])
                if c is not None:
                    causes.append({"kind": "comment", "id": c["id"], "author": c.get("author"), "body": c.get("body"),
                                   **({"outcome": c["outcome"]} if c.get("outcome") else {}), "paid": True})
            elif ch.get("review"):
                causes.append({**changes._point(info, ch["review"], ref), "paid": True})
        e["causes"] = causes or [{"kind": "none", "paid": True}]


# -- the call -----------------------------------------------------------------------------------------------------

def _cut(text) -> str:
    text = str(text or "").strip()
    return text if len(text) <= TEXT_MAX else text[:TEXT_MAX] + " [...]"


def _candidates(ch: dict) -> list[tuple[str, str, str]]:
    """[(label in the prompt, ref stored, what it says)]: the points the step applied, then its comments."""
    out, seen = [], set()
    for p in ch.get("points") or []:
        if p["point"].lower() in seen:
            continue
        seen.add(p["point"].lower())
        out.append((f"P{len(out) + 1}", p["point"], f"review point {p['point']}: {_cut(p.get('text'))}"))
    for k, c in enumerate(ch.get("comments") or [], 1):
        where = f" (on {c['target']})" if c.get("target") else ""
        out.append((f"K{k}", f"comment {c['id']}", f"comment{where}: {_cut(c.get('body'))}"))
    return out


def prompt(ch: dict, pending: list[dict], cands: list[tuple[str, str, str]]) -> str:
    lines = ["The review points and comments the editor was given:", ""]
    lines += [f"{label}. {what}" for label, _, what in cands]
    lines += ["", "The changes:", ""]
    for n, e in enumerate(pending, 1):
        lines.append(f"C{n}. {e['para']} {e['kind']}")
        if e.get("old") is not None and e["kind"] != "added":
            lines.append(f"Before: {_cut(e['old'])}")
        if e.get("new") is not None and e["kind"] != "deleted":
            lines.append(f"After: {_cut(e['new'])}")
        lines.append("")
    lines += ["Answer with one line per change, in order, and nothing else:",
              "C1: P2        (the point or comment that asked for it; several: C1: P1, K1)",
              "C2: none      (nothing in the list asked for it)"]
    return "\n".join(lines) + "\n"


_LINE = re.compile(r"^\W*C(\d+)\W*[:=-]\s*(.*)$", re.I)


def parse(text: str, n: int, cands: list[tuple[str, str, str]]) -> list[list[str]]:
    """The refs per change (1..n) from the reply. ValueError when a change has no line."""
    by_label = {label.upper(): ref for label, ref, _ in cands}
    out: dict[int, list[str]] = {}
    for ln in str(text or "").splitlines():
        m = _LINE.match(ln.strip())
        if not m or not 1 <= int(m.group(1)) <= n:
            continue
        refs = []
        for tok in re.findall(r"\b([PK]\d+)\b", m.group(2).upper()):
            if tok in by_label and by_label[tok] not in refs:
                refs.append(by_label[tok])
        out[int(m.group(1))] = refs
    missing = [i for i in range(1, n + 1) if i not in out]
    if missing:
        raise ValueError(f"the reply named no line for change{'s' if len(missing) > 1 else ''} "
                         f"{', '.join('C' + str(i) for i in missing)}")
    return [out[i] for i in range(1, n + 1)]


def run(doc: str, step: str, backend) -> dict:
    """Match the step's latest run now (a retry runs it again) and store the result. AttributionError when it is off
    or the step gets no matching; a failed call is stored as `failed` and returned, never raised."""
    from dockitchen import changes
    from dockitchen.engine.store import latest_run
    if not enabled():
        raise AttributionError("matching changes to points is off in this workspace (defaults.attribution)")
    st = changes._steps(doc).get(step)
    if st is None:
        raise AttributionError(f"{doc} has no step {step}")
    if not wants(doc, st):
        raise AttributionError(f"{step} applied no review points or comments: there is nothing to match")
    r = latest_run(doc, step)
    if r is None:
        raise AttributionError(f"{step} has not run")
    p = path(doc, step, r.name)
    use = model()
    base = {"step": step, "run": r.name, "model": use}
    ch = changes.step_changes(doc, step, paid=False)
    pending = [e for e in (ch or {}).get("entries") or [] if e["kind"] != "same" and not e["causes"]]
    cands = _candidates(ch or {})
    if not pending or not cands:      # the free causes explain it all, or there is nothing it could match to
        out = {**base, "state": "done", "calls": 0, "changes": [{"key": _key(e), "refs": []} for e in pending]}
        _write(p, out)
        return out
    _write(p, {**base, "state": "matching", "started_at": time.time()})
    try:
        c = backend.complete(SYSTEM, prompt(ch, pending, cands), use)
        _count(c)
        refs = parse(c.text, len(pending), cands)
    except Exception as e:  # noqa: BLE001 - any failure is stored and shown with Retry
        out = {**base, "state": "failed", "calls": 1, "error": " ".join(str(e).split())[:300] or type(e).__name__}
        _write(p, out)
        return out
    out = {**base, "state": "done", "calls": 1,
           "tokens": [getattr(c, "input_tokens", 0), getattr(c, "output_tokens", 0)],
           **({"cost_usd": c.cost_usd} if getattr(c, "cost_usd", None) is not None else {}),
           "changes": [{"key": _key(e), "refs": refs[i]} for i, e in enumerate(pending)]}
    _write(p, out)
    return out


def _count(c) -> None:
    """Count the call where every model call is counted: a progress line on stderr (a job's usage, `job_spend`) and,
    when the backend priced it, a `cost:` line in the job's call.md (the job's `cost_usd`, the monthly API cap)."""
    from dockitchen.engine import progress
    from dockitchen.jobs import JOB_DIR_ENV
    progress.model_call_done(getattr(c, "duration_s", 0) or 0)
    cost = getattr(c, "cost_usd", None)
    job_dir = os.environ.get(JOB_DIR_ENV)
    if cost is None or not job_dir or not Path(job_dir).is_dir():
        return
    from dockitchen.engine.runner import cost_line
    with (Path(job_dir) / "call.md").open("a", encoding="utf-8") as f:
        f.write(f"attribution: {getattr(c, 'model', '')}\n{cost_line(c)}\n")


# -- the server's way: a job of its own, under the budgets (executor) ----------------------------------------------

def _latest_direct(docs: Path, doc: str, step: str) -> Optional[str]:
    try:
        name = (Path(docs) / doc / "build" / step / "latest").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return name or None


def server_steps(docs: Path, doc: str, ran: list[str]) -> list[str]:
    """The steps of `ran` that may get a matching call, read straight from the document's step files (the server
    process has no engine state): apply-review, revise and rewrite steps that have a run. A revise that applied no
    comment is let through here; its job skips it with no call (`--after-job`)."""
    from dockitchen.engine.steps import load_step
    out = []
    folder = Path(docs) / doc / "recipe" / "steps"
    try:
        files = list(folder.glob("s*.md"))
    except OSError:
        return []
    actions = {}
    for f in files:
        try:
            st = load_step(f)
        except Exception:  # noqa: BLE001 - a step file that does not read gets no matching
            continue
        actions[st.id] = st.action
    for s in dict.fromkeys(ran):
        if actions.get(s) in ACTIONS and _latest_direct(docs, doc, s):
            out.append(s)
    return out


def fail_direct(docs: Path, doc: str, steps: list[str], error: str) -> None:
    """Store `failed` with `error` for each step's latest run (Retry is then offered), from the server process: a
    budget or the spend cap refused the matching job."""
    for s in steps:
        run = _latest_direct(docs, doc, s)
        if run is None:
            continue
        _write(Path(docs) / doc / ".state" / "attribution" / s / f"{run}.json",
               {"state": "failed", "step": s, "run": run, "calls": 0,
                "error": " ".join(str(error).split())[:300] or "refused"})


def job_targets(job: dict) -> tuple[Optional[str], list[str]]:
    """(doc, steps) an `attribute` job matches, from its first call."""
    calls = job.get("calls") or []
    call = calls[0] if calls and isinstance(calls[0], list) else []
    if len(call) < 3 or call[0] != "attribute":
        return None, []
    return str(call[1]), [str(a) for a in call[2:] if not str(a).startswith("-")]


# -- after a command or a job -------------------------------------------------------------------------------------

def latest_runs(doc: str) -> dict[str, str]:
    """{step: its latest run's name}."""
    from dockitchen.engine.config import doc_paths
    out = {}
    for f in doc_paths(doc).build.glob("*/latest"):
        try:
            out[f.parent.name] = f.read_text(encoding="utf-8").strip()
        except OSError:
            continue
    return out


def snapshot(docs: list[str]) -> Optional[dict]:
    """Before a step command at a terminal: {doc: latest_runs}, or None when nothing will be matched after it (off,
    inside a job, whose worker matches after the job, or in a check-replay copy)."""
    from dockitchen.jobs import JOB_DIR_ENV
    if os.environ.get(JOB_DIR_ENV) or os.environ.get("DOCKITCHEN_CHECK_REPLAY") or not enabled():
        return None
    try:
        return {d: latest_runs(d) for d in docs if d}
    except Exception:  # noqa: BLE001
        return None


def after_command(snap: Optional[dict], backend_factory) -> None:
    """After a step command at a terminal has committed: match each step it ran that wants it. Warnings only."""
    from dockitchen import jsonout
    if not snap:
        return
    for doc, before in snap.items():
        try:
            ran = [s for s, r in latest_runs(doc).items() if before.get(s) != r]
        except Exception:  # noqa: BLE001
            continue
        match_steps(doc, ran, backend_factory, quiet=True, warn=jsonout.warn)


def match_steps(doc: str, steps: list[str], backend_factory, quiet: bool = False, warn=None) -> list[dict]:
    """Match each of `steps` that wants it, in step order; `quiet` skips the others (and everything when off)."""
    from dockitchen import changes
    if quiet and not enabled():
        return []
    all_steps = changes._steps(doc)
    todo = []
    for s in sorted(dict.fromkeys(steps)):
        st = all_steps.get(s)
        if st is not None and wants(doc, st):
            todo.append(s)
        elif not quiet:
            raise AttributionError(f"{s}: " + ("no such step" if st is None else
                                               "it applied no review points or comments, so there is nothing to match"))
    for s in todo:
        mark(doc, s)
    out, backend = [], None
    for s in todo:
        if backend is None:
            try:
                backend = backend_factory()
            except Exception as e:  # noqa: BLE001 - no backend: each step says so, and Retry is offered
                for t in todo[todo.index(s):]:
                    _fail(doc, t, str(e))
                raise
        try:
            res = run(doc, s, backend)
        except AttributionError:
            if not quiet:
                raise
            continue
        if res.get("state") == "failed" and warn is not None:
            warn(f"matching the changes of {s} failed: {res.get('error')}")
        out.append(res)
    return out


def on_in(root: Path) -> bool:
    """Is attribution on in the workspace at `root` (read from its file, for the server and the job worker)?"""
    try:
        from dockitchen import workspace
        raw = workspace.settings(Path(root)).defaults.get("attribution")
    except Exception:  # noqa: BLE001
        return False
    return raw is True or (isinstance(raw, dict) and bool(raw.get("on", True)))


def worker_should_match(root: Path, ran: list[str]) -> bool:
    """A job's worker (no server): is there anything to match after the job (steps ran, and the workspace has it on)?
    A server's job never matches in its worker: the executor queues a job of its own for it, under the budgets."""
    if not ran or os.environ.get("DOCKITCHEN_SERVER_JOB") == "1":
        return False
    return on_in(root)


# -- the command --------------------------------------------------------------------------------------------------

def cmd_attribute(args) -> int:
    from dockitchen import jsonout
    from dockitchen.engine.cli import BadInput, _LazyBackend
    try:
        out = match_steps(args.doc, list(args.step), lambda: _LazyBackend().ensure(), quiet=args.after_job)
    except AttributionError as e:
        raise BadInput(str(e)) from None
    if args.after_job and not enabled():
        print("matching changes to points is off in this workspace")
    for r in out:
        if r["state"] == "done":
            n = sum(1 for c in r.get("changes") or [] if c.get("refs"))
            left = sum(1 for c in r.get("changes") or [] if not c.get("refs"))
            print(f"matched {r['step']}: {n} change{'s' if n != 1 else ''} to a point or comment, {left} "
                  f"that nothing asked for ({r['calls']} model call"
                  f"{'s' if r['calls'] != 1 else ''})")
        else:
            print(f"matching {r['step']} failed: {r.get('error')}; run it again: dockitchen attribute {args.doc} "
                  f"{r['step']}")
    jsonout.put(doc=args.doc, attribution=[{k: v for k, v in r.items() if not k.startswith("_")} for r in out])
    return 2 if any(r["state"] == "failed" for r in out) and not args.after_job else 0


def add_parser(sub) -> None:
    p = sub.add_parser("attribute", help="match each change of a writing step to the review point or comment that "
                                         "asked for it (one model call per step; on when the workspace's "
                                         "defaults.attribution is)")
    p.add_argument("doc")
    p.add_argument("step", nargs="+", help="the step (apply-review, or a revise that applied comments); again "
                                           "to retry")
    p.add_argument("--after-job", action="store_true", help="what a job's worker runs after the job: skip the "
                   "steps that get no matching, and do nothing when it is off")
    p.set_defaults(fn=cmd_attribute)
