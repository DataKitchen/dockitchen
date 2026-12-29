"""0.6.2: `dockitchen serve` on SIGTERM. The executor stops first, before uvicorn waits for open connections and
before the built-in Postgres stops: on the team server's 0.6.0 restart, systemd's SIGTERM reached Postgres too, and
the executor kept ticking through the 10 s wait for an open live-updates stream, logging about 20 "executor tick
failed" tracebacks (no socket). The whole stop is bounded: a shutdown that hangs is cut off."""
from __future__ import annotations

import http.client
import os
import signal
import subprocess
import time
from pathlib import Path

import psutil
import pytest

import serve_proc
from dockitchen.server import GRACEFUL_SHUTDOWN_S, service
from dockitchen.server.config import ServerConfig

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX signals")


def _workspace(base: Path) -> Path:
    ws = base / "ws"
    ws.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    (base / "responses.json").write_text("[]")
    return ws


def _postgres(base: Path) -> list[psutil.Process]:
    out = []
    for p in psutil.process_iter(["cmdline"]):
        try:
            cmd = p.info["cmdline"] or []
        except (psutil.Error, OSError):
            continue
        if cmd and os.path.basename(cmd[0]) == "postgres" and str(base) in " ".join(cmd):
            out.append(p)
    return out


def _stream(srv) -> http.client.HTTPConnection:
    """An open live-updates stream (/api/events): uvicorn waits up to GRACEFUL_SHUTDOWN_S for it on a stop."""
    c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=60)
    c.request("GET", "/api/events", headers={"Host": f"127.0.0.1:{srv.port}", "Cookie": srv.cookies})
    assert c.getresponse().status == 200
    return c


def test_sigterm_stops_the_executor_before_the_database(tmp_path):
    ws = _workspace(tmp_path)
    with serve_proc.running(tmp_path / "srv", ws, env={"WRITER_FAKE_RESPONSES": str(tmp_path / "responses.json")}) as srv:
        pg = _postgres(tmp_path)
        assert len(pg) == 1, pg
        stream = _stream(srv)
        time.sleep(1)
        srv.proc.send_signal(signal.SIGTERM)
        # as systemd's stop, which signals the whole unit at once: the database goes at once (fast shutdown). Since
        # 0.7.1 the open stream no longer holds serve for GRACEFUL_SHUTDOWN_S, so serve may stop Postgres itself
        # within half a second: signal it now
        os.kill(pg[0].pid, signal.SIGINT)
        t0 = time.monotonic()
        srv.proc.wait(timeout=60)
        took = time.monotonic() - t0
        stream.close()
    out = "".join(srv.output)
    assert srv.proc.returncode == 0, out[-3000:]
    assert "executor tick failed" not in out, out[-3000:]
    assert took < 30, took


def test_a_stop_that_hangs_is_cut_off_and_postgres_goes_with_it(tmp_path):
    """DOCKITCHEN_TEST_HANG_ON_STOP=1 (tests only) makes the app's shutdown hang; DOCKITCHEN_STOP_LIMIT_S bounds the
    stop: serve stops Postgres and exits 1 after it, instead of ignoring SIGTERM."""
    ws = _workspace(tmp_path)
    env = {"WRITER_FAKE_RESPONSES": str(tmp_path / "responses.json"), "DOCKITCHEN_TEST_HANG_ON_STOP": "1",
           "DOCKITCHEN_STOP_LIMIT_S": "5"}
    with serve_proc.running(tmp_path / "srv", ws, env=env) as srv:
        assert len(_postgres(tmp_path)) == 1
        t0 = time.monotonic()
        srv.proc.send_signal(signal.SIGTERM)
        srv.proc.wait(timeout=60)
        took = time.monotonic() - t0
    out = "".join(srv.output)
    assert srv.proc.returncode == 1, out[-3000:]
    assert 4 < took < 30, took
    assert "did not stop within 5 s" in out, out[-3000:]
    end = time.monotonic() + 15
    while _postgres(tmp_path) and time.monotonic() < end:
        time.sleep(0.2)
    assert not _postgres(tmp_path)


def test_the_systemd_unit_sends_sigterm_to_serve_alone(tmp_path):
    """KillMode=mixed: systemd's SIGTERM goes to serve only, which stops the executor and then Postgres itself; what
    is left after it exits gets SIGKILL."""
    cfg = ServerConfig(state_dir=tmp_path / "state", workspace=tmp_path / "ws")
    unit = service.render_systemd(cfg, tmp_path / "venv", tmp_path / "c.yaml")
    assert "KillMode=mixed" in unit.splitlines()


def test_the_systemd_unit_gives_the_stop_time_to_wait_for_jobs(tmp_path):
    """0.7.1: systemd's SIGKILL (TimeoutStopSec) never comes before serve's own bound, which covers the wait for
    running jobs."""
    from dockitchen import server
    cfg = ServerConfig(state_dir=tmp_path / "state", workspace=tmp_path / "ws")
    unit = service.render_systemd(cfg, tmp_path / "venv", tmp_path / "c.yaml").splitlines()
    assert f"TimeoutStopSec={service.TIMEOUT_STOP_S}" in unit
    assert service.TIMEOUT_STOP_S > server.STOP_LIMIT_S > server.STOP_JOBS_S + server.GRACEFUL_SHUTDOWN_S + 20


def test_only_a_server_systemd_runs_stops_its_jobs():
    """Under systemd ($INVOCATION_ID, and systemd itself as serve's parent) a stop waits for the jobs, then stops
    them; in a terminal, under launchd or `dockitchen start` the workers outlive serve and the next start adopts them,
    as before. DOCKITCHEN_STOP_JOBS says it outright."""
    from dockitchen import server
    assert server.stops_jobs({}) is False
    assert server.stops_jobs({"INVOCATION_ID": "0f1e2d"}) is False        # pytest is not systemd
    assert server.stops_jobs({"DOCKITCHEN_STOP_JOBS": "1"}) is True
    assert server.stops_jobs({"DOCKITCHEN_STOP_JOBS": "0", "INVOCATION_ID": "0f1e2d"}) is False


# In serve (and so in its workers and their calls, which get PYTHONPATH from it): the workers' allowlisted environment
# keeps PYTHONPATH and the JOB_TEST_ variables, and a model call blocks until JOB_TEST_RELEASE exists (forever without
# it), noting its pid in JOB_TEST_BLOCK_DIR.
SERVE_HOOK = """import os, sys
if os.environ.get("JOB_TEST_BLOCK_DIR"):
    from dockitchen.backends import env as _env
    _real = _env.tuning
    def tuning(environ=None):
        out = _real(*([environ] if environ is not None else []))
        out.update({k: v for k, v in os.environ.items() if k == "PYTHONPATH" or k.startswith("JOB_TEST_")})
        return out
    _env.tuning = tuning
    from dockitchen.backends import fake
    def complete(self, *a, **k):
        import time
        open(os.path.join(os.environ["JOB_TEST_BLOCK_DIR"], str(os.getpid())), "w").close()
        release = os.environ.get("JOB_TEST_RELEASE")
        while not (release and os.path.exists(release)):
            time.sleep(0.05)
        raise RuntimeError("released")
    fake.FakeBackend.complete = complete
"""


def _served_job(tmp_path: Path, extra: dict):
    import json_cases
    f = json_cases.build(tmp_path / "w")
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(SERVE_HOOK)
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    env = {**f.env, "PYTHONPATH": os.pathsep.join(filter(None, [str(hook), os.environ.get("PYTHONPATH")])),
           "JOB_TEST_BLOCK_DIR": str(blocked), **extra}
    return f, env, blocked


def _start_draft(srv, doc: str) -> str:
    import json
    c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=30)
    c.request("POST", f"/api/docs/{doc}/draft", body="{}",
              headers={"Host": f"127.0.0.1:{srv.port}", "Cookie": srv.cookies, "Origin": srv.url,
                       "Content-Type": "application/json", serve_proc.CSRF: srv.csrf})
    r = c.getresponse()
    body = r.read().decode()
    assert r.status == 200, body
    return json.loads(body)["job"]


def _wait_for(path: Path, timeout: float = 90) -> None:
    end = time.monotonic() + timeout
    while not any(path.iterdir()) and time.monotonic() < end:
        time.sleep(0.1)
    assert any(path.iterdir()), "the job's model call never started"


def _job_procs(job: str) -> list[psutil.Process]:
    out = []
    for p in psutil.process_iter(["cmdline"]):
        try:
            if job in " ".join(p.info["cmdline"] or []):
                out.append(p)
        except (psutil.Error, OSError):
            continue
    return out


def test_sigterm_stops_a_running_job_cleanly_before_serve_exits(tmp_path):
    """0.7.1: with KillMode=mixed, whatever is left when serve exits gets systemd's SIGKILL, mid-write. Serve under
    systemd (DOCKITCHEN_STOP_JOBS=1 stands for it here) now waits for its running jobs (DOCKITCHEN_STOP_JOBS_S here,
    60 s in production), then stops each with its calls and settles it while its database is up: one that made no
    commit is queued again, so it runs on the next start."""
    f, env, blocked = _served_job(tmp_path, {"DOCKITCHEN_STOP_JOBS": "1", "DOCKITCHEN_STOP_JOBS_S": "2"})
    with serve_proc.running(tmp_path / "srv", f.root, env=env) as srv:
        job = _start_draft(srv, "alpha")
        _wait_for(blocked)
        call = int(next(blocked.iterdir()).name)
        assert _job_procs(job)
        t0 = time.monotonic()
        srv.proc.send_signal(signal.SIGTERM)
        srv.proc.wait(timeout=90)
        took = time.monotonic() - t0
    out = "".join(srv.output)
    assert srv.proc.returncode == 0, out[-3000:]
    assert 2 <= took < 40, took
    assert "waiting up to 2 s for 1 running job(s)" in out, out[-3000:]
    assert "still running; stopping them" in out, out[-3000:]
    assert not _job_procs(job) and not psutil.pid_exists(call)      # nothing of the job is left for a SIGKILL
    from dockitchen import jobs as jobs_mod
    assert jobs_mod.status(job, f.root)["status"] == "queued"      # it runs again on the next start


def test_sigterm_waits_for_a_job_that_ends_in_time(tmp_path):
    import threading
    release = tmp_path / "release"
    f, env, blocked = _served_job(tmp_path, {"DOCKITCHEN_STOP_JOBS": "1", "DOCKITCHEN_STOP_JOBS_S": "60",
                                             "JOB_TEST_RELEASE": str(release)})
    with serve_proc.running(tmp_path / "srv", f.root, env=env) as srv:
        job = _start_draft(srv, "alpha")
        _wait_for(blocked)
        srv.proc.send_signal(signal.SIGTERM)
        threading.Timer(3, release.touch).start()
        t0 = time.monotonic()
        srv.proc.wait(timeout=90)
        took = time.monotonic() - t0
    out = "".join(srv.output)
    assert srv.proc.returncode == 0, out[-3000:]
    assert 2.5 < took < 40, took
    assert "waiting up to 60 s for 1 running job(s)" in out, out[-3000:]
    assert "still running; stopping them" not in out, out[-3000:]
    assert not _job_procs(job)
    from dockitchen import jobs as jobs_mod
    assert jobs_mod.status(job, f.root)["status"] in ("done", "failed")      # it ended on its own


def test_sigterm_ends_open_live_update_streams_without_the_graceful_wait(tmp_path):
    """0.7.1: the live-updates stream ends on the signal itself. Before, it ended only when the lifespan stopped,
    which uvicorn runs after waiting for open connections: every restart with the web app open waited the whole
    GRACEFUL_SHUTDOWN_S, then cancelled the stream mid-chunk ("Cancel 1 running task(s)", and two tracebacks of
    "ValueError: generator already executing" in serve.log)."""
    ws = _workspace(tmp_path)
    with serve_proc.running(tmp_path / "srv", ws, env={"WRITER_FAKE_RESPONSES": str(tmp_path / "responses.json")}) as srv:
        stream = _stream(srv)
        time.sleep(1)
        t0 = time.monotonic()
        srv.proc.send_signal(signal.SIGTERM)
        srv.proc.wait(timeout=60)
        took = time.monotonic() - t0
        stream.close()
    out = "".join(srv.output)
    assert srv.proc.returncode == 0, out[-3000:]
    assert "generator already executing" not in out, out[-3000:]
    assert "timeout graceful shutdown exceeded" not in out, out[-3000:]
    assert took < GRACEFUL_SHUTDOWN_S - 2, took


# --- 0.7.1 server review: the stop fits inside the unit's real stop timeout (S2) and the signal's deadline (S1) ---

@pytest.mark.parametrize("text, seconds", [
    ("TimeoutStopUSec=2min 30s", 150.0), ("1min 30s", 90.0), ("90s", 90.0), ("500ms", 0.5), ("1h", 3600.0),
    ("TimeoutStopUSec=infinity", float("inf")), ("2min 30.5s", 150.5), ("", None), ("soon", None),
])
def test_systemd_timespans_are_read(text, seconds):
    assert service.parse_timespan(text) == seconds


def test_the_unit_is_read_from_the_cgroup():
    assert service.unit_of_cgroup("0::/system.slice/dockitchen-team.service\n") == ("dockitchen-team.service", False)
    assert service.unit_of_cgroup(
        "0::/user.slice/user-1000.slice/user@1000.service/app.slice/dockitchen-me.service\n") == (
        "dockitchen-me.service", True)
    assert service.unit_of_cgroup("0::/user.slice/user-501.slice/session-3.scope\n") is None
    assert service.unit_of_cgroup("") is None


def test_the_stop_fits_the_units_timeout():
    """A 0.7.0 unit (systemd's default 90 s) must not SIGKILL Postgres mid-settle: the stop's own bound comes down to
    leave the watchdog's Postgres stop room inside the unit's timeout."""
    from dockitchen import server
    assert server.stop_budget(120, None) == 120
    assert server.stop_budget(120, float("inf")) == 120
    assert server.stop_budget(120, service.TIMEOUT_STOP_S) == 120
    assert server.stop_budget(120, 90) + server.PG_STOP_S < 90
    assert server.stop_budget(120, 10) == 0


def test_the_jobs_wait_leaves_time_to_stop_and_settle():
    from dockitchen import server
    from dockitchen.jobs import CANCEL_GRACE_S
    # the 0.7.1 unit, signal 10 s ago (the connections' wait): the full 60 s
    assert server.jobs_wait(60, elapsed=10, budget=120, grace=CANCEL_GRACE_S, unit_known=True) == 60
    # a 0.7.0 unit: what is left after the kill and the settle reserve, all inside the unit's 90 s
    budget = server.stop_budget(120, 90)
    w = server.jobs_wait(60, elapsed=10, budget=budget, grace=CANCEL_GRACE_S, unit_known=True)
    assert 0 <= w < 60
    assert 10 + w + CANCEL_GRACE_S + server.KILL_SLACK_S + server.SETTLE_RESERVE_S <= budget
    # late already: no wait at all, never negative
    assert server.jobs_wait(60, elapsed=110, budget=120, grace=CANCEL_GRACE_S, unit_known=True) == 0
    # under systemd with a timeout that cannot be read: a short wait
    assert server.jobs_wait(60, elapsed=0, budget=120, grace=CANCEL_GRACE_S, unit_known=False) == \
        server.FALLBACK_JOBS_WAIT_S


def test_a_unit_whose_stop_timeout_is_too_short_is_warned_about_at_start(caplog):
    from dockitchen import server
    with caplog.at_level("WARNING"):
        server.warn_short_unit_timeout(90)
    assert "reinstall the unit" in caplog.text and "upgrade.md" in caplog.text
    caplog.clear()
    with caplog.at_level("WARNING"):
        server.warn_short_unit_timeout(service.TIMEOUT_STOP_S)
        server.warn_short_unit_timeout(None)
    assert caplog.text == ""


def test_prepared_close_stops_the_jobs_before_postgres(tmp_path, monkeypatch):
    """F4: a second SIGINT (uvicorn's force_exit) skips the lifespan's shutdown: run()'s finally still stops the jobs,
    after the executor thread and before the engine and Postgres go."""
    from unittest import mock

    from dockitchen import server
    monkeypatch.setenv("DOCKITCHEN_STOP_JOBS", "1")
    order = mock.Mock()
    order.executor.stop_jobs.return_value = []
    p = server.Prepared(open(tmp_path / "l", "wb"), open(tmp_path / "p", "wb"), None, order.engine, order.executor)
    p.close()
    names = [c[0] for c in order.mock_calls]
    assert names.index("executor.stop") < names.index("executor.stop_jobs") < names.index("engine.dispose")
    monkeypatch.setenv("DOCKITCHEN_STOP_JOBS", "0")
    order.reset_mock()
    p.close()
    assert "executor.stop_jobs" not in [c[0] for c in order.mock_calls]


def test_an_inherited_invocation_id_is_not_a_unit(monkeypatch):
    """A serve that only inherited $INVOCATION_ID (started by hand in a shell of some unit, or on a CI runner that is a
    unit) does not read that unit's stop timeout: its parent is not systemd, so the configured wait stands."""
    from dockitchen import server
    from dockitchen.server import service
    monkeypatch.setenv("INVOCATION_ID", "0f1e2d")
    monkeypatch.setattr(service, "unit_stop_timeout", lambda: 90.0)    # the runner's unit: must not be asked
    assert server.in_unit() is False                                     # pytest's parent is not systemd
    assert server._unit_timeout() is None

    class Ex:
        signalled = None
    monkeypatch.setenv("DOCKITCHEN_STOP_JOBS_S", "60")
    wait, _ = server._stop_plan(Ex())
    assert wait == 60


def test_sigterm_ends_open_mcp_streams_without_the_graceful_wait(tmp_path):
    """0.7.2: an MCP client's open GET stream (the server-to-client SSE channel of a streamable-HTTP session) ends at
    the start of a stop too, like the live-updates stream: before, every stop with an MCP client connected waited the
    whole GRACEFUL_SHUTDOWN_S for it."""
    from .mcp_helpers import Raw
    ws = _workspace(tmp_path)
    with serve_proc.running(tmp_path / "srv", ws, env={"WRITER_FAKE_RESPONSES": str(tmp_path / "responses.json")}) as srv:
        raw = Raw(srv.url, srv.pat())
        raw.initialize()
        c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=60)
        c.request("GET", "/mcp", headers={"Host": f"127.0.0.1:{srv.port}", **raw.headers(Accept="text/event-stream")})
        r = c.getresponse()
        assert r.status == 200 and r.getheader("content-type", "").startswith("text/event-stream")
        time.sleep(1)
        t0 = time.monotonic()
        srv.proc.send_signal(signal.SIGTERM)
        srv.proc.wait(timeout=60)
        took = time.monotonic() - t0
        c.close()
    out = "".join(srv.output)
    assert srv.proc.returncode == 0, out[-3000:]
    assert "timeout graceful shutdown exceeded" not in out, out[-3000:]
    assert took < GRACEFUL_SHUTDOWN_S - 2, took


def test_the_stop_signal_ends_both_kinds_of_stream():
    """serve's signal handler (end_streams) sets the live-updates stopping event and the MCP's."""
    import threading
    from types import SimpleNamespace
    from dockitchen import server
    web, mcp = threading.Event(), threading.Event()
    server.end_streams(SimpleNamespace(state=SimpleNamespace(web=SimpleNamespace(stopping=web), mcp_stopping=mcp)))
    assert web.is_set() and mcp.is_set()
    server.end_streams(SimpleNamespace())       # an app without either: nothing to do
