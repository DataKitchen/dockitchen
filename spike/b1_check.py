"""Check B1: cancel mid-run. Usage: python spike/b1_check.py [handle-term]  (handle-term: worker exits on SIGTERM)"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import pixeltable_pgserver as pgserver

import b_exec
from dockitchen import jobs

GRACE = float(os.environ.get("SPIKE_GRACE", "10"))
ROOT = Path("/tmp/dk-spike-b/b1")


def git(*a):
    return subprocess.run(["git", *a], cwd=ROOT / "doc", check=True, capture_output=True, text=True).stdout


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return not b_exec._zombie(pid)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "handle-term":
        os.environ["SPIKE_HANDLE_TERM"] = "1"
    shutil.rmtree(ROOT, ignore_errors=True)
    doc = ROOT / "doc"
    (doc / "build" / "s1").mkdir(parents=True)
    (doc / "heads.yaml").write_text("main: s1\n")
    (doc / "build" / "s1" / "text.md").write_text("# hello\n")
    (doc / ".gitignore").write_text(".dockitchen/\n")
    git("init", "-q"); git("add", "-A")
    git("-c", "user.name=s", "-c", "user.email=s@x", "commit", "-qm", "init")
    srv = pgserver.get_server(ROOT / "pgdata", postgres_version=16)
    ex = b_exec.Executor(srv.get_uri(), doc)
    try:
        heads0 = (doc / "heads.yaml").read_bytes()
        steps0 = sorted(p.name for p in (doc / "build").iterdir())
        stepbytes0 = (doc / "build" / "s1" / "text.md").read_bytes()
        ex.submit("j1")
        ex.start()
        end = time.monotonic() + 15
        while not (doc / "pids").is_file() and time.monotonic() < end:
            time.sleep(0.1)
        worker, grand = (int(x) for x in (doc / "pids").read_text().split())
        assert ex.status("j1") == "running"
        pgid = os.getpgid(worker)
        tree = set(jobs._tree(pgid))
        print(f"worker={worker} pgid={pgid} grandchild={grand} tree before cancel={sorted(tree)}")
        assert grand in tree and worker in tree
        t0 = time.monotonic()
        how = ex.cancel("j1", known=tree)
        print(f"cancel path={how} after {time.monotonic() - t0:.1f}s")
        time.sleep(0.3)
        try:
            os.killpg(pgid, 0)
            a1 = False
        except ProcessLookupError:
            a1 = True
        a2 = not any(alive(p) for p in tree)
        print("(a) killpg raises ProcessLookupError:", a1, "| no tree pid alive:", a2, [p for p in tree if alive(p)])
        b = ex.status("j1") == "cancelled"
        print("(b) status:", ex.status("j1"))
        shutil.rmtree(doc / ".dockitchen" / "half-run", ignore_errors=True)   # cancel cleanup of the cut-off run
        (doc / "pids").unlink()
        c = git("status", "--porcelain") == ""
        print("(c) git status --porcelain empty:", c)
        d = ((doc / "heads.yaml").read_bytes() == heads0 and sorted(p.name for p in (doc / "build").iterdir()) == steps0
             and (doc / "build" / "s1" / "text.md").read_bytes() == stepbytes0)
        print("(d) heads.yaml and steps identical:", d)
        print("B1", "PASS" if (a1 and a2 and b and c and d) else "FAIL", "via", how)
    finally:
        ex.stop()
        srv.cleanup()


main()
