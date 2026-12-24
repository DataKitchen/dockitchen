import contextlib
import json
import os
import signal
import subprocess
import sys
import time

import psutil
import pytest
from sqlalchemy import create_engine, text

from dockitchen.server import pg

CHILD = """
import os, sys, time
from pathlib import Path
from dockitchen.server import pg
print(os.getpid(), pg.start(Path(sys.argv[1])), flush=True)
time.sleep(600)
"""


def _query(uri, sql):
    eng = create_engine(uri)
    try:
        with eng.begin() as conn:
            res = conn.execute(text(sql))
            return res.scalar() if res.returns_rows else None
    finally:
        eng.dispose()


def _postmaster_pid(data_dir):
    return int((data_dir / "postmaster.pid").read_text().splitlines()[0])


def _kill_postmaster(data_dir):
    try:
        os.kill(_postmaster_pid(data_dir), getattr(signal, "SIGKILL", signal.SIGTERM))   # Windows: TerminateProcess
    except (OSError, ValueError):
        pass


def test_start_twice_reuses_postmaster(tmp_path):
    d = tmp_path / "pgdata"
    try:
        uri1 = pg.start(d)
        pid1 = _postmaster_pid(d)
        uri2 = pg.start(d)
        assert uri1 == uri2
        assert _postmaster_pid(d) == pid1
        assert _query(uri1, "select 1") == 1
    finally:
        pg.stop(d)
        _kill_postmaster(d)


def test_killed_serve_postmaster_reused(tmp_path):
    d = tmp_path / "pgdata"
    child = subprocess.Popen([sys.executable, "-c", CHILD, str(d)], stdout=subprocess.PIPE, text=True)
    try:
        # The pid the child itself sees: on Windows a venv's python.exe is a launcher that runs the interpreter as
        # its own child, so child.pid is not the process that holds the handle.
        pid, uri = child.stdout.readline().split()
        pid = int(pid)
        assert uri
        _query(uri, "create table keep (x int)")
        _query(uri, "insert into keep values (42)")
        postmaster = _postmaster_pid(d)
        child.kill()
        child.wait()
        if pid != child.pid:        # the launcher's interpreter, if it outlived the launcher
            with contextlib.suppress(psutil.NoSuchProcess):
                inner = psutil.Process(pid)
                inner.kill()
                inner.wait(15)
        assert pid in json.loads((d / ".handle_pids.json").read_text())
        assert psutil.pid_exists(postmaster)
        initdb_marker = (d / "PG_VERSION").stat().st_mtime_ns
        uri2 = pg.start(d)
        assert _postmaster_pid(d) == postmaster
        assert (d / "PG_VERSION").stat().st_mtime_ns == initdb_marker
        assert _query(uri2, "select x from keep") == 42
        assert pid not in json.loads((d / ".handle_pids.json").read_text())
        pg.stop(d)
        # the dead pid was pruned, so ours was the last handle and the postmaster stopped
        end = time.monotonic() + 15
        while psutil.pid_exists(postmaster) and time.monotonic() < end:
            time.sleep(0.2)
        assert not psutil.pid_exists(postmaster)
    finally:
        if child.poll() is None:
            child.kill()
        pg.stop(d)
        _kill_postmaster(d)


def test_long_state_dir_socket_path(tmp_path):
    d = tmp_path
    while len(str(d / "pgdata")) < 115:
        d = d / ("s" * 20)
    d = d / "pgdata"
    try:
        uri = pg.start(d)
        assert _query(uri, "select 1") == 1
    finally:
        pg.stop(d)
        _kill_postmaster(d)


def test_two_data_dirs_at_once(tmp_path):
    a, b = tmp_path / "one" / "pgdata", tmp_path / "two" / "pgdata"
    try:
        ua, ub = pg.start(a), pg.start(b)
        assert ua != ub
        _query(ua, "create table t (x int)")
        with pytest.raises(Exception, match="does not exist"):
            _query(ub, "select x from t")
        pg.stop(a)
        assert _query(ub, "select 1") == 1
    finally:
        pg.stop(a)
        pg.stop(b)
        _kill_postmaster(a)
        _kill_postmaster(b)


def test_start_retries_a_failed_process_scan(monkeypatch):
    """psutil can raise SystemError on macOS when a process exits during pgserver's scan; start tries again."""
    from pathlib import Path
    from types import SimpleNamespace

    calls = []

    def get_server(data_dir, postgres_version):
        calls.append(data_dir)
        if len(calls) < pg.START_TRIES:
            raise SystemError("<built-in function proc_cmdline> returned a result with an exception set")
        return "server"

    fake = SimpleNamespace(get_server=get_server)
    assert pg._get_server(fake, Path("/x"), 16) == "server"
    assert len(calls) == pg.START_TRIES

    calls.clear()
    fake.get_server = lambda data_dir, postgres_version: (calls.append(1), (_ for _ in ()).throw(SystemError("again")))
    with pytest.raises(SystemError):
        pg._get_server(fake, Path("/x"), 16)
    assert len(calls) == pg.START_TRIES


def test_a_retry_never_gets_the_half_made_handle_back():
    """The failed attempt's handle stays in PostgresServer._instances (start() registers it before the scan); the retry
    must start a new one, not return that handle with no postmaster info (seen on macOS CI)."""
    from pathlib import Path
    from types import SimpleNamespace

    data_dir = Path("/x/pgdata")
    instances: dict = {}

    def get_server(d, postgres_version):
        if d in instances:
            return instances[d]
        instances[d] = "half-made"
        if len(calls) == 0:
            calls.append(1)
            raise SystemError("proc_cmdline returned a result with an exception set")
        instances[d] = "server"
        return "server"

    calls: list = []
    fake = SimpleNamespace(get_server=get_server, PostgresServer=SimpleNamespace(_instances=instances))
    assert pg._get_server(fake, data_dir, 16) == "server"
