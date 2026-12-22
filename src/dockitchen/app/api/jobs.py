"""The Jobs panel's API (Step 2.5, Task 7; Design calls 13 and 16j).

    GET  /api/jobs                  {jobs: [status...]}: this workspace's running jobs (newest first), then the 20
                                    newest that finished within 24 hours. Each is `jobs.status` (without its log
                                    tail) plus `title` (the document's title) and `detail` (the panel's line; for a
                                    queued job while the server drains for an upgrade, `DRAINING_QUEUED`).
    POST /api/jobs/{job}/cancel     the executor's cancel on a server (a queued job never runs), else `dockitchen job
                                    cancel <job>` as a child process: {job, status, dropped}

A `jobs` watcher sends the `jobs` event when a job folder's job.json or log.txt changes (names and sizes only).
"""
from __future__ import annotations

import re
import time
from datetime import datetime
from pathlib import Path

from dockitchen import jobs
from dockitchen.app import bridge, watch
from dockitchen.app.routes import Request, route

FINISHED_SHOWN = 20
FINISHED_WITHIN = 24 * 3600         # seconds
DONE_TEXT = {"draft": "First draft written. Open the document to read it.",
             "review": "Review done. Open the document to see the picks.",
             "publish": "Published. Open the document to see where.",
             "rebuild": "Rebuilt. Open the document to see the new text.",
             "apply_points": "Your picks are applied. Open the document to see the new text."}
NOTHING_SAVED = "Stopped. Nothing was saved."
KEPT = "Stopped. Kept what finished: {steps}."
STOPPING = "Stopping. Removing the steps it had not finished."
LOST = "Stopped before it finished: its process ended (the machine restarted, or it was killed)."


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _when(st: dict) -> float:
    for key in ("finished_at", "started_at"):
        try:
            return datetime.fromisoformat(str(st.get(key))).timestamp()
        except ValueError:
            continue
    return 0.0


def _error_of(job: str, root: Path) -> str:
    try:
        res = jobs.result(job, root)
    except jobs.JobError:
        return ""
    text = str(res.get("error") or "") if isinstance(res, dict) else ""
    return " ".join(text.split())[:200]


def detail(st: dict, root: Path, draining: bool = False) -> str:
    """The panel's line under a job (the mockup's `detail`, `doneText` and "Stopped. Nothing was saved."). `draining`:
    the server is being upgraded, and a queued job says so."""
    s = st.get("status")
    if s == "queued":
        if draining:
            from dockitchen.server.busy import DRAINING_QUEUED
            return DRAINING_QUEUED
        return "Waiting to start"
    if s == "running":
        done, est = st.get("done_calls") or 0, st.get("estimate_calls")
        calls = f"{done} of {_plural(est, 'model call')} done" if est else f"{_plural(done, 'model call')} done"
        return f"{st['phase']} · {calls}" if st.get("phase") else calls
    if s == "done":
        return DONE_TEXT.get(str(st.get("tool")), "Done.")
    if s == "cancelled":
        if "dropped" not in st:         # the cancel is still dropping
            return STOPPING
        dropped = set(st.get("dropped") or [])
        kept = [a for a in (st.get("added_steps") or []) + (st.get("ran_steps") or []) if a not in dropped]
        kept = list(dict.fromkeys(kept))
        if not kept:
            return NOTHING_SAVED
        return KEPT.format(steps=", ".join(kept))
    if s == "failed":
        err = _error_of(st["job"], root)
        return f"Stopped with an error: {err}" if err else "Stopped with an error."
    if s == "paused":
        return "Paused: the model's usage limit is reached. It can run again once the limit resets."
    return LOST


def title(doc: str | None, cache: dict) -> str:
    """The document's title: the first `# ` heading of its shared text, else of its brief, else its name."""
    if not doc:
        return ""
    if doc in cache:
        return cache[doc]
    out = doc
    try:
        from dockitchen.engine import heads
        from dockitchen.engine.config import doc_paths
        p = doc_paths(doc)
        texts = [heads.main_text(p.root)] if p.root.is_dir() else []
        if p.seed.is_file():
            texts.append(p.seed.read_text(encoding="utf-8", errors="replace"))
        for text in texts:
            m = re.search(r"^# (.+)$", text, re.M)
            if m:
                out = m.group(1).strip()
                break
    except Exception:  # noqa: BLE001 - a document that does not read keeps its name
        pass
    cache[doc] = out
    return out


def listing(root: Path, now: float | None = None, draining: bool = False) -> list[dict]:
    """Running jobs first (newest first), then the newest finished ones of the last 24 hours. `draining`: as `detail`."""
    now = time.time() if now is None else now
    rows = jobs.list_jobs(root)
    running = sorted((r for r in rows if r["status"] in jobs.LIVE), key=_when, reverse=True)
    ended = sorted((r for r in rows if r["status"] not in jobs.LIVE and now - _when(r) <= FINISHED_WITHIN),
                   key=_when, reverse=True)[:FINISHED_SHOWN]
    titles: dict = {}
    out = []
    for st in running + ended:
        row = {k: v for k, v in st.items() if k != "progress"}
        row["live"] = st["status"] in jobs.LIVE         # the page asks this, never the status names
        row["title"] = title(st.get("doc"), titles)
        row["detail"] = detail(st, root, draining)
        out.append(row)
    return out


@route("GET", "/api/jobs")
def list_(req: Request) -> dict:
    with bridge.reads():
        return {"jobs": listing(bridge.root(), draining=bridge.draining())}


@route("POST", "/api/jobs/{job}/cancel")
def cancel(req: Request) -> dict:
    return bridge.cancel_job(req.params["job"], req.account)


# --- the watcher: job.json and log.txt sizes and times, no contents ---

def scan() -> tuple:
    d = bridge.root() / jobs.DIR
    if not d.is_dir():
        return ()
    out = []
    for p in sorted(d.iterdir()):
        if not jobs.ID_RE.fullmatch(p.name):
            continue
        sig = [p.name]
        for name in ("job.json", "log.txt"):
            try:
                s = (p / name).stat()
                sig += [s.st_size, s.st_mtime_ns]
            except OSError:
                sig += [None, None]
        out.append(tuple(sig))
    return tuple(out)


def on_change(old, new) -> list[tuple[str, dict]]:
    return [("jobs", {})]


watch.register("jobs", scan, on_change, every=1.0)
