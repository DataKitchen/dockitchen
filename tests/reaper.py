"""The test servers' safety net (0.6.2): a test run never leaves a `dockitchen serve` or its embedded Postgres behind.

Every fixture stops what it starts (AppProc.stop, serve_proc.running, the m0/m1 Serve helpers), also when the test
fails or pytest-timeout ends it. This catches the rest, as pytest hooks (conftest.py):

- at the end of a session: every `dockitchen serve` this process started (its descendants), then every Postgres whose
  data folder is under this session's temp folder or under the folder of a server just stopped;
- at the start of a session: a `dockitchen serve` left by an earlier run whose pytest is gone (its parent is pid 1)
  and whose config is in this user's pytest temp folders, with its Postgres. A live run's servers have a live parent
  and are never touched.

SIGTERM first (serve drains and stops its Postgres itself), SIGKILL after a wait; a Postgres gets SIGINT (fast
shutdown), then SIGKILL."""
from __future__ import annotations

import getpass
import os
import signal
import tempfile
import time
from pathlib import Path

import psutil

WAIT_S = 20


def _cmd(p: psutil.Process) -> list[str]:
    try:
        return p.cmdline()
    except (psutil.Error, OSError, SystemError):     # SystemError: psutil on macOS, for a process that is just ending
        return []


def serve_config(cmd: list[str]) -> Path | None:
    """The `--config` of a `dockitchen serve` command line (`dockitchen serve --config F` or `python -m dockitchen
    serve --config F`), else None. `serve admin`, `serve drain` and the like are not servers."""
    if "serve" not in cmd or "--config" not in cmd or not any("dockitchen" in a for a in cmd[:cmd.index("serve")]):
        return None
    i = cmd.index("--config")
    rest = [a for a in cmd[i + 2:] if not a.startswith("-")]
    if i + 1 >= len(cmd) or rest:            # a subcommand after the config (admin, drain, backup): not the server
        return None
    return Path(cmd[i + 1])


def postgres_dir(cmd: list[str]) -> Path | None:
    """The data folder (-D) of a `postgres` server command line, else None."""
    if not cmd or os.path.basename(cmd[0]) != "postgres" or "-D" not in cmd:
        return None
    i = cmd.index("-D")
    return Path(cmd[i + 1]) if i + 1 < len(cmd) else None


def _under(path: Path, roots: list[Path]) -> bool:
    try:
        p = Path(os.path.realpath(path))
    except OSError:
        return False
    return any(p == r or r in p.parents for r in roots)


def _stop(procs: list[psutil.Process], sig: int) -> None:
    for p in procs:
        try:
            p.send_signal(sig)
        except (psutil.Error, OSError):
            pass
    _, alive = psutil.wait_procs(procs, timeout=WAIT_S)
    for p in alive:
        try:
            p.kill()
        except (psutil.Error, OSError):
            pass
    psutil.wait_procs(alive, timeout=5)


def _stop_servers(servers: list[psutil.Process], pg_roots: list[Path]) -> list[str]:
    """Stop `servers`, then every Postgres under `pg_roots` or under a stopped server's config folder: what was
    stopped, as `pid command` lines."""
    roots = [Path(os.path.realpath(r)) for r in pg_roots]
    done = []
    for s in servers:
        cfg = serve_config(_cmd(s))
        if cfg is not None:
            roots.append(Path(os.path.realpath(cfg.parent)))
        done.append(f"{s.pid} {' '.join(_cmd(s))[:200]}")
    if servers:
        _stop(servers, signal.SIGTERM)
    pgs = []
    for p in psutil.process_iter():
        d = postgres_dir(_cmd(p))
        if d is not None and _under(d, roots):
            pgs.append(p)
            done.append(f"{p.pid} {' '.join(_cmd(p))[:200]}")
    if pgs:
        _stop(pgs, signal.SIGINT)
    return done


def reap_session(basetemp: Path | None) -> list[str]:
    """End of a session: this process's servers, and the Postgres servers under `basetemp`."""
    try:
        kids = psutil.Process().children(recursive=True)
    except (psutil.Error, OSError):
        kids = []
    servers = [k for k in kids if serve_config(_cmd(k)) is not None]
    return _stop_servers(servers, [basetemp] if basetemp is not None else [])


def test_temp_roots() -> list[Path]:
    """Where test servers live: this user's pytest temp folders and the browser tests' `dkapp-` folders
    ($DOCKITCHEN_TEST_REAP_ROOTS, os.pathsep-separated, instead: tests of this file)."""
    if os.environ.get("DOCKITCHEN_TEST_REAP_ROOTS"):
        return [Path(p) for p in os.environ["DOCKITCHEN_TEST_REAP_ROOTS"].split(os.pathsep) if p]
    tmp = Path(os.path.realpath(tempfile.gettempdir()))
    try:
        user = getpass.getuser()
    except (KeyError, OSError):
        user = "unknown"
    roots = [tmp / f"pytest-of-{user}"]
    roots += [p for p in tmp.glob("dkapp-*")]
    return roots


def reap_orphans(roots: list[Path] | None = None) -> list[str]:
    """Start of a session: servers an earlier run left behind (their parent is gone), under `roots`."""
    roots = [Path(os.path.realpath(r)) for r in (roots if roots is not None else test_temp_roots())]
    found = []
    for p in psutil.process_iter():
        cfg = serve_config(_cmd(p))
        if cfg is None or not _under(cfg, roots):
            continue
        try:
            if p.ppid() != 1 or p.uids().real != os.getuid():
                continue
        except (psutil.Error, OSError, AttributeError):
            continue
        found.append(p)
    return _stop_servers(found, [])


def wait_gone(pids: list[int], timeout: float = 30) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not any(psutil.pid_exists(p) and psutil.Process(p).status() != psutil.STATUS_ZOMBIE for p in pids):
            return True
        time.sleep(0.1)
    return False
