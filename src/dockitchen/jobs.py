"""Background jobs (Step 2.4, Design call 4): long commands run by a detached worker, so a caller (the MCP server)
can start one, return at once, and poll it. `dockitchen job list | status <id> | result <id>`; `job run <id>` is the
worker itself (internal, never wrapped by --json).

A job is a list of CLI calls run one after another, each as `python -m dockitchen --json <call>` in the workspace.
Before a call runs, `{step}` in its arguments becomes the `step` the call before put in its JSON object, and
`{file:<name>}` the path of a file the job was started with (free text: a body with newlines, quotes or `$(...)` is
written to a file and never passes through argv quoting or a shell). The job stops after a call that exits 2.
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

`status` is `running`, then `done` (the last call exited 0 or 1) or `failed` (a call exited 2); a `running` job
whose worker is gone (killed, the machine restarted) is `lost`, and stays so. One live job per document: starting a
second on a document with a running job is refused, naming the first.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from dockitchen import jsonout, portable

DIR = ".dockitchen/jobs"
ID_RE = re.compile(r"j\d{8}-\d{6}-[0-9a-f]{6}")
FILE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_SUB = re.compile(r"\{step\}|\{file:([^{}]*)\}")
TAIL = 5            # lines of log.txt that `status` shows as `progress`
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
    return json.loads(path.read_text(encoding="utf-8"))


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
        if job.get("doc") == doc and job.get("status") == "running" and _alive(job, d):
            return d.name
    return None


def _check_calls(calls) -> list[list[str]]:
    if not isinstance(calls, list) or not calls:
        raise JobError("a job needs at least one call")
    for call in calls:
        if not isinstance(call, list) or not call or not all(isinstance(a, str) for a in call):
            raise JobError("each call of a job is a non-empty list of strings")
    return [list(c) for c in calls]


def start(root: Path, tool: str, doc: str | None, calls: list[list[str]], files: dict[str, str] | None = None,
          estimate_calls: int | None = None) -> dict:
    """Write a job and start its worker: `{job, status, doc, estimate_calls}`. JobError when a live job already has
    `doc`, or the calls or file names are malformed."""
    root = Path(root).resolve()
    calls = _check_calls(calls)
    files = dict(files or {})
    for name, text in files.items():
        if not _plain_name(name) or not isinstance(text, str):
            raise JobError(f"a job's file needs a plain name (letters, digits, . _ -) and text: {name!r}")
    jobs_dir = ensure_dir(root)
    with _lock(root):
        if doc is not None:
            live = _live_on(jobs_dir, doc)
            if live:
                raise JobError(f"job {live} is still running on {doc}")
        job_id = new_id()
        while (jobs_dir / job_id).exists():
            job_id = new_id()
        d = jobs_dir / job_id
        (d / "files").mkdir(parents=True)
        for name, text in files.items():
            (d / "files" / name).write_bytes(text.encode("utf-8"))
        (d / "log.txt").write_text("", encoding="utf-8")
        job = {"id": job_id, "tool": tool, "doc": doc, "calls": calls, "status": "running", "pid": None,
               "started_at": _now(), "workspace": str(root), "estimate_calls": estimate_calls}
        _write(d / "job.json", job)
        env = {**os.environ, "DOCKITCHEN_WORKSPACE": str(root)}
        try:
            proc = portable.popen_group([sys.executable, "-m", "dockitchen", "job", "run", job_id], cwd=root,
                                        env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL)
        except OSError as e:
            _write(d / "job.json", {**job, "status": "failed", "code": 2, "finished_at": _now()})
            raise JobError(f"could not start the job's worker: {e}") from None
        _procs[job_id] = proc
        _write(d / "job.json", {**job, "pid": proc.pid})
    return {"job": job_id, "status": "running", "doc": doc, "estimate_calls": estimate_calls}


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
    with _lock(root):
        job = _load(d)
        if job.get("status") != "running":      # marked lost (or ended) before this worker got here: run nothing
            alive.close()
            return 2
        job = {**job, "locked": True}
        _write(d / "job.json", job)
    calls = job["calls"]
    step = path = None
    with (d / "log.txt").open("a", encoding="utf-8") as log:
        try:
            step, path, code, obj = _calls(d, root, calls, log, alive)
        except Exception as e:  # noqa: BLE001 - the job must end failed, not stay running
            obj, code = {"error": f"the job's worker failed: {type(e).__name__}: {e}", "code": 2}, 2
            log.write(f"--- {obj['error']}\n")
    if code not in (0, 1):
        code = 2
    obj = {**obj, "code": code} if "error" in obj else obj
    _write(d / "result.json", obj)
    _update(d, status="failed" if code == 2 else "done", code=code, step=step, path=path, finished_at=_now())
    alive.close()
    return code


def _calls(d: Path, root: Path, calls: list[list[str]], log, alive) -> tuple:
    """Run the calls in order, logging to `log`: (step, path, last exit code, last object)."""
    step, path, code, obj = None, None, 0, {"error": "the job ran no call", "code": 2}
    for n, call in enumerate(calls, 1):
        try:
            argv = [_substitute(a, step, d / "files") for a in call]
        except _CallFailed as e:
            obj, code = {"error": f"call {n}: {e}", "code": 2}, 2
            log.write(f"--- call {n}/{len(calls)}: {e}\n")
            break
        log.write(f"--- call {n}/{len(calls)}: dockitchen {' '.join(argv)}\n")
        log.flush()
        lend = {} if portable.WINDOWS else {"pass_fds": (alive.fileno(),)}     # the call keeps the job alive
        p = subprocess.run([sys.executable, "-m", "dockitchen", "--json", *argv], cwd=root,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
                           text=True, encoding="utf-8", errors="replace", **lend)
        code = p.returncode
        obj = _object(p.stdout, code, n)
        if obj.get("step"):
            step, path = obj["step"], obj.get("path")
        log.write(f"--- call {n} exit {code}\n")
        log.flush()
        if code == 2:
            break
        if n < len(calls):
            _update(d, step=step, path=path)
    return step, path, code, obj


def _tail(path: Path) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return lines[-TAIL:]


def _status_of(d: Path) -> dict:
    job = _checked(d)
    started, finished = job.get("started_at"), job.get("finished_at")
    t0, t1 = _parse_time(started), _parse_time(finished) if finished else time.time()
    elapsed = round(max(0.0, t1 - t0), 1) if t0 is not None and t1 is not None else None
    return {"job": job["id"], "tool": job.get("tool"), "doc": job.get("doc"), "status": job.get("status"),
            "code": job.get("code"), "started_at": started, "finished_at": finished, "elapsed_s": elapsed,
            "step": job.get("step"), "path": job.get("path"), "progress": _tail(d / "log.txt")}


def status(job_id: str, root: Path | None = None) -> dict:
    """`{job, tool, doc, status, code, started_at, finished_at, elapsed_s, step, path, progress}`; `code` is null
    until the job has finished, `progress` the last lines of its log."""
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
    for d in sorted(p for p in jobs_dir.iterdir() if p.is_dir() and ID_RE.fullmatch(p.name)):
        try:
            out.append(_status_of(d))
        except JobError as e:
            jsonout.warn(str(e))
    return out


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
    if st["status"] == "lost" or not (d / "result.json").is_file():
        print(f"error: job {job_id} was lost: its worker stopped before it finished; its log: "
              f"{DIR}/{job_id}/log.txt", file=sys.stderr)
        return 2
    res = _read(d / "result.json")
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
        if args.action == "status":
            st = status(args.job)
            _say_status(st)
            _put_status(st)
            return 0
        return _cmd_result(args.job)
    except JobError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
