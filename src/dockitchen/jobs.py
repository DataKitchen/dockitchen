"""Background jobs (Step 2.4, Design call 4): long commands run by a detached worker, so a caller (the MCP server)
can start one, return at once, and poll it. `dockitchen job list | status <id> | result <id> | cancel <id>`; `job run
<id>` is the worker itself (internal, never wrapped by --json).

A job is a list of CLI calls run one after another, each as `python -m dockitchen --json <call>` in the workspace.
Before a call runs, `{step}` in its arguments becomes the `step` the call before put in its JSON object, and
`{file:<name>}` the path of a file the job was started with (free text: a body with newlines, quotes or `$(...)` is
written to a file and never passes through argv quoting or a shell). The job stops after a call that exits 2 (a job
started with `stop_on=1` also after a call that exits 1, a stop: its later calls must not run on top of it).
Substitution applies to every argument of a call, so a caller must never put user text in an argument: text that
happens to contain `{step}` or `{file:x}` would be changed. User text goes in a file (MCP tools: Design call 5).

Each call is its own outermost command: under `git.sync: auto` each step-making call pulls, commits its own paths
and pushes by itself (stepcmd), exactly as when a person runs the calls one by one; the job adds no git of its own.

Files, under the workspace root's `.dockitchen/jobs/` (which holds a `.gitignore` of `*`, so no workspace ever shows
or commits them, whatever its own .gitignore says):

    <id>/job.json     {id, tool, doc, calls, status, pid, started_at, workspace, estimate_calls[, step, path, code,
                       finished_at]}
    <id>/files/<name> the job's free-text files
    <id>/log.txt      what the calls wrote to stderr, with a line before and after each call
    <id>/result.json  the last call's JSON object, once the job has finished

Liveness: the worker holds an exclusive lock on `<id>/.alive` for its whole life and lends it to each call it runs
(POSIX: the call inherits the descriptor), so a job is alive exactly while that lock is held; a pid alone is never
trusted (after a kill or a restart it may belong to another process).

`status` is `queued` (written by the server's executor, server/executor.py: no worker yet), `running`, then `done` (the last call exited 0 or 1), `failed` (a call exited 2) or `paused` (a call
exited 75: a model backend's usage limit, backends/limits.py; job.json then carries `usage_limit` {backend,
resets_at}, the job stops there and the server may start it again once the limit lifts); a `running` job
whose worker is gone (killed, the machine restarted) is `lost`, and stays so; `cancelled` after `dockitchen job
cancel`. One live job per document: starting a second on a document with a running job is refused, naming the first.

Progress (Step 2.5, Design call 13): the worker runs its calls with `DOCKITCHEN_PROGRESS=1`, so each model call writes
`dockitchen-progress: call done <seconds>` to log.txt (engine/progress.py). `status` counts those lines (`done_calls`)
against the starter's `estimate_calls` for `percent` and `left_s`, and reads the last `dockitchen-progress: phase`
line for `phase` (0.6.0). Before each call the worker notes the document's
steps (`steps_before_call`, `call_started_at`); after it, the steps the call added join `added_steps`.

Cancel (Design call 13): mark the job `cancelled`; then, holding the clone's git sync lock (so a kill never cuts a
commit, pull or push), kill a job that is alive (its `.alive` lock held: never by a bare pid) with every process it
started (also those in sessions of their own: a backend's or a plugin's), wait until the `.alive` lock is free,
remove the half-written run folders of the call that was cut off, `drop` (as its own command, so under auto-sync the
drop is its own commit) each step the job added whose run did not finish, and push the job's own commits a kill left
unpushed. A late worker that finds its job no longer `running` runs nothing.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from dockitchen import jsonout, live_gate, portable
from dockitchen.engine.progress import ENV as PROGRESS_ENV
from dockitchen.engine.progress import PHASE
from dockitchen.engine.progress import PREFIX as PROGRESS

DIR = ".dockitchen/jobs"
LIVE = ("queued", "running")     # a job in either is live: it holds its document (the one place that says so)
USAGE_LIMIT_EXIT = 75       # backends/limits.py has the same value (a test holds them equal); not imported: the backends register on import
ID_RE = re.compile(r"j\d{8}-\d{6}-[0-9a-f]{6}")
FILE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_SUB = re.compile(r"\{step\}|\{file:([^{}]*)\}")
TAIL = 5            # lines of log.txt that `status` shows as `progress`
DEFAULT_PER_CALL = 30.0     # seconds a model call takes when neither this job nor the last finished ones say
HISTORY = 20        # finished jobs whose calls give the workspace's seconds per call
CANCEL_GRACE_S = 10  # seconds cancel (the CLI's and the server's) waits for a job's processes to end after SIGTERM, then SIGKILL
START_GRACE = 30    # seconds a new job counts as alive before its worker has taken its `.alive` lock
ALIVE = ".alive"    # the worker holds an exclusive lock on <id>/.alive for its whole life (and lends it to its calls)
_RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", re.I)    # Windows device names

_procs: dict[str, subprocess.Popen] = {}    # workers this process started: polled (and so reaped) before their pid


class JobError(Exception):
    """A job cannot be started or found: one line."""


def ensure_dir(root: Path) -> Path:
    """The workspace's jobs folder, made when missing, with a `.gitignore` of `*` inside it."""
    d = Path(root) / DIR
    d.mkdir(parents=True, exist_ok=True)
    ignore = d / ".gitignore"
    if not ignore.is_file() or ignore.read_text(encoding="utf-8") != "*\n":
        ignore.write_text("*\n", encoding="utf-8")
    return d


def new_id() -> str:
    return f"j{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _root(root: Path | None) -> Path:
    if root is not None:
        return Path(root).resolve()
    from dockitchen import workspace
    return workspace.workspace_root().resolve()


def _folder(job_id: str, root: Path | None) -> Path:
    if not isinstance(job_id, str) or not ID_RE.fullmatch(job_id):
        raise JobError(f"not a job id: {job_id!r} (they look like j20261213-101500-1a2b3c)")
    d = _root(root) / DIR / job_id
    if not (d / "job.json").is_file():
        raise JobError(f"no job {job_id}")
    return d


def _read(path: Path) -> dict:
    """`path`'s JSON. On Windows an open in the moment `_write` replaces the file is refused (PermissionError): it is
    tried up to 10 times, 50 ms apart, as `_write` does."""
    for attempt in range(10):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except PermissionError:
            if not portable.WINDOWS or attempt == 9:
                raise
            time.sleep(0.05)
    raise AssertionError("unreachable")


def _load(d: Path) -> dict:
    """The job's job.json; JobError when it cannot be read or is not a job (a dict with `id`)."""
    try:
        job = _read(d / "job.json")
    except (OSError, ValueError) as e:
        raise JobError(f"job {d.name}: its job.json cannot be read ({type(e).__name__})") from None
    if not isinstance(job, dict) or not isinstance(job.get("id"), str) or not isinstance(job.get("calls", []), list):
        raise JobError(f"job {d.name}: its job.json is not a job")
    return job


def _plain_name(name) -> bool:
    return isinstance(name, str) and bool(FILE_RE.fullmatch(name)) and not _RESERVED.fullmatch(name)


def _write(path: Path, obj: dict) -> None:
    """Write `path` whole (a temporary file, then os.replace). On Windows a reader holding the file open makes the
    replace fail for a moment (a sharing violation): it is tried up to 10 times, 50 ms apart."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1) + "\n", encoding="utf-8")
    for attempt in range(10):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if not portable.WINDOWS or attempt == 9:
                raise
            time.sleep(0.05)


def _lock(root: Path):
    return portable.file_lock(ensure_dir(root) / ".lock")


def _update(d: Path, **fields) -> dict:
    """Change job.json's fields under the jobs lock; the job as written."""
    with _lock(d.parent.parent.parent):
        job = {**_load(d), **fields}
        _write(d / "job.json", job)
    return job


def _alive(job: dict, d: Path) -> bool:
    """Is the job's worker (or a call it runs) still there? The worker this process started: its Popen. Else: is
    the `.alive` lock held. A new job whose worker has not taken the lock yet (`locked` not set) counts as alive
    for START_GRACE seconds. A pid alone is never trusted: after a kill or a restart it may be someone else's."""
    proc = _procs.get(job.get("id"))
    if proc is not None and proc.poll() is not None:
        return portable.lock_held(d / ALIVE)        # a call it lent the lock to may still be writing
    if proc is not None:
        return True
    if portable.lock_held(d / ALIVE):
        return True
    if job.get("locked"):
        return False
    started = _parse_time(job.get("started_at"))
    return started is not None and time.time() - started < START_GRACE


def _parse_time(text) -> float | None:
    try:
        return datetime.fromisoformat(str(text)).timestamp()
    except ValueError:
        return None


def _checked(d: Path) -> dict:
    """job.json, a `running` job whose worker is gone marked `lost` (and kept so)."""
    job = _load(d)
    if job.get("status") != "running" or _alive(job, d):
        return job
    with _lock(d.parent.parent.parent):
        job = _load(d)                      # the worker may have finished just now
        if job.get("status") == "running":
            job = {**job, "status": "lost"}
            _write(d / "job.json", job)
    return job


def _live_on(jobs_dir: Path, doc: str) -> str | None:
    for d in sorted(p for p in jobs_dir.iterdir() if p.is_dir() and ID_RE.fullmatch(p.name)):
        try:
            job = _load(d)
        except JobError:
            continue
        if job.get("doc") != doc:
            continue
        if job.get("status") == "queued" or (job.get("status") == "running" and _alive(job, d)):
            return d.name
    return None


def _check_calls(calls) -> list[list[str]]:
    if not isinstance(calls, list) or not calls:
        raise JobError("a job needs at least one call")
    for call in calls:
        if not isinstance(call, list) or not call or not all(isinstance(a, str) for a in call):
            raise JobError("each call of a job is a non-empty list of strings")
    return [list(c) for c in calls]


class Requester(Protocol):
    def worker_env(self) -> Mapping[str, str]: ...
    def record(self) -> dict[str, str]: ...


@dataclass
class JobRequest:
    """What the server's executor is asked to run: a job's calls and files, who asked, and which model backend it
    will use (the executor's caps and pauses are per backend)."""
    tool: str
    doc: str | None
    calls: list[list[str]]
    files: dict[str, str]
    requester: Requester
    backend: str
    estimate_calls: int
    stop_on: int = 2
    person: bool = False    # a person asked for this publish or unpublish: set only by the app's Publish and Unpublish


class Submit(Protocol):
    def __call__(self, req: JobRequest) -> dict: ...


def _new_job(root: Path, jobs_dir: Path, tool: str, doc: str | None, calls, files: dict[str, str],
             estimate_calls: int | None, stop_on: int, requester, status: str,
             person: bool = False) -> tuple[str, Path, dict]:
    """Make the job's folder (files, log) and write its job.json with `status`; the caller holds the jobs lock."""
    job_id = new_id()
    while (jobs_dir / job_id).exists():
        job_id = new_id()
    d = jobs_dir / job_id
    (d / "files").mkdir(parents=True)
    for name, text in files.items():
        (d / "files" / name).write_bytes(text.encode("utf-8"))
    (d / "log.txt").write_text("", encoding="utf-8")
    job = {"id": job_id, "tool": tool, "doc": doc, "calls": calls, "status": status, "pid": None,
           "started_at": _now(), "workspace": str(root), "estimate_calls": estimate_calls,
           "start_head": _head(root, doc), **({"stop_on": 1} if stop_on == 1 else {}),
           **({"person": True} if person and tool in live_gate.PERSON_TOOLS else {}),
           **({"requester": requester.record()} if requester is not None else {})}
    _write(d / "job.json", job)
    return job_id, d, job


def _spawn(root: Path, d: Path, job: dict, env: dict) -> None:
    """Start the job's worker (`job run <id>`) with `env`; the caller holds the jobs lock and has written job.json as
    `running`. JobError (job.json `failed`) when the process cannot start."""
    try:
        proc = portable.popen_group(portable.dockitchen_cmd("job", "run", job["id"]), cwd=root,
                                    env=portable.dockitchen_env(env), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        _write(d / "job.json", {**job, "status": "failed", "code": 2, "finished_at": _now()})
        raise JobError(f"could not start the job's worker: {e}") from None
    _procs[job["id"]] = proc
    _write(d / "job.json", {**job, "pid": proc.pid})


def start(root: Path, tool: str, doc: str | None, calls: list[list[str]], files: dict[str, str] | None = None,
          estimate_calls: int | None = None, stop_on: int = 2, requester=None, person: bool = False) -> dict:
    """Write a job and start its worker (`stop_on`: the exit code from which the job runs no further call, 1 or 2):
    `{job, status, doc, estimate_calls}`. JobError when a live job already has
    `doc`, or the calls or file names are malformed. `person`: a person asked for this publish or unpublish (the
    app's button; live_gate.py), so its worker has the person marker; never for a job MCP asked for."""
    root = Path(root).resolve()
    calls = _check_calls(calls)
    files = _check_files(files)
    jobs_dir = ensure_dir(root)
    with _lock(root):
        if doc is not None:
            live = _live_on(jobs_dir, doc)
            if live:
                raise JobError(f"job {live} is still running on {doc}")
        job_id, d, job = _new_job(root, jobs_dir, tool, doc, calls, files, estimate_calls, stop_on, requester, "running",
                                  person=person)
        from dockitchen.backends import default_backend_name, env as backend_env
        env = backend_env.worker_env(default_backend_name(), requester, root, extra=backend_env.tuning())
        if person and tool in live_gate.PERSON_TOOLS:
            env.update(live_gate.person_env())
        _spawn(root, d, job, env)
    return {"job": job_id, "status": "running", "doc": doc, "estimate_calls": estimate_calls}


def _check_files(files) -> dict[str, str]:
    files = dict(files or {})
    for name, text in files.items():
        if not _plain_name(name) or not isinstance(text, str):
            raise JobError(f"a job's file needs a plain name (letters, digits, . _ -) and text: {name!r}")
    return files


def enqueue(root: Path, req: JobRequest) -> str:
    """Write a job the server's executor will run later: its folder and a job.json whose status is `queued`, and no
    worker. The job's id. JobError when the calls or file names are malformed."""
    root = Path(root).resolve()
    calls, files = _check_calls(req.calls), _check_files(req.files)
    jobs_dir = ensure_dir(root)
    with _lock(root):
        job_id, _, _ = _new_job(root, jobs_dir, req.tool, req.doc, calls, files, req.estimate_calls, req.stop_on,
                                req.requester, "queued", person=req.person)
    return job_id


def launch(root: Path, job_id: str, env: dict) -> int:
    """Start a queued job's worker with `env` (nothing else of this process's environment): job.json becomes `running`
    and the worker's pid. JobError when the job is not queued or its worker cannot start."""
    d = _folder(job_id, root)
    root = d.parent.parent.parent
    with _lock(root):
        job = _load(d)
        if job.get("status") != "queued":
            raise JobError(f"job {job_id} is not queued")
        job = {k: v for k, v in job.items() if k not in ("locked", "code", "finished_at", "usage_limit", "dropped")}
        job = {**job, "status": "running", "started_at": _now(), "start_head": _head(root, job.get("doc"))}
        _write(d / "job.json", job)
        _spawn(root, d, job, env)
    return _load(d)["pid"]


def requeue(job_id: str, root: Path) -> None:
    """Put a job that stopped before it finished (a usage limit, a lost worker) back to `queued`, to run again whole."""
    d = _folder(job_id, root)
    with _lock(d.parent.parent.parent):
        job = {k: v for k, v in _load(d).items()
               if k not in ("locked", "code", "finished_at", "usage_limit", "dropped", "step", "path",
                                                       "made_commit", "start_head", "cost_usd")}
        _write(d / "job.json", {**job, "status": "queued", "pid": None, "steps_before_call": None,
                                "call_started_at": None, "added_steps": [], "ran_steps": []})
        for name in ("result.json",):
            (d / name).unlink(missing_ok=True)


def estimate_calls(tool: str, arguments: Mapping[str, Any], root: Path) -> int:
    """The model calls a job of MCP tool `tool` would make: one per run, apply or replay, a `draft`'s draft_calls, a
    `review`'s review_calls (its reviewers, and the meta-review and apply when they run on their own), the
    `max_calls` ceiling of a `loop` or `make_image` (a loop's default: its rounds, each a panel's reviews and a
    revise), one per version of a `branch`, and none for a tool that calls no model. With paid attribution on, a tool
    that writes adds its matching call as a maximum (`matching_calls`); a loop's and a branch's come from their plans."""
    a = arguments or {}
    if tool == "draft":
        return draft_calls(a.get("doc"), root)
    if tool in ("run_step", "apply_points", "replay", "rebuild"):
        return 1 + matching_calls(root)         # the most: a step that is no apply or revise gets no matching
    if tool == "branch":
        versions = a.get("versions")
        return len(versions) if isinstance(versions, list) and versions else 1
    if tool == "review":
        return review_calls(a.get("doc"), root, a.get("reviewers"))
    if tool == "loop":
        panel = a.get("panel")
        if isinstance(panel, list) and panel:
            reviewers = len(panel)
        else:
            try:
                from dockitchen.engine.cli import review_panel
                reviewers = len(review_panel(a["doc"])) or 1
            except Exception:  # noqa: BLE001 - an estimate only; the command says what is wrong
                reviewers = 1
        if type(a.get("max_calls")) is int and a["max_calls"] > 0:
            return a["max_calls"]
        rounds = a.get("max_rounds") if type(a.get("max_rounds")) is int else 5
        return rounds * (reviewers + 1)
    if tool == "make_image":
        if type(a.get("max_calls")) is int and a["max_calls"] > 0:
            return a["max_calls"]
        try:
            from dockitchen.engine import runner
            maker = runner.image_maker_for(a["doc"])
            return runner.plugin_max_calls(maker) if maker else 1
        except Exception:  # noqa: BLE001 - as above
            return 1
    return 0


def _template_and_state(doc: str | None, root: Path) -> tuple[dict, dict]:
    """The document's template snapshot (its review panel only when it has none) and its state.yaml, for a count."""
    from dockitchen.engine import memo
    from dockitchen.engine.config import state_file_for
    folder = _docs_dir(root) / str(doc)
    snap = folder / "recipe" / "template" / "template.yaml"
    if snap.is_file():
        t = memo.safe_load(snap.read_text()) or {}
    else:
        from dockitchen.engine.cli import review_panel
        t = {"review": {"panel": review_panel(str(doc))}}
    sf = state_file_for(folder)
    state = (memo.safe_load(sf.read_text()) or {}) if sf.is_file() else {}
    return t, state


def _meta_auto(t: dict, state: dict) -> dict:
    """`t` with review.meta.auto as the run decides it: the document's `auto_meta` wins over the template's
    (engine.cli.auto_meta)."""
    if "auto_meta" not in state:
        return t
    review = dict(t.get("review") or {})
    review["meta"] = {**(review.get("meta") or {}), "auto": bool(state["auto_meta"])}
    return {**t, "review": review}


def draft_calls(doc: str | None, root: Path, review: bool = True) -> int:
    """The model calls of the MCP `draft` tool (add a document draft, run it) on `doc`: the draft, then what `run`
    does after a document draft: the template's steps and its automatic review round (reviewers, meta-review, apply).
    Counted by templates_lib.call_count, the New document page's "About N model calls": on the document's template
    snapshot, or on its review panel when it has none; without the review round when its `auto_review` (or
    WRITER_AUTO_REVIEW) is off, without the meta-review and apply when its `auto_meta` (else the template's
    review.meta.auto) is off, without the template's steps when WRITER_TEMPLATE_STEPS is off. `review` false: as
    `run --no-review`, no review round. With paid attribution on, the round's apply step adds one matching call, a
    maximum (`matching_calls`). 1 when the document cannot be read."""
    from dockitchen.engine import templates_lib as tl
    try:
        t, state = _template_and_state(doc, root)
        t = _meta_auto(t, state)
        if os.environ.get("WRITER_TEMPLATE_STEPS", "1") == "0":         # `run` then skips the template's steps
            t = {**t, "steps": []}
        if not review or state.get("auto_review", True) is False or os.environ.get("WRITER_AUTO_REVIEW", "1") == "0":
            t = tl.draft_only(t)
        counted = tl.call_count(t)
        return max(1, int(counted["total"])) + (matching_calls(root) if counted["apply"] else 0)
    except Exception:  # noqa: BLE001 - an estimate only; the command says what is wrong
        return 1


def matching_calls(root: Path) -> int:
    """Paid attribution (0.6.2, attribution.py): the most matching calls one apply or revise step adds after the job
    when the workspace has it on (1), else 0. An estimate counts it as a maximum: no call is made when the free causes
    explain every change."""
    from dockitchen import attribution
    return 1 if attribution.on_in(Path(root)) else 0


def review_calls(doc: str | None, root: Path, reviewers: list | None = None, meta_without_auto: bool = False) -> int:
    """The model calls of a review round on `doc` (the MCP `review` tool, the web app's Review): one per reviewer
    that calls a model (`reviewers`, else the document's panel), then, when the meta-reviewer applies on its own
    (`auto_meta`, else the template's review.meta.auto), the meta-review and its apply. The same round `draft_calls`
    counts after a draft (templates_lib.call_count, less the draft). `meta_without_auto`: the caller runs the
    meta-reviewer itself when it does not apply on its own (the web app's Review): one more call. At least 1."""
    from dockitchen.engine import templates_lib as tl
    try:
        t, state = _template_and_state(doc, root)
    except Exception:  # noqa: BLE001 - as below
        t, state = {}, {}
    try:
        t = _meta_auto(t, state)
        review = dict(t.get("review") or {})
        if isinstance(reviewers, list) and reviewers:
            review["panel"] = list(reviewers)
        elif not review.get("panel"):
            from dockitchen.engine.cli import review_panel
            review["panel"] = review_panel(str(doc))
        counted = tl.call_count({"review": review, "steps": []})
        n = int(counted["total"]) - int(counted["draft"])
        if meta_without_auto and not counted["meta"] and counted["reviewers"]:
            n += 1
        return max(1, n) + (matching_calls(root) if counted["apply"] else 0)
    except Exception:  # noqa: BLE001 - an estimate only; the command says what is wrong
        return len(reviewers) if isinstance(reviewers, list) and reviewers else 1


def _head(root: Path, doc: str | None) -> str | None:
    """The commit the document's clone is at (HEAD's full sha), or None outside git."""
    try:
        folder = _docs_dir(root) / doc if doc else Path(root)
        folder = folder if folder.is_dir() else Path(root)
        p = subprocess.run([portable.exe("git"), "-C", str(folder), "rev-parse", "-q", "--verify", "HEAD"],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
        return (p.stdout.strip() or None) if p.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def reap() -> None:
    """Collect the workers this process started that have exited (a long-lived caller calls it now and then)."""
    for job_id, proc in list(_procs.items()):
        if proc.poll() is not None:
            del _procs[job_id]


class _CallFailed(Exception):
    """A call could not be made: its arguments name a step or file that is not there."""


def _substitute(arg: str, step: str | None, files: Path) -> str:
    def one(m: re.Match) -> str:
        if m.group(0) == "{step}":
            if step is None:
                raise _CallFailed("{step} is used, but the call before gave no step")
            return step
        name = m.group(1)
        if not _plain_name(name) or not (files / name).is_file():
            raise _CallFailed(f"{{file:{name}}} is used, but the job has no file {name}")
        return str((files / name).resolve())
    return _SUB.sub(one, arg)


def _object(stdout: str, code: int, n: int) -> dict:
    """The call's JSON object: its stdout (one object, else its last line that parses as one)."""
    for text in (stdout, *reversed(stdout.splitlines())):
        try:
            obj = json.loads(text)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return {"error": f"call {n} printed no JSON object (exit {code})", "code": 2}


def run(job_id: str, root: Path | None = None) -> int:
    """The worker: run the job's calls, record each one's step, write result.json and the final status. Returns the
    last call's exit code (2 when the job failed)."""
    d = _folder(job_id, root)
    root = d.parent.parent.parent
    alive = portable.hold_lock(d / ALIVE)       # held until this process ends; its calls hold it with it
    began = time.time()
    with _lock(root):
        job = _load(d)
        if job.get("status") != "running":      # cancelled, marked lost or ended before this worker got here: run nothing
            alive.close()
            return 2
        job = {**job, "locked": True, "began": began}
        _write(d / "job.json", job)
    calls = job["calls"]
    step = path = None
    with (d / "log.txt").open("a", encoding="utf-8") as log:
        try:
            step, path, code, obj = _calls(d, root, calls, log, alive, job.get("doc"), job.get("stop_on") == 1,
                                           job.get("start_head"))
        except Exception as e:  # noqa: BLE001 - the job must end failed, not stay running
            obj, code = {"error": f"the job's worker failed: {type(e).__name__}: {e}", "code": 2}, 2
            log.write(f"--- {obj['error']}\n")
    limit = obj.get("usage_limit") if code == USAGE_LIMIT_EXIT and isinstance(obj.get("usage_limit"), dict) else None
    if code not in (0, 1) and limit is None:        # 75 with its usage_limit object is the one other code kept
        code = 2
    obj = {**obj, "code": code} if "error" in obj else obj
    cost = _spend(root, job.get("doc"), began, job_dir=d)
    # A job stopped on unapproved code keeps its steps: Run it in the app (trust approve) takes them back and starts the
    # job again, and it finds the job by this run ending (still running here, so the take-back would hold it up).
    held = UNAPPROVED in str(obj.get("error") or "")
    taken_back = _take_back(root, d) if code in (1, 2) and limit is None and not held else []
    with _lock(root):
        if _load(d).get("status") == "running":     # a cancel that won the race keeps its word
            if taken_back:
                obj = {**obj, "dropped": taken_back}
            _write(d / "result.json", obj)
            extra = {"usage_limit": limit} if limit else {}
            _write(d / "job.json", {**_load(d), "status": "paused" if limit else "failed" if code == 2 else "done",
                                    "code": code, "step": step, "path": path, "finished_at": _now(), **extra,
                                    **({"cost_usd": cost} if cost is not None else {})})
    alive.close()
    _match_after(root, d, log_path=d / "log.txt")
    return code


def _match_after(root: Path, d: Path, log_path: Path) -> None:
    """Paid attribution (0.6.2, attribution.py): after the job has ended and let go of its document, match the changes
    of the steps it ran to their points and comments, in one more call. Never fails the job: it is already over."""
    from dockitchen import attribution
    try:
        job = _load(d)
        doc, ran = job.get("doc"), [s for s in job.get("ran_steps") or [] if isinstance(s, str)]
        if not doc or not attribution.worker_should_match(root, ran):
            return
        with log_path.open("a", encoding="utf-8") as log:
            log.write(f"--- after the job: dockitchen attribute {doc} {' '.join(ran)} --after-job\n")
            log.flush()
            subprocess.run(portable.dockitchen_cmd("--json", "attribute", doc, *ran, "--after-job"), cwd=root,
                           env=portable.dockitchen_env(), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                           text=True, encoding="utf-8", errors="replace", timeout=900)
    except Exception:  # noqa: BLE001 - the steps stand; the canvas offers Retry
        pass


JOB_DIR_ENV = "DOCKITCHEN_JOB_DIR"      # a job's call knows its job folder (a think call writes its cost there)
_COST = re.compile(r"^\s*cost: \$([0-9]+(?:\.[0-9]+)?)\s*$", re.M)


# Jobs that make one new version of the text. When one stops or fails, the step it added and did not run goes, so the
# document stays on its last finished draft and the next draft does not hang off a step that never ran ("parent ...
# has not run"). A loop, a branch or a replay keeps its stopped step: the command it prints finishes it later.
TAKE_BACK_TOOLS = ("draft", "rebuild")
UNAPPROVED = "unapproved code"       # the error of a job that stopped on code nobody approved (trust.py)


def _take_back(root: Path, d: Path) -> list[str]:
    """A job that stopped or failed puts the draft back as it was, newest first: a `draft` or `rebuild` job drops the
    steps it added that did not finish; an `image.make` job that made the hero's place (job.json
    `hero_placeholders`) drops those and that place. [] for any other job."""
    job = _load(d)
    doc, places = job.get("doc"), [s for s in job.get("hero_placeholders") or [] if isinstance(s, str)]
    if not doc or job.get("status") != "running" or not (places or job.get("tool") in TAKE_BACK_TOOLS):
        return []
    folder = _docs_dir(root) / doc
    with _sync_lock(folder if folder.is_dir() else root):
        return _drop_added(root, doc, job, keep_finished=set(places))


def _drop_added(root: Path, doc: str, job: dict, keep_finished: set[str] = frozenset()) -> list[str]:
    """Drop (newest first) the steps `job` added whose run did not finish, and the finished ones named in
    `keep_finished` (the hero's place: a no-model step that did run). The ids dropped; warns for one that would not."""
    added = [s for s in job.get("added_steps") or [] if isinstance(s, str)]
    before = job.get("steps_before_call")
    if isinstance(before, list):        # a call was cut off: the steps it had added by then
        added += [s for s in step_ids(root, doc) if s not in before and s not in added]
    present = set(step_ids(root, doc))
    dropped: list[str] = []
    kept_later = False      # a step the job added after this one is still there (it finished, or would not drop)
    for step in reversed(added):
        if step not in present:
            continue
        if step in keep_finished:
            if kept_later:      # a finished step stands on the hero's place: dropping it would orphan that step
                continue
        elif _run_finished(root, doc, step):
            kept_later = True
            continue
        err = _drop(root, doc, step)
        if err:
            jsonout.warn(f"could not drop {step}: {err}")
            kept_later = True
        else:
            dropped.append(step)
    return dropped


def _spend(root: Path, doc: str | None, since: float, job_dir: Path | None = None) -> float | None:
    """USD the model calls of `doc` made since `since` (a unix time) cost: the `cost:` lines of every call.md written
    then (backends that price a call, `backends/prices.py`, record one), and of `job_dir`'s own call.md (a job with no
    document, a think call, records its cost there). None when none did: a subscription backend (claude -p) reports
    no dollars, so it adds nothing to the API cap."""
    if not doc and job_dir is None:
        return None
    total, found = 0.0, False
    try:
        files = list((_docs_dir(root) / doc / "build").glob("*/runs/*/call.md")) if doc else []
        if job_dir is not None and (Path(job_dir) / "call.md").is_file():
            files.append(Path(job_dir) / "call.md")
        for f in files:
            try:
                if f.stat().st_mtime < since - 1:
                    continue
                for m in _COST.finditer(f.read_text(encoding="utf-8", errors="replace")):
                    total, found = total + float(m.group(1)), True
            except OSError:
                continue
    except Exception:  # noqa: BLE001 - a folder that does not read: the job's cost is unknown, never a failure
        return None
    return round(total, 6) if found else None


def spend_so_far(job: dict, root: Path) -> float | None:
    """What the calls the job's worker has made so far cost (`_spend` since the worker began), None when unknown."""
    began = job.get("began")
    if not isinstance(began, (int, float)):
        return None
    try:
        folder = _folder(str(job.get("id")), root)
    except JobError:
        folder = None
    return _spend(root, job.get("doc"), float(began), job_dir=folder)


def _calls(d: Path, root: Path, calls: list[list[str]], log, alive, doc: str | None,
           stop_at_1: bool = False, start_head: str | None = None) -> tuple:
    """Run the calls in order, logging to `log`: (step, path, last exit code, last object). Before each call the
    document's steps are noted in job.json; after it, the steps it added join `added_steps`, and `made_commit` is set once
    the document's clone has moved on from `start_head` (the server's reconcile asks it: a job that committed is never
    run again)."""
    step, path, code, obj = None, None, 0, {"error": "the job ran no call", "code": 2}
    added: list[str] = []
    ran: list[str] = []
    placeholders: list[str] = []
    for n, call in enumerate(calls, 1):
        try:
            argv = [_substitute(a, step, d / "files") for a in call]
        except _CallFailed as e:
            obj, code = {"error": f"call {n}: {e}", "code": 2}, 2
            log.write(f"--- call {n}/{len(calls)}: {e}\n")
            break
        before = step_ids(root, doc)
        runs_before = _latest_runs(root, doc)
        from dockitchen.attribution import RUNS_FILE
        (d / RUNS_FILE).unlink(missing_ok=True)
        if _update(d, steps_before_call=before, call_started_at=time.time()).get("status") != "running":
            obj, code = {"error": "the job was cancelled", "code": 2}, 2
            break
        log.write(f"--- call {n}/{len(calls)}: dockitchen {' '.join(argv)}\n")
        log.flush()
        lend = {} if portable.WINDOWS else {"pass_fds": (alive.fileno(),)}     # the call keeps the job alive
        p = subprocess.run(portable.dockitchen_cmd("--json", *argv), cwd=root,
                           env={**portable.dockitchen_env(), JOB_DIR_ENV: str(d)},
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
                           text=True, encoding="utf-8", errors="replace", **lend)
        code = p.returncode
        obj = _object(p.stdout, code, n)
        if obj.get("step"):
            step, path = obj["step"], obj.get("path")
        added += [s for s in step_ids(root, doc) if s not in before and s not in added]
        if isinstance(obj.get("hero_placeholder"), str) and obj["hero_placeholder"] not in placeholders:
            placeholders.append(obj["hero_placeholder"])      # a hero's place the job made (an image.make's first call)
        runs_before = _after_pull(d, doc, runs_before)     # what the call's own pull brought is not its run
        ran += [s for s, run in _latest_runs(root, doc).items() if runs_before.get(s) != run and s not in ran]
        log.write(f"--- call {n} exit {code}\n")
        log.flush()
        committed = start_head is not None and _head(root, doc) not in (None, start_head)
        _update(d, step=step, path=path, added_steps=added, ran_steps=ran, steps_before_call=None,
                **({"hero_placeholders": placeholders} if placeholders else {}),
                call_started_at=None, **({"made_commit": True} if committed else {}))
        if code in (2, USAGE_LIMIT_EXIT) or (stop_at_1 and code == 1):
            break
    return step, path, code, obj


# --- a document's steps, read straight from its folder (the worker and cancel need no engine state) ---

def _docs_dir(root: Path) -> Path:
    env = os.environ.get("WRITER_DOCS")
    if env:
        return Path(env)
    from dockitchen import workspace
    return workspace.settings(Path(root)).docs


def step_ids(root: Path, doc: str | None) -> list[str]:
    """The ids of `doc`'s steps (its recipe/steps/s*.md), sorted; [] for no document or one that does not read."""
    if not doc:
        return []
    try:
        from dockitchen.engine.steps import load_step
        d = _docs_dir(root) / doc / "recipe" / "steps"
        return sorted({load_step(p).id for p in d.glob("s*.md")}) if d.is_dir() else []
    except Exception:  # noqa: BLE001 - a step file that does not read: the job goes on, nothing is noted
        return []


def _after_pull(d: Path, doc: str | None, runs_before: dict[str, str]) -> dict[str, str]:
    """The runs the call found after its auto-sync pull (attribution.RUNS_FILE, written by a step command), else
    `runs_before`: a step whose run the pull brought counts as no run of this job (paid attribution matches only
    what the job ran)."""
    from dockitchen.attribution import RUNS_FILE
    try:
        noted = _read(d / RUNS_FILE)
    except (OSError, ValueError):
        return runs_before
    got = noted.get(doc) if isinstance(noted, dict) else None
    return {str(k): str(v) for k, v in got.items()} if isinstance(got, dict) else runs_before


def _latest_runs(root: Path, doc: str | None) -> dict[str, str]:
    """{step: its finished run's name} for each of `doc`'s steps that has one (build/<step>/latest)."""
    out: dict[str, str] = {}
    if not doc:
        return out
    try:
        for f in (_docs_dir(root) / doc / "build").glob("*/latest"):
            out[f.parent.name] = f.read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001 - a folder that does not read: nothing is noted
        pass
    return out


def _run_finished(root: Path, doc: str, step: str) -> bool:
    """Has the step a finished run (build/<step>/latest names a run folder)? The runner writes `latest` last."""
    b = _docs_dir(root) / doc / "build" / step
    try:
        return (b / "runs" / (b / "latest").read_text(encoding="utf-8").strip()).is_dir()
    except OSError:
        return False


def _tail(path: Path) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return lines[-TAIL:]


LABELS = {"draft": "First draft", "review": "Review", "publish": "Publish", "rebuild": "Rebuild",
          "apply_points": "Apply your picks", "attribute": "Match changes to points"}


def label(tool) -> str:
    """What the Jobs panel calls a job: by the tool that started it (the mockup's labels), else the tool's name."""
    if tool in LABELS:
        return LABELS[tool]
    text = str(tool or "").replace("_", " ").replace("-", " ").strip()
    return text[:1].upper() + text[1:] if text else "Job"


def call_seconds(log: Path) -> list[float]:
    """The seconds of each model call the job's log says finished (its `dockitchen-progress` lines)."""
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for ln in text.splitlines():
        if ln.startswith(PROGRESS):
            try:
                out.append(max(0.0, float(ln[len(PROGRESS):].split()[0])))
            except (ValueError, IndexError):
                out.append(0.0)
    return out


def history_per_call(jobs_dir: Path, skip: str | None = None) -> float | None:
    """Mean seconds per model call over the workspace's last HISTORY finished (`done`) jobs that made one; None
    when none did."""
    done = []
    for d in sorted((p for p in jobs_dir.iterdir() if p.is_dir() and ID_RE.fullmatch(p.name)), reverse=True):
        if d.name == skip:
            continue
        try:
            job = _load(d)
        except JobError:
            continue
        if job.get("status") == "done":
            done.append(d)
        if len(done) == HISTORY:
            break
    secs = [s for d in done for s in call_seconds(d / "log.txt")]
    return sum(secs) / len(secs) if secs else None


_UNKNOWN = object()


PERCENT_CAP = 90    # `percent` while a job runs: never near 100 while a call is still to come


def last_phase(log: Path) -> tuple[str, str] | None:
    """(kind, text) of the job log's last phase line (engine/progress.py), None when it has none."""
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for ln in reversed(text.splitlines()):
        if ln.startswith(PHASE):
            kind, _, words = ln[len(PHASE):].strip().partition(" ")
            return (kind, words.strip()) if words.strip() else None
    return None


def _progress(job: dict, d: Path, history: float | None | object) -> dict:
    """`done_calls, estimate_calls, percent, left_s, phase` (Design call 13; `phase` 0.6.0). `history`: the
    workspace's seconds per call when the caller has it already (a list of jobs reads it once). No `left_s` once
    the estimate has run out (more calls than it said: the time left is not known), nor while the current call is an
    apply (its time follows the document's length, not the other calls' mean): `phase` says what runs instead."""
    secs = call_seconds(d / "log.txt")
    done, estimate = len(secs), job.get("estimate_calls")
    estimate = estimate if isinstance(estimate, int) and not isinstance(estimate, bool) and estimate > 0 else None
    status_ = job.get("status")
    if status_ == "done":
        percent = 100
    elif estimate:
        percent = min(PERCENT_CAP, int(100 * done / estimate))
    else:
        percent = None
    left, phase = None, None
    if status_ == "running":
        now = last_phase(d / "log.txt")
        phase = now[1] if now else None
        if estimate and done < estimate and not (now and now[0] == "apply"):
            if secs:
                per_call = sum(secs) / len(secs)
            else:
                if history is _UNKNOWN:
                    history = history_per_call(d.parent, skip=d.name)
                per_call = history if history is not None else DEFAULT_PER_CALL
            since = _since_last_line(job, d, bool(secs))
            left = max(1, round((estimate - done) * per_call - since))
    return {"done_calls": done, "estimate_calls": estimate, "percent": percent, "left_s": left, "phase": phase}


def _since_last_line(job: dict, d: Path, any_line: bool) -> float:
    """Seconds since the last progress line (its log's last change), else since the job started."""
    if any_line:
        try:
            return max(0.0, time.time() - (d / "log.txt").stat().st_mtime)
        except OSError:
            pass
    t0 = _parse_time(job.get("started_at"))
    return max(0.0, time.time() - t0) if t0 is not None else 0.0


def _status_of(d: Path, history=_UNKNOWN) -> dict:
    job = _checked(d)
    started, finished = job.get("started_at"), job.get("finished_at")
    t0, t1 = _parse_time(started), _parse_time(finished) if finished else time.time()
    elapsed = round(max(0.0, t1 - t0), 1) if t0 is not None and t1 is not None else None
    added, ran = job.get("added_steps"), job.get("ran_steps")
    return {"job": job["id"], "tool": job.get("tool"), "doc": job.get("doc"), "status": job.get("status"),
            "code": job.get("code"), "started_at": started, "finished_at": finished, "elapsed_s": elapsed,
            "step": job.get("step"), "path": job.get("path"), "progress": _tail(d / "log.txt"),
            **_progress(job, d, history), "label": label(job.get("tool")),
            "added_steps": [s for s in added if isinstance(s, str)] if isinstance(added, list) else [],
            "ran_steps": [s for s in ran if isinstance(s, str)] if isinstance(ran, list) else [],
            **({"dropped": job["dropped"]} if isinstance(job.get("dropped"), list) else {}),
            **({"usage_limit": job["usage_limit"]} if isinstance(job.get("usage_limit"), dict) else {})}


def status(job_id: str, root: Path | None = None) -> dict:
    """`{job, tool, doc, status, code, started_at, finished_at, elapsed_s, step, path, progress, done_calls,
    estimate_calls, percent, left_s, phase, label, added_steps, ran_steps}` (a cancelled job adds `dropped`);
    `ran_steps`: the steps whose run finished during the job; `code` is null until the job has finished, `progress`
    the last lines of its log. `percent` (null without an estimate) stays at most 90 until the job is done; `left_s`
    (seconds, at least 1) is set only while it runs, has an estimate with calls still to come, and is not applying
    review points; `phase` (null when not running, or before the first model call says) is what it is doing in
    plain words, such as "Reviewing (2 of 3)", "Choosing points" or "Applying 4 points"."""
    return _status_of(_folder(job_id, root))


def result(job_id: str, root: Path | None = None) -> dict:
    """The last call's JSON object once the job has finished (`done` or `failed`), else its status."""
    d = _folder(job_id, root)
    st = _status_of(d)
    if st["status"] in ("done", "failed") and (d / "result.json").is_file():
        return _read(d / "result.json")
    return st


def list_jobs(root: Path | None = None) -> list[dict]:
    """Every job's status, oldest first."""
    jobs_dir = _root(root) / DIR
    if not jobs_dir.is_dir():
        return []
    out = []
    history = history_per_call(jobs_dir)
    for d in sorted(p for p in jobs_dir.iterdir() if p.is_dir() and ID_RE.fullmatch(p.name)):
        try:
            out.append(_status_of(d, history))
        except JobError as e:
            jsonout.warn(str(e))
    return out


# --- cancel ---

def _ps() -> list[tuple[int, int, int]]:
    """(pid, ppid, pgid) of every live process (zombies left out): from /proc where there is one (Linux; needs no
    `ps`, which slim images lack), else POSIX `ps`; [] when neither can be read."""
    proc = Path("/proc")
    if (proc / "self" / "stat").is_file():
        rows = []
        for d in proc.iterdir():
            if not d.name.isdigit():
                continue
            try:
                text = (d / "stat").read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            fields = text[text.rfind(")") + 2:].split()     # after "pid (comm) ": state ppid pgrp ...
            if len(fields) >= 3 and fields[0] not in ("Z", "X"):
                try:
                    rows.append((int(d.name), int(fields[1]), int(fields[2])))
                except ValueError:
                    continue
        return rows
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,pgid=,stat="], capture_output=True, text=True,
                             timeout=10, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for ln in out.splitlines():
        parts = ln.split()
        if len(parts) >= 4 and not parts[3].startswith("Z"):
            try:
                rows.append((int(parts[0]), int(parts[1]), int(parts[2])))
            except ValueError:
                continue
    return rows


def _argv(pid: int) -> list[str] | None:
    """A live process's full command line: /proc/<pid>/cmdline (its exact argv) where there is one, else
    `ps -ww` (never cut to a terminal's width) split on spaces; None when it cannot be read."""
    f = Path("/proc") / str(pid) / "cmdline"
    if Path("/proc/self/cmdline").is_file():
        try:
            raw = f.read_bytes()
        except OSError:
            return None
        return raw.decode("utf-8", errors="replace").rstrip("\0").split("\0") if raw else None
    try:
        p = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True,
                           timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.split() if p.returncode == 0 and p.stdout.strip() else None


def _tree(group: int, known: set[int] = frozenset()) -> dict[int, int]:
    """{pid: pgid} of the live processes of process group `group`, the `known` ones still alive, and every process
    they started, in whatever group or session. Only what `ps` lists now: a pid that is gone is never named."""
    rows = _ps()
    pgid_of = {pid: pgid for pid, _, pgid in rows}
    found = {pid for pid, _, pgid in rows if pgid == group} | (set(known) & set(pgid_of))
    grew = True
    while grew:
        more = {pid for pid, ppid, _ in rows if ppid in found and pid not in found}
        found |= more
        grew = bool(more)
    found.discard(os.getpid())
    return {pid: pgid_of[pid] for pid in found}


def _signal(found: dict[int, int], sig: int) -> None:
    """Send `sig` to each process in `found` and to each of their groups (groups that have a live member, from the
    same `ps` reading; never this process's own)."""
    mine = os.getpgrp()
    for g in set(found.values()) - {mine}:
        try:
            portable.signal_group(g, sig)
        except OSError:
            pass
    for pid in found:
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def _kill_posix(group: int, known: set[int] | frozenset[int] = frozenset()) -> None:
    """Freeze the job's process group and everything started from it (SIGSTOP, so nothing starts more or is
    orphaned out of sight), then SIGKILL what `ps` still lists, again until nothing of it is left. `known`: pids seen
    earlier (before a SIGTERM): a child that was orphaned into a session of its own is still found through them."""
    known = set(known)
    stopped: set[int] = set()
    for _ in range(10):
        found = _tree(group, known)
        if not set(found) - stopped:
            break
        stopped |= set(found)
        known |= set(found)
        _signal(found, signal.SIGSTOP)
    for _ in range(10):
        found = _tree(group, known)         # read again: a pid that is gone is dropped, never re-killed
        if not found:
            return
        _signal(found, signal.SIGKILL)
        known = set(found)
        time.sleep(0.1)


def terminate_group(pgid: int, grace: float = CANCEL_GRACE_S) -> None:
    """Stop the process group `pgid` and everything started from it, politely first: the whole tree is captured
    BEFORE any signal (SIGTERM alone orphans a child that lives in a session of its own the moment its parent dies, and
    `ps` would no longer link them), every process in it gets SIGTERM, those still there after `grace` seconds are
    frozen and SIGKILLed. Windows: `taskkill /T /F`."""
    if portable.WINDOWS:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pgid)], capture_output=True)
        return
    found = _tree(pgid)
    if not found:
        return
    known = set(found)
    _signal(found, signal.SIGTERM)
    end = time.monotonic() + grace
    while time.monotonic() < end:
        if not _tree(pgid, known):
            return
        time.sleep(0.05)
    _kill_posix(pgid, known)


def _is_our_group(job: dict, d: Path, pid: int) -> bool:
    """Is process group `pid` the job's worker's? Its `.alive` lock is still held (a second read), and either `pid`
    lives, leads its own group and its command line ends in `job run <id>` (the worker, however it was launched:
    `-m dockitchen` or portable.dockitchen_cmd's `-c` launcher), or (the worker gone, a call it lent the lock to still
    running) a member of group `pid` runs dockitchen. Windows: the lock alone (no process groups there)."""
    if not portable.lock_held(d / ALIVE):
        return False
    if portable.WINDOWS:
        return True
    rows = _ps()
    worker = next((r for r in rows if r[0] == pid), None)
    if worker is not None:
        argv = _argv(pid)
        return worker[2] == pid and bool(argv) and argv[-3:] == ["job", "run", str(job.get("id"))]
    return any(pgid == pid and any("dockitchen" in a for a in (_argv(p) or [])) for p, _, pgid in rows)


def _kill(job: dict, d: Path, grace: float | None = None) -> bool:
    """Stop the job's worker, its calls and everything they started, when it is alive: its `.alive` lock is held
    (then its process group exists, and POSIX never gives a live group's id to another process), or this process
    started it (its Popen). A bare pid is never trusted: after a restart it may be another program's. Waits until
    the lock is free. Whether there was anything to stop. `grace`: how long SIGTERM gets (CANCEL_GRACE_S)."""
    grace = CANCEL_GRACE_S if grace is None else grace
    proc = _procs.pop(job.get("id"), None)
    pid = job.get("pid")
    held = portable.lock_held(d / ALIVE)
    if proc is not None and proc.poll() is not None and not held:
        proc = None                         # our worker ended, and nothing holds its lock: nothing to stop
    if proc is None and not held:
        return False
    if held and isinstance(pid, int) and pid > 0 and not _is_our_group(job, d, pid):
        jsonout.warn(f"job {job.get('id')}: its lock is held, but process {pid} is not its worker's group; nothing "
                     "was stopped")
        held = False
        if proc is None:
            return False
    if held and isinstance(pid, int) and pid > 0:     # first: while the tree is whole, nothing reparented yet
        terminate_group(pid, grace)
    if proc is not None:
        portable.kill_group(proc)       # POSIX: its group; Windows: its job object and `taskkill /T`
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
    end = time.monotonic() + grace
    while portable.lock_held(d / ALIVE) and time.monotonic() < end:
        time.sleep(0.05)
    return True


def stop_worker(job: dict, d: Path, grace: float = CANCEL_GRACE_S) -> bool:
    """Stop a running job's worker, its calls and everything they started (as `cancel` does, without its cleanup):
    SIGTERM, then SIGKILL after `grace`. job.json is left `running`: the caller settles it (the server's stop, 0.7.1).
    Whether there was anything to stop."""
    return _kill(job, d, grace)


def _remove_half_runs(root: Path, doc: str, since: float | None) -> None:
    """Remove the run folders the cut-off call left half-written: made since it started, with neither `inputs.yaml`
    (a finished run) nor `call.md` (a run that stopped and said why). Such a folder was never committed."""
    if not since:
        return
    build = _docs_dir(root) / doc / "build"
    if not build.is_dir():
        return
    for runs in build.glob("*/runs"):
        for run_dir in runs.iterdir():
            try:
                if (run_dir.is_dir() and run_dir.stat().st_mtime >= since - 1 and not (run_dir / "inputs.yaml").exists()
                        and not (run_dir / "call.md").exists()):
                    shutil.rmtree(run_dir)
            except OSError:
                continue
        for empty in (runs, runs.parent):
            try:
                empty.rmdir()       # only when nothing is left in it
            except OSError:
                break


def _drop(root: Path, doc: str, step: str) -> str | None:
    """`dockitchen drop <doc> <step>` as its own command (under auto-sync: its own commit; it inherits the sync lock
    cancel holds through $DOCKITCHEN_GIT_LOCK); its error, else None."""
    env = {**os.environ, "DOCKITCHEN_WORKSPACE": str(root)}
    env.pop(PROGRESS_ENV, None)
    p = subprocess.run(portable.dockitchen_cmd("--json", "drop", doc, step), cwd=root,
                       env=portable.dockitchen_env(env),
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode in (0, 1):
        return None
    err = _object(p.stdout, p.returncode, 1).get("error") or p.stderr.strip().splitlines()[-1:] or ["failed"]
    return err if isinstance(err, str) else err[0]


SYNC_WAIT = 60      # seconds cancel waits for the clone's git sync lock (a commit, pull or push in progress)


@contextlib.contextmanager
def _sync_lock(folder: Path, wait: float | None = None):
    """The clone's git sync lock (gitsync.lock's file), waiting at most `wait` seconds: yields whether it is held
    (True outside git, or when this process already holds it). While held, $DOCKITCHEN_GIT_LOCK names it, so the
    drops cancel runs go straight in."""
    from dockitchen import gitsync
    gd = gitsync._run(folder, "rev-parse", "--absolute-git-dir") if folder.is_dir() else None
    if gd is None or gd.returncode != 0 or not gd.stdout.strip():
        yield True
        return
    f = str(Path(gd.stdout.strip()) / gitsync.LOCK_FILE)
    if gitsync._held.get(f) or os.environ.get(gitsync.ENV_LOCK) == f:
        with gitsync.lock(folder):
            yield True
        return
    fh = Path(f).open("a+b")
    end = time.monotonic() + (SYNC_WAIT if wait is None else wait)
    got = portable._lock_nb(fh)
    while not got and time.monotonic() < end:
        time.sleep(0.05)
        got = portable._lock_nb(fh)
    before = os.environ.get(gitsync.ENV_LOCK)
    if got:
        gitsync._held[f] = 1
        os.environ[gitsync.ENV_LOCK] = f
    try:
        yield got
    finally:
        if got:
            gitsync._held[f] = 0
            if before is None:
                os.environ.pop(gitsync.ENV_LOCK, None)
            else:
                os.environ[gitsync.ENV_LOCK] = before
        fh.close()              # gives the lock back


def _push_ahead(folder: Path, start_head: str | None) -> None:
    """Under auto-sync: when the clone has commits its upstream lacks and every one of them descends from the commit
    the clone was at when the job started (`start_head`: so they are the job's own, cut off before their push), push
    them, so origin is never left behind. Anything else ahead (a commit made before the job, or not on top of its
    start) is not pushed: a warning says so."""
    from dockitchen import gitsync
    try:
        if not folder.is_dir() or gitsync.sync_mode(folder) != "auto" or gitsync._upstream(folder) is None:
            return
        ahead = gitsync._run(folder, "rev-list", "@{u}..HEAD")
        shas = ahead.stdout.split() if ahead.returncode == 0 else []
        if not shas:
            return
        own = bool(start_head) and all(
            sha != start_head and gitsync._run(folder, "merge-base", "--is-ancestor", start_head, sha).returncode == 0
            for sha in shas)
        if not own:
            jsonout.warn(f"{len(shas)} commits are not pushed (not all of them are this job's); push them yourself "
                         "(git push)")
            return
        gitsync.push_head(folder)
    except Exception as e:  # noqa: BLE001 - the cancel itself is done; the push is said, not raised
        jsonout.warn(f"the job's commits are not pushed: {e}")


def cancel(job_id: str, root: Path | None = None) -> dict:
    """Cancel a running (or lost) job: `{job, status: "cancelled", dropped: [step]}`.

    The job is marked cancelled (so a worker that has not started runs nothing). Then, holding the clone's git sync
    lock (waiting at most SYNC_WAIT; a kill never cuts a commit, pull or push), a job that is alive is killed with
    everything it started, the half-written runs of the call that was cut off are removed, each step the job added
    whose run did not finish is dropped (newest first), and commits the job made but did not push are pushed (auto
    sync). A lost job is never killed: its pid may be another program's now. JobError for a finished job."""
    d = _folder(job_id, root)
    root = d.parent.parent.parent
    with _lock(root):
        job = _load(d)
        if job.get("status") not in ("running", "lost"):
            raise JobError(f"job {job_id} has finished")
        was_running = job.get("status") == "running"
        job = {**job, "status": "cancelled", "finished_at": _now()}
        _write(d / "job.json", job)
    doc = job.get("doc")
    folder = _docs_dir(root) / doc if doc else root
    dropped: list[str] = []
    with _sync_lock(folder if folder.is_dir() else root) as got:
        if not got:
            jsonout.warn(f"a git commit, pull or push was still running after {SYNC_WAIT} s; the job was stopped "
                         "anyway: check git status")
        if was_running:
            _kill(job, d)
        job = _load(d)
        spent = spend_so_far(job, root)         # before the half-written runs go: the calls already made were paid for
        if doc:
            _remove_half_runs(root, doc, job.get("call_started_at"))
            places = {s for s in job.get("hero_placeholders") or [] if isinstance(s, str)}
            dropped = _drop_added(root, doc, job, keep_finished=places)
            _push_ahead(folder, job.get("start_head"))
        with _lock(root):
            _write(d / "job.json", {**_load(d), "dropped": dropped, "steps_before_call": None,
                                    "call_started_at": None, **({"cost_usd": spent} if spent is not None else {})})
    return {"job": job_id, "status": "cancelled", "dropped": dropped}


# --- the command ---

def _line(st: dict) -> str:
    out = f"{st['job']}  {st['status']}  {st['tool']}  {st['doc'] or '-'}"
    return out + (f"  {st['elapsed_s']}s" if st["elapsed_s"] is not None else "")


def _say_status(st: dict) -> None:
    on = f" on {st['doc']}" if st["doc"] else ""
    took = f", {st['elapsed_s']}s" if st["elapsed_s"] is not None else ""
    print(f"job {st['job']}: {st['status']} ({st['tool']}{on}{took})")
    if st["code"] is not None:
        print(f"exit {st['code']}")
    if st["step"]:
        print(f"step {st['step']}: {st['path']}")
    if st["progress"]:
        print("progress:")
        for ln in st["progress"]:
            print(f"  {ln}")


def _put_status(st: dict) -> None:
    """The status's keys in the envelope; the job's exit code as `job_code` (the envelope's `code` is this
    command's)."""
    jsonout.put(**{k: v for k, v in st.items() if k != "code"}, job_code=st["code"])


def _cmd_result(job_id: str) -> int:
    """A finished job: its last call's text and object, and that call's exit code. Running: its status (exit 0).
    Lost: exit 2 (it will never have a result)."""
    d = _folder(job_id, None)
    st = _status_of(d)
    if st["status"] == "running":
        _say_status(st)
        _put_status(st)
        return 0
    if st["status"] == "cancelled":
        print(f"error: job {job_id} was cancelled; its log: {DIR}/{job_id}/log.txt", file=sys.stderr)
        return 2
    if st["status"] == "lost" or not (d / "result.json").is_file():
        print(f"error: job {job_id} was lost: its worker stopped before it finished; its log: "
              f"{DIR}/{job_id}/log.txt", file=sys.stderr)
        return 2
    res = _read(d / "result.json")
    if st["status"] == "paused":        # a usage limit: exit 75 and its object, not the failure's 2
        print(f"error: {res.get('error', 'usage limit reached')}", file=sys.stderr)
        jsonout.put(error=res.get("error"), usage_limit=res.get("usage_limit"))
        return USAGE_LIMIT_EXIT
    if "error" in res:
        print(f"error: {res['error']}", file=sys.stderr)
        return 2
    for ln in res.get("lines", []):
        print(ln)
    for w in res.get("warnings", []):
        jsonout.warn(w)
    jsonout.put(**{k: v for k, v in res.items() if k not in ("code", "lines", "warnings")})
    return int(st["code"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen job", description="Background jobs: what they did and how far "
                                 "they got.")
    sp = ap.add_subparsers(dest="action", required=True)
    sp.add_parser("list", help="every job, oldest first")
    q = sp.add_parser("status", help="a job's status and the last lines of its log")
    q.add_argument("job")
    q = sp.add_parser("result", help="a finished job's result (its last command's output and exit code)")
    q.add_argument("job")
    q = sp.add_parser("cancel", help="stop a running job and drop the steps it added that did not finish")
    q.add_argument("job")
    q = sp.add_parser("run", help="run a job (internal: the worker a job starts)")
    q.add_argument("job")
    q.add_argument("--json", action="store_true", help=argparse.SUPPRESS)     # the worker prints nothing anyway
    args = ap.parse_args(argv)
    try:
        if args.action == "run":
            return run(args.job)
        if args.action == "list":
            rows = list_jobs()
            for st in rows:
                print(_line(st))
            if not rows:
                print("no jobs")
            jsonout.put(jobs=rows)
            return 0
        if args.action == "cancel":
            out = cancel(args.job)
            kept = ", ".join(out["dropped"])
            print(f"job {out['job']}: cancelled" + (f"; dropped {kept}" if kept else "; no step to drop"))
            jsonout.put(**out)
            return 0
        if args.action == "status":
            st = status(args.job)
            _say_status(st)
            _put_status(st)
            return 0
        return _cmd_result(args.job)
    except JobError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
