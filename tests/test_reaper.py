"""0.6.2: a test run leaves no server behind. After DocKitchen test runs, 17 `dockitchen serve --config
.../pytest-N/...` processes and their Postgres were still running, holding 72 GB of temp folders. An inner pytest run
starts a real server the way a careless fixture would (started, never stopped) and then fails, is ended by
pytest-timeout, or is killed outright; afterwards neither the server nor its Postgres is left (tests/reaper.py)."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import psutil
import pytest

import reaper

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX process groups and signals")

TESTS = Path(__file__).resolve().parent

INNER = textwrap.dedent('''
    import os, subprocess, sys, time
    from pathlib import Path
    import serve_proc

    def _start(tmp_path):
        """A server started and never stopped, as a fixture that fails between its Popen and its cleanup."""
        ws = tmp_path / "ws"
        ws.mkdir()
        subprocess.run(["git", "init", "-q", str(ws)], check=True)
        (tmp_path / "r.json").write_text("[]")
        base = tmp_path / "srv"
        base.mkdir()
        cfg = serve_proc.write_config(base, ws)
        env = serve_proc._env({"WRITER_FAKE_RESPONSES": str(tmp_path / "r.json")}, base)
        cmd = [sys.executable, "-m", "dockitchen", "serve", "--config", str(cfg)]
        subprocess.run([*cmd, "admin", "add", serve_proc.OWNER_EMAIL, "--password-stdin"], check=True,
                       input=serve_proc.OWNER_PASSWORD + "\\n", text=True, env=env, capture_output=True)
        p = subprocess.Popen([*cmd, "--single-user"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True)
        for line in p.stdout:
            if line.startswith("ready "):
                break
        (Path(os.environ["REAPER_OUT"]) / "pid").write_text(str(p.pid))
        return p

    def test_fails_with_a_server_up(tmp_path):
        _start(tmp_path)
        assert False, "a failure with the server still up"

    def test_times_out_with_a_server_up(tmp_path):
        _start(tmp_path)
        time.sleep(600)

    def test_nothing():
        pass
''')


def _inner(tmp_path: Path, name: str, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    tests = tmp_path / "inner"
    tests.mkdir(exist_ok=True)
    (tests / "test_inner.py").write_text(INNER)
    (tests / "conftest.py").write_text((TESTS / "conftest.py").read_text())
    (tmp_path / "out").mkdir(exist_ok=True)
    full = {**os.environ, "REAPER_OUT": str(tmp_path / "out"), **(env or {}),
            "PYTHONPATH": os.pathsep.join([str(TESTS), os.environ.get("PYTHONPATH", "")])}
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           f"--basetemp={tmp_path / ('bt-' + name)}", f"{tests / 'test_inner.py'}::{name}", *args],
                          cwd=tests, env=full, capture_output=True, text=True, timeout=300)


def _left(base: Path) -> list[str]:
    real = os.path.realpath(base)
    return [" ".join(c) for c in (reaper._cmd(p) for p in psutil.process_iter()) if c and real in " ".join(c)]


@pytest.mark.parametrize("name,args", [("test_fails_with_a_server_up", ()),
                                       ("test_times_out_with_a_server_up", ("--timeout=20",))])
def test_a_run_that_fails_or_times_out_leaves_no_server(tmp_path, name, args):
    r = _inner(tmp_path, name, *args)
    pid = int((tmp_path / "out" / "pid").read_text())
    try:
        assert r.returncode == 1, r.stdout + r.stderr
        assert "stopped what the tests left running" in r.stdout, r.stdout + r.stderr      # stderr: a timeout's stacks
        assert reaper.wait_gone([pid]), _left(tmp_path)
        assert not _left(tmp_path), _left(tmp_path)
    finally:
        reaper._stop_servers([psutil.Process(pid)] if psutil.pid_exists(pid) else [], [tmp_path])


def test_a_run_killed_outright_is_cleaned_up_by_the_next_one(tmp_path):
    """pytest-timeout's thread method ends the process with os._exit: no teardown, no session end, the server is
    orphaned. The next run's start stops it (its parent is gone) and its Postgres."""
    r = _inner(tmp_path, "test_times_out_with_a_server_up", "--timeout=20", "--timeout-method=thread")
    pid = int((tmp_path / "out" / "pid").read_text())
    try:
        assert r.returncode != 0, r.stdout + r.stderr
        assert psutil.pid_exists(pid) and psutil.Process(pid).ppid() == 1, (r.stdout, r.stderr)
        r2 = _inner(tmp_path, "test_nothing", env={"DOCKITCHEN_TEST_REAP_ROOTS": str(tmp_path)})
        assert r2.returncode == 0, r2.stdout + r2.stderr
        assert "stopped a server an earlier test run left" in r2.stdout, r2.stdout
        assert reaper.wait_gone([pid]), _left(tmp_path)
        assert not _left(tmp_path), _left(tmp_path)
    finally:
        reaper._stop_servers([psutil.Process(pid)] if psutil.pid_exists(pid) else [], [tmp_path])


def test_a_process_psutil_cannot_read_is_skipped():
    """On macOS psutil can raise SystemError ("returned a result with an exception set") for a process that ends while
    its command line is read. It ended the clean-up, and the servers stayed."""
    class Ending:
        def cmdline(self):
            raise SystemError("<built-in function proc_cmdline> returned a result with an exception set")
    assert reaper._cmd(Ending()) == []


def test_serve_config_reads_only_servers():
    assert reaper.serve_config(["/v/bin/dockitchen", "serve", "--config", "/t/a.yaml"]) == Path("/t/a.yaml")
    assert reaper.serve_config(["python", "-m", "dockitchen", "serve", "--config", "/t/a.yaml"]) == Path("/t/a.yaml")
    assert reaper.serve_config(["python", "-m", "dockitchen", "serve", "--config", "/t/a.yaml", "--single-user"]) \
        == Path("/t/a.yaml")
    assert reaper.serve_config(["dockitchen", "serve", "--config", "/t/a.yaml", "admin", "add", "x"]) is None
    assert reaper.serve_config(["dockitchen", "serve", "--config", "/t/a.yaml", "drain", "--wait", "5"]) is None
    assert reaper.serve_config(["vim", "serve", "--config", "x"]) is None
    assert reaper.postgres_dir(["/x/bin/postgres", "-D", "/t/pgdata", "-k", "/t"]) == Path("/t/pgdata")
    assert reaper.postgres_dir(["/x/bin/psql", "-D", "/t/pgdata"]) is None
