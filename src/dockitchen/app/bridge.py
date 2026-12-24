"""The app's bridge to the workspace (Step 2.5, Design calls 4 and 5).

Reads run in this process under one lock (`reads()`), which first clears the engine's module caches so a read after
a pull sees the new files. Reads write nothing: no `flow_canvas.build_canvas`, `library.build`,
`library.canvas_status` or `library.thumb`. The caches cleared (`grep -n "lru_cache\\|_cache\\b\\|_CACHE"` and the
module-level memos): `workspace._load` (the workspace settings, per root) and `library._TIMES` (git times of runs).
The plugin registry's entry points are not cleared: installed packages do not change with a pull.

Every write is a CLI command in a child process, its own outermost command (auto-sync, claims and notifications as
when a person types it):
- `run_cli(argv, files)`: `mcp_tools.run_sync`, the argv as JSON on the child's stdin (never on a command line), free
  text in `files` (name -> text, or bytes for an upload) referred to as `{file:<name>}`, in a folder only this user
  can read, removed when the command ends; at most `mcp_tools.TIMEOUT` seconds.
- `start_job(tool, doc, calls, files, estimate_calls)`: `jobs.start`, a background job; one live job per document
  (a second → 409 naming the first). A job's calls are on its worker's command line and in job.json: they carry
  identifiers and `{file:<name>}` only, the text in the job's files.
Identifiers from a request are checked with `check(kind, value)` against `routes.PARAMS` before anything runs.
"""
from __future__ import annotations

import re
import threading
from contextvars import ContextVar
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from dockitchen import jobs, mcp_tools
from dockitchen.identity import Requester
from dockitchen.app.routes import PARAMS, ApiError

_lock = threading.RLock()
current_requester: ContextVar[Requester | None] = ContextVar("current_requester", default=None)
_root: Path | None = None
current_server: ContextVar = ContextVar("current_server", default=None)    # the request's `req.server` (`server.web.Web`)
_STILL_RUNNING = re.compile(r"job (\S+) is still running on ")


def set_root(root: Path) -> None:
    global _root
    _root = Path(root).resolve()


def executor():
    """`(executor, backend)` of the server this request came to; None when no server is set (`current_server` unset:
    a handler called outside a request, as some tests do). A serve app whose executor is gone (it is stopping) is 503, never a bare
    `jobs.start` that skips the backend check and the budgets. The executor comes from the request's own app, not from
    a process-wide setting: two apps in one process each keep theirs."""
    srv = current_server.get()
    if srv is None:
        return None
    if srv.executor is None:
        raise ApiError(503, "the server is shutting down: try again when it is back")
    from dockitchen.server.config import resolved_backend
    return srv.executor, resolved_backend(srv.cfg)


def require_model() -> None:
    """409 (the executor's own refusal, `NO_MODEL`) when this request's server is a laptop with no model chosen yet: a
    route that makes something before its job starts asks first, so nothing is made for a job that cannot run."""
    srv = current_server.get()
    cfg = getattr(srv, "cfg", None)
    if not getattr(cfg, "laptop", False):
        return
    from dockitchen.server import laptop
    from dockitchen.server.executor import NO_MODEL
    if not laptop.credential_set(cfg):
        raise ApiError(409, NO_MODEL, setup=True)


def busy(doc: str) -> dict | None:
    """The busy answer for `doc` on this request's server (who runs what on it, since when, `activity` the page's line:
    "Bea (via Claude Code) is running a review"); None when no job holds it, or there is no server."""
    srv = current_server.get()
    ex = getattr(srv, "executor", None) if srv is not None else None
    if ex is None:
        return None
    from dockitchen.server.busy import activity
    answer = ex.busy_answer(doc)
    return {**answer, "activity": activity(answer)} if answer is not None else None


def draining() -> bool:
    """Is this request's server draining for an upgrade (`dockitchen serve drain`)? False with no server."""
    srv = current_server.get()
    ex = getattr(srv, "executor", None) if srv is not None else None
    return bool(ex is not None and ex.draining())


def root() -> Path:
    if _root is None:
        raise RuntimeError("the app's workspace root is not set (bridge.set_root)")
    return _root


def clear_caches() -> None:
    from dockitchen import library, workspace
    workspace._load.cache_clear()
    library._TIMES = None


@contextmanager
def reads() -> Iterator[None]:
    """Hold the read lock (one reader at a time in this process) with fresh module caches."""
    with _lock:
        clear_caches()
        yield


def check(kind: str, value) -> str:
    """`value` when it matches the pattern of `kind` (a `routes.PARAMS` key), else ApiError 400."""
    if kind not in PARAMS:
        raise ValueError(f"no pattern for {kind!r}")
    if not isinstance(value, str) or not re.fullmatch(PARAMS[kind], value):
        raise ApiError(400, f"{kind} is not valid")
    return value


def _check_files(argv: list[str], files: dict[str, str | bytes]) -> None:
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        raise ApiError(500, "internal: a command is a non-empty list of strings")
    for name, text in files.items():
        # bytes only for a synchronous command's upload (image.add, 2026-12-14); a job's files stay text
        if not jobs._plain_name(name) or not isinstance(text, (str, bytes)):
            raise ApiError(500, f"internal: a file needs a plain name and text or bytes: {name!r}")
    for a in argv:
        if "\x00" in a:
            raise ApiError(400, "an argument may not hold a NUL character")
        for m in jobs._SUB.finditer(a):
            if m.group(0) == "{step}" or m.group(1) not in files:
                raise ApiError(500, f"internal: {m.group(0)} cannot be resolved")


def run_cli(argv: list[str], files: dict[str, str | bytes] | None = None, raise_on_error: bool = True,
            extra_env: dict[str, str] | None = None) -> dict:
    """Run `dockitchen --json <argv>` in a child process: the command's JSON object. An object with `error` raises
    ApiError (400 when the command exited 2, else 409) unless `raise_on_error=False`. `extra_env`: see run_sync."""
    files = dict(files or {})
    _check_files(argv, files)
    try:
        obj = mcp_tools.run_sync(list(argv), root(), files, current_requester.get(), extra_env=extra_env)
    except (mcp_tools.ArgError, OSError) as e:
        raise ApiError(500, f"the command could not run: {e}") from None
    if "error" in obj and raise_on_error:
        raise ApiError(400 if obj.get("code") == 2 else 409, str(obj["error"]))
    return obj


def start_job(tool: str, doc: str | None, calls: list[list[str]], files: dict[str, str] | None = None,
              estimate_calls: int | None = None, stop_on: int = 2, person: bool = False) -> dict:
    """Start a background job (`stop_on=1`: no call runs after one that stops, exit 1; `person`: the app's Publish box
    or Unpublish, a person's publish, live_gate.py):
    `{job, status, doc, estimate_calls}`. A live job on `doc` → ApiError 409
    `{"error": "job <id> is still running on <doc>", "job": "<id>"}`."""
    files = dict(files or {})
    if doc is not None:
        check("doc", doc)
    if not isinstance(calls, list) or not calls:
        raise ApiError(500, "internal: a job needs at least one call")
    for n, call in enumerate(calls):
        if not isinstance(call, list) or not call or not all(isinstance(a, str) for a in call):
            raise ApiError(500, "internal: a job's call is a non-empty list of strings")
        for a in call:
            if "\x00" in a or "\n" in a or "\r" in a:
                raise ApiError(500, "internal: free text goes in a job's files, never in its calls")
            for m in jobs._SUB.finditer(a):
                if m.group(0) == "{step}":
                    # jobs.py fills {step} from the call before, so the first call has nothing to fill it from
                    if n == 0:
                        raise ApiError(400, "{step} needs a call before it, to give the step")
                elif m.group(1) not in files:
                    raise ApiError(400, f"{m.group(0)} names a file this job was not given")
    served = executor()
    if served is not None:
        return _submit_job(*served, tool, doc, calls, files, estimate_calls, stop_on, person)
    try:
        return jobs.start(root(), tool, doc, calls, files, estimate_calls, stop_on, current_requester.get(),
                          person=person)
    except jobs.JobError as e:
        m = _STILL_RUNNING.match(str(e))
        if m:
            raise ApiError(409, str(e), job=m.group(1)) from None
        raise ApiError(400, str(e)) from None


def _submit_job(ex, backend: str, tool: str, doc: str | None, calls: list[list[str]], files: dict[str, str],
                estimate_calls: int | None, stop_on: int, person: bool = False) -> dict:
    """The server's way: a `JobRequest` for the resolved backend, asked by the signed-in account, to the executor.
    A busy document is 409 with the busy answer (`{"error": line, "busy": true, "by", "via", "action", "job", ...}`),
    a budget that does not allow it 429."""
    from dockitchen.server.busy import BudgetExceeded, Busy
    requester = current_requester.get()
    if requester is None:                       # fail closed: a job always belongs to an account
        raise ApiError(403, "a job needs the account that asks for it")
    if doc is not None and (root() / jobs.DIR).is_dir():
        live = jobs._live_on(root() / jobs.DIR, doc)
        if live:
            answer = ex.busy_answer(doc)        # a table row says who and since when; a job the CLI started has none
            if answer is None:
                raise ApiError(409, f"job {live} is still running on {doc}", job=live)
            raise ApiError(409, answer["line"], **{k: v for k, v in answer.items() if k != "line"})
    req = jobs.JobRequest(tool=tool, doc=doc, calls=calls, files=files, requester=requester, backend=backend,
                          estimate_calls=estimate_calls or 0, stop_on=stop_on, person=person)
    try:
        started = ex.submit(req)
    except Busy as e:
        raise ApiError(409, e.result["line"], **{k: v for k, v in e.result.items() if k != "line"}) from None
    except BudgetExceeded as e:
        raise ApiError(429, e.result.get("line", "over budget"),
                       **{k: v for k, v in e.result.items() if k != "line"}) from None
    except jobs.JobError as e:
        raise ApiError(400, str(e)) from None
    return {**started, "estimate_calls": estimate_calls}


def cancel_job(job: str, account=None) -> dict:
    """Cancel `job`: on a server through the executor (a queued job is cancelled without ever running, the row says
    `cancelled`), else (no server set) `dockitchen job cancel`. Only the job's requester or an admin (`account.role`) may:
    403 otherwise. A job the CLI started has no row: on a server only an admin may cancel it."""
    from dockitchen.server.busy import NotAllowed
    check("job", job)
    served = executor()
    if served is not None:
        admin = getattr(account, "role", None) == "admin"
        try:
            return served[0].cancel(job, current_requester.get(), is_admin=admin)
        except NotAllowed as e:
            raise ApiError(403, str(e)) from None
        except jobs.JobError as e:
            if not str(e).startswith("no job "):
                raise ApiError(400, str(e)) from None
        if not admin:
            raise ApiError(403, "only an admin may cancel a job the command line started")
    return run_cli(["job", "cancel", job])
