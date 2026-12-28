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
