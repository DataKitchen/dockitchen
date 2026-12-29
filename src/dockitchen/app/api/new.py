"""The New document page's API (Step 2.6, plan B17, Task 48b). Starting the document is `POST /api/templates/{t}/start`
(templates.py); this is the Think helpers and the examples.

    POST /api/new/think          {kind, title, notes, template?} -> {job, estimate_calls: 1}
    GET  /api/new/think/{job}    {status} while it runs; {status, kind, items} once done; {status, error} if it failed
    GET  /api/new/examples?sort= longest | newest | published -> {sort, examples: [example]}

Think runs `dockitchen think <kind> --notes-file={file:notes.md} [--template=<t>]` as a background job with
`estimate_calls=1` (`bridge.start_job`), so a server's budgets, audit and the Jobs panel see its one model call. The
title and notes go in the job's file, never in its call.

An example is how another document of this workspace started: `{doc, title, template (its label), question, brief,
headings, history, words, steps, created, published}`. A document whose brief starts with "Imported" (a pasted
document is not a start) or that has no brief is skipped. `brief` is the input `brief`, else the template's notes
input (`notes_inputs`), else the seed's notes section (under a `## Notes` line), at most 1,200 characters; `headings` the `##` lines of its shared
text (`heads.main_text`, the text every machine shows; `current.md` when that is empty); `history` its steps as plain
phrases, then its publishes; `created` the first commit of its `recipe/` (else the folder's time); `published` the
entries in `published.json`. At most 20, no model call; kept per HEAD commit.
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path

import yaml

from dockitchen import jobs
from dockitchen.app import bridge
from dockitchen.app.notes_inputs import title_and_notes_keys
from dockitchen.app.routes import ApiError, Request, route
from dockitchen.engine import memo

KINDS = ("suggest-template", "angles", "questions", "reader", "outline")
SORTS = ("longest", "newest", "published")
MAX_TEXT = 60_000
MAX_BRIEF = 1200
MAX_EXAMPLES = 20
_cache: dict = {}
_cache_lock = threading.Lock()


def _tl():
    from dockitchen.engine import templates_lib
    return templates_lib


def _docs_root() -> Path:
    from dockitchen.engine.config import docs_root
    return docs_root()


# ---------- think ----------

@route("POST", "/api/new/think")
def think(req: Request) -> dict:
    body = req.body if isinstance(req.body, dict) else {}
    kind, title, notes, template = body.get("kind"), body.get("title", ""), body.get("notes", ""), body.get("template")
    if kind not in KINDS:
        raise ApiError(400, f"kind must be one of {', '.join(KINDS)}")
    if not isinstance(title, str) or not isinstance(notes, str):
        raise ApiError(400, "title and notes must be text")
    if not (title.strip() or notes.strip()):
        raise ApiError(400, "Write a title or some notes first.")
    if len(title) + len(notes) > MAX_TEXT:
        raise ApiError(400, f"The notes are too long for a helper (at most {MAX_TEXT:,} characters).")
    call = ["think", kind, "--notes-file={file:notes.md}"]
    if template not in (None, ""):
        bridge.check("template", template)
        with bridge.reads():
            if template not in _tl().list_templates():
                raise ApiError(404, f"There is no template {template}.")
        if kind != "suggest-template":
            call.append(f"--template={template}")
    text = (f"Working title: {title.strip()}\n\n" if title.strip() else "") + notes
    job = bridge.start_job("think", None, [call], {"notes.md": text}, 1)
    return {"job": job["job"], "estimate_calls": 1}


def _mine(job: dict) -> bool:
    """A think job the asking account started (a job with no requester, or no account asking, is anyone's)."""
    who = bridge.current_requester.get()
    rec = job.get("requester") or {}
    if who is None or not rec:
        return True
    if who.account and rec.get("account"):
        return rec["account"] == who.account
    return rec.get("user_id") == who.user_id


@route("GET", "/api/new/think/{job}")
def think_result(req: Request) -> dict:
    job_id = req.params["job"]
    root = bridge.root()
    try:
        # jobs._read, not a plain read: on Windows an open in the moment the worker rewrites job.json is refused,
        # and the poll answered 404 "no helper job" for a job that was running (0.7.3)
        rec = jobs._read(root / jobs.DIR / job_id / "job.json")
    except (OSError, ValueError):
        rec = None
    if not isinstance(rec, dict) or rec.get("tool") != "think" or not _mine(rec):
        raise ApiError(404, f"There is no helper job {job_id}.")
    st = jobs.status(job_id, root)
    out: dict = {"status": st["status"]}
    if st["status"] == "queued" and bridge.draining():
        out["note"] = ("The server is finishing its work before an upgrade. This starts when it is back.")
    if st["status"] in ("done", "failed"):
        res = jobs.result(job_id, root)
        if st["status"] == "done" and isinstance(res.get("items"), list):
            out.update(kind=res.get("kind"), items=res["items"])
        else:
            out.update(status="failed", error=" ".join(str(res.get("error") or "The helper did not finish.").split())[:300])
    elif st["status"] not in jobs.LIVE:
        out["error"] = "The helper stopped before it finished."
    return out


# ---------- examples ----------

def _yaml(f: Path):
    try:
        return memo.safe_load(f.read_text(encoding="utf-8")) if f.is_file() else None
    except (OSError, yaml.YAMLError):
        return None


def _text(v) -> str:
    if isinstance(v, list):
        return "\n".join(map(str, v))
    return "" if v is None else str(v)


MARK = re.compile(r"^\s*<!--.*?-->\s*$", re.M)


NOTES_HEAD = re.compile(r"^\s*(?:#{1,6}\s*notes\s*#*|\*\*notes:?\*\*:?)\s*$", re.I | re.M)
SECTION_END = re.compile(r"^\s*(?:#{1,6}\s|\*\*[^*]+:?\*\*:?\s*$|<!--\s*template:)", re.M)


def _seed_notes(seed: str) -> str:
    """The seed's notes section: the text under a `## Notes` (or `**Notes:**`) line, up to the next heading or part."""
    m = NOTES_HEAD.search(seed)
    if not m:
        return ""
    rest = seed[m.end():]
    end = SECTION_END.search(rest)
    return MARK.sub("", rest[:end.start()] if end else rest).strip()


def _brief(d: Path, inputs: dict, snap) -> str:
    if inputs.get("brief"):
        text = _text(inputs["brief"])
    else:
        text = ""
        if snap is not None:
            _, notes_key = title_and_notes_keys(snap.template)
            if notes_key and inputs.get(notes_key):
                text = _text(inputs[notes_key])
        if not text:
            try:
                text = _seed_notes((d / "recipe" / "seed.md").read_text(encoding="utf-8"))
            except OSError:
                text = ""
    text = text.strip()
    return text if len(text) <= MAX_BRIEF else text[:MAX_BRIEF].rstrip() + "…"


def _main_text(d: Path) -> str:
    from dockitchen.engine import heads
    try:
        text = heads.main_text(d)
    except Exception:  # noqa: BLE001 - a document whose versions do not read: fall back to the working copy
        text = ""
    if not text.strip() and (d / "current.md").is_file():
        text = (d / "current.md").read_text(encoding="utf-8", errors="replace")
    return text


def _headings(text: str) -> list[str]:
    from dockitchen.flow_canvas import strip_markers
    out = []
    for ln in strip_markers(text).splitlines():
        m = re.match(r"^##\s+(.+?)\s*#*\s*$", ln)
        if m:
            out.append(m.group(1).strip())
    return out


PLURALS = {"Review round": "{n} review rounds", "Review round, points applied": "{n} review rounds, points applied",
           "Revised": "Revised {n} times", "First draft": "{n} drafts"}


def _phrase(st) -> str | None:
    a, scope, target = st.action, st.scope, st.target
    where = target if target and scope != "document" else ""
    if a == "draft":
        return "First draft" if scope == "document" else f"Drafted {where or 'a section'}"
    if a == "review":
        return "Review round"
    if a == "apply-review":
        return "Points applied"
    if a == "edit":
        if scope == "paragraphs":       # a batch edit (0.7): "Edited p3, p7, p9 by hand", "Edited 5 paragraphs by hand"
            from dockitchen.engine import edits
            where = edits.label(edits.targets_of(target))
        return f"Edited {where or 'the document'} by hand"
    if a == "revert":
        return "Reverted changes"
    if a in ("revise", "rewrite"):
        return ("Revised" if a == "revise" else "Rewrote") + (f" {where}" if where else "")
    if a == "publish":
        return "Published"
    if a in ("python", "plugin"):
        return f"Ran {st.plugin or (Path(st.run).stem if st.run else 'a step')}"
    if a in ("score", "judge", "guard"):
        return {"score": "Scored", "judge": "Judged", "guard": "Checked"}[a]
    return None


def _history(steps, published: dict) -> list[str]:
    raw: list[str] = []
    for st in steps:
        p = _phrase(st)
        if p == "Points applied" and raw and raw[-1] == "Review round":
            raw[-1] = "Review round, points applied"
        elif p:
            raw.append(p)
    out: list[tuple[str, int]] = []
    for p in raw:
        if out and out[-1][0] == p:
            out[-1] = (p, out[-1][1] + 1)
        else:
            out.append((p, 1))
    lines = [p if n == 1 else PLURALS.get(p, p + " ({n} times)").format(n=n) for p, n in out]
    from dockitchen.library import publish_label
    for key, _rec in sorted(published.items(), key=lambda kv: str((kv[1] or {}).get("at", ""))
                           if isinstance(kv[1], dict) else ""):
        lines.append(f"Published to {publish_label(str(key).split('@', 1)[0])}")
    return lines


def _iso(when: float) -> str:
    return datetime.fromtimestamp(when, timezone.utc).isoformat(timespec="seconds")


def _all_created(root: Path, docs: list[str]) -> dict[str, str]:
    """Each document's first commit time of its `recipe/`, in UTC, from ONE `git log` over the documents folder (not
    one per document): {doc: iso time} for those with a commit. {} when git cannot say."""
    try:
        out = subprocess.run(["git", "log", "--relative", "--format=@%at", "--name-only", "--", "."], cwd=root,
                             capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    want = set(docs)
    first: dict[str, float] = {}
    at = 0.0
    for line in out.splitlines():
        if line.startswith("@"):
            try:
                at = float(line[1:])
            except ValueError:
                at = 0.0
        elif line.strip():
            parts = line.split("/")
            if len(parts) > 2 and parts[1] == "recipe" and parts[0] in want:
                first[parts[0]] = at            # newest first, so the last one written is the oldest
    return {d: _iso(t) for d, t in first.items()}


def _created(d: Path, created: dict[str, str] | None = None) -> str:
    """When the document was made, in UTC (so the dates sort as text): the first commit of its `recipe/` (from
    `created`, `_all_created`'s answer), else the folder's time."""
    if created and d.name in created:
        return created[d.name]
    try:
        return _iso(d.stat().st_mtime)
    except OSError:
        return ""


def _example(d: Path, created: dict[str, str] | None = None) -> dict | None:
    from dockitchen.app import docstate
    from dockitchen.engine.steps import list_steps
    from dockitchen.flow_canvas import words
    tl = _tl()
    inputs = _yaml(d / "recipe" / "inputs.yaml")
    inputs = inputs if isinstance(inputs, dict) else {}
    try:
        snap = tl.read_snapshot(d.name)
    except Exception:  # noqa: BLE001 - no snapshot (a document from before templates): the seed gives the brief
        snap = None
    brief = _brief(d, inputs, snap)
    if not brief or brief.lower().startswith("imported"):
        return None
    try:
        pub = json.loads((d / "published.json").read_text(encoding="utf-8")) if (d / "published.json").is_file() else {}
    except (OSError, ValueError):
        pub = {}
    pub = pub if isinstance(pub, dict) else {}
    try:
        steps = list_steps(d.name)
    except Exception:  # noqa: BLE001 - steps that do not read: the history is empty, the example still shows
        steps = []
    text = _main_text(d)
    title = docstate.state(d.name).title or d.name
    label = snap.label if snap is not None else ""
    return {"doc": d.name, "title": title, "template": label or "Document",
            "question": _text(inputs.get("question")).strip(), "brief": brief, "headings": _headings(text),
            "history": _history(steps, pub), "words": words(text), "steps": len(steps), "created": _created(d, created),
            "published": len(pub)}


def _head(root: Path) -> str | None:
    try:
        p = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return (p.stdout.strip() or None) if p.returncode == 0 else None


def _all_examples() -> list[dict]:
    root = _docs_root()
    if not root.is_dir():
        return []
    reserved = getattr(_tl(), "RESERVED", ())
    out = []
    folders = [d for d in sorted(root.iterdir()) if d.is_dir() and not d.name.startswith(".")
               and d.name not in reserved and (d / "recipe").is_dir()]
    created = _all_created(root, [d.name for d in folders])
    with memo.scope():
        for d in sorted(root.iterdir()):
            if not d.is_dir() or d.name.startswith(".") or d.name in reserved or not (d / "recipe").is_dir():
                continue
            try:
                ex = _example(d, created)
            except Exception:  # noqa: BLE001 - one document that does not read never hides the others
                ex = None
            if ex:
                out.append(ex)
    return out


SORT_KEYS = {"longest": lambda e: (e["words"], e["created"]),
             "newest": lambda e: (e["created"], e["words"]),
             "published": lambda e: (e["published"], e["words"])}


@route("GET", "/api/new/examples")
def examples(req: Request) -> dict:
    sort = (req.query.get("sort") or ["longest"])
    sort = sort[0] if isinstance(sort, list) else sort
    if sort not in SORTS:
        raise ApiError(400, f"sort must be one of {', '.join(SORTS)}")
    with bridge.reads():
        root = bridge.root()
        head = _head(root)
        key = (str(root), head)
        with _cache_lock:
            rows = _cache.get(key) if head else None
        if rows is None:
            rows = _all_examples()
            if head:
                with _cache_lock:
                    _cache.clear()
                    _cache[key] = rows
    return {"sort": sort, "examples": sorted(rows, key=SORT_KEYS[sort], reverse=True)[:MAX_EXAMPLES]}
