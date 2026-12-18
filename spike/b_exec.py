"""Spike B (throwaway): a jobs table in pgserver and a ~100-line executor with process-group kill."""
from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
from pathlib import Path

from sqlalchemy import create_engine, text

from dockitchen import jobs, portable

GRACE = 10.0
DDL = """CREATE TABLE IF NOT EXISTS job (
 id text PRIMARY KEY, tool text, doc text, requester_id text, via text, backend text,
 status text NOT NULL DEFAULT 'queued', estimate_calls int, created timestamptz DEFAULT now(),
 claimed timestamptz, started timestamptz, finished timestamptz, pid int, error text,
 made_commit bool DEFAULT false, cost_usd numeric, resets_at timestamptz, reported bool)"""

WORKER = """import os, subprocess, sys, time, json
# fake backend call: starts a grandchild `sleep 600` in a session of its own, notes pids, blocks
g = subprocess.Popen(["sleep", "600"], start_new_session=True)
open(sys.argv[1] + "/pids", "w").write(f"{os.getpid()} {g.pid}")
os.makedirs(sys.argv[1] + "/.dockitchen/half-run", exist_ok=True)   # a half-written run (git-ignored)
if os.environ.get("SPIKE_HANDLE_TERM") == "1":
    import signal; signal.signal(signal.SIGTERM, lambda *a: sys.exit(143))
while True:
    time.sleep(0.05)
"""


def terminate_group(pgid: int, grace: float = GRACE, known: set[int] = frozenset()) -> str:
    """SIGTERM the group, wait up to `grace` for the pids in `known` (the tree captured BEFORE the cancel: the group
    alone is not enough, a session child is orphaned the moment its parent dies), then SIGSTOP + SIGKILL what is left
    with jobs._tree/_signal (jobs._kill_posix cannot be told `known`, so its loop is repeated here)."""
    known = set(known) | set(jobs._tree(pgid))
    try:
        portable.signal_group(pgid, signal.SIGTERM)
    except OSError:
        pass
    end = time.monotonic() + grace
    while time.monotonic() < end:
        if not [p for p in known if not _zombie(p)]:
            return "term"
        time.sleep(0.1)
    for _ in range(10):
        found = jobs._tree(pgid, known)
        if not set(found) - known:
            break
        known |= set(found)
        jobs._signal(found, signal.SIGSTOP)
    for _ in range(10):
        found = {p: g for p, g in jobs._tree(pgid, known).items() if not _zombie(p)}
        if not found:
            break
        jobs._signal(found, signal.SIGKILL)
        time.sleep(0.1)
    return "kill"


def _zombie(pid: int) -> bool:
    import subprocess
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return not out or out.startswith("Z")


class Executor:
    def __init__(self, uri: str, docdir: Path):
        self.engine = create_engine(uri)
        self.docdir = docdir
        self.procs: dict[str, object] = {}
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)
        with self.engine.begin() as c:
            c.execute(text(DDL))

    def submit(self, job_id: str) -> None:
        with self.engine.begin() as c:
            c.execute(text("INSERT INTO job(id, tool, doc, requester_id, via, backend, estimate_calls) "
                           "VALUES (:i,'rebuild','alpha','u1','mcp','fake',1)"), {"i": job_id})

    def tick(self) -> None:
        with self.engine.begin() as c:
            row = c.execute(text("SELECT id FROM job WHERE status='queued' ORDER BY created "
                                 "FOR UPDATE SKIP LOCKED LIMIT 1")).first()
            if row is None:
                return
            jid = row[0]
            c.execute(text("UPDATE job SET status='running', claimed=now(), started=now() WHERE id=:i"), {"i": jid})
        jdir = self.docdir / ".dockitchen" / "jobs" / jid
        jdir.mkdir(parents=True, exist_ok=True)
        proc = portable.popen_group([sys.executable, "-c", WORKER, str(self.docdir)], env=os.environ.copy())
        self.procs[jid] = proc
        (jdir / "job.json").write_text(json.dumps({"id": jid, "status": "running", "pid": proc.pid}))
        with self.engine.begin() as c:
            c.execute(text("UPDATE job SET pid=:p WHERE id=:i"), {"p": proc.pid, "i": jid})

    def cancel(self, jid: str, known: set[int] = frozenset()) -> str:
        proc = self.procs[jid]
        with self.engine.begin() as c:     # mark first, as jobs.cancel does, so a settling tick cannot overwrite it
            c.execute(text("UPDATE job SET status='cancelled', finished=now() WHERE id=:i AND status='running'"), {"i": jid})
        how = terminate_group(proc.pid, known=known)
        proc.wait(timeout=5)
        return how

    def status(self, jid: str) -> str:
        with self.engine.begin() as c:
            return c.execute(text("SELECT status FROM job WHERE id=:i"), {"i": jid}).scalar()

    def _loop(self) -> None:
        while not self._stop.wait(0.5):
            self.tick()

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self.thread.is_alive():
            self.thread.join()
        self.engine.dispose()
