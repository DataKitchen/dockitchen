"""Step 2.6 M0, Task 12: a minimal `dockitchen serve` and the M0 Done-when (locks, databases, ports, workspaces,
executors). Every test drives a real `serve` subprocess."""
from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import yaml
from sqlalchemy import create_engine, text

from dockitchen import mcp_tools, portable
from dockitchen.server import config as server_config
from dockitchen.server import pg as pgmod

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX signals")

EXAMPLE_SITE = Path(os.environ.get("DOCKITCHEN_EXAMPLE_SITE") or Path(__file__).resolve().parents[3] / "example-site")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def workspace(path: Path) -> Path:
    if not EXAMPLE_SITE.is_dir():
        pytest.skip("no example site: set DOCKITCHEN_EXAMPLE_SITE")
    shutil.copytree(EXAMPLE_SITE, path, ignore=shutil.ignore_patterns(".git"))
    return path


def write_config(base: Path, instance: str, port: int) -> Path:
    ws = workspace(base / f"ws-{instance}")
    f = base / f"{instance}.yaml"
    f.write_text(yaml.safe_dump({"instance": instance, "port": port, "single_user": True,
                                 "state_dir": str(base / f"state-{instance}"), "workspace": str(ws)}))
    return f


class Serve:
    """A `dockitchen serve` subprocess; `ready` is set when it printed its ready line."""

    def __init__(self, cfg_file: Path, env: dict, check_only: bool = False):
        e = {**os.environ, **env}
        if check_only:
            e["DOCKITCHEN_SERVE_CHECK_ONLY"] = "1"
        self.proc = subprocess.Popen([sys.executable, "-m", "dockitchen", "serve", "--config", str(cfg_file)],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=e)
        self.lines: list[str] = []
        self.ready = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            self.lines.append(line.strip())
            if line.startswith("ready "):
                self.ready.set()

    def wait_ready(self, timeout: float = 90) -> str:
        if not self.ready.wait(timeout):
            self.stop()
            raise AssertionError(f"serve never printed ready; stderr: {self.proc.stderr.read()}")
        return next(l for l in self.lines if l.startswith("ready "))

    def stop(self) -> int:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
        try:
            return self.proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return self.proc.wait()


@pytest.fixture
def env(tmp_path):
    ports = tmp_path / "ports"
    return {"DOCKITCHEN_PORTS_DIR": str(ports), "DOCKITCHEN_HOME": str(tmp_path / "home")}


def test_second_serve_same_state_dir_refused(tmp_path, env):
    f = write_config(tmp_path, "solo", free_port())
    first = Serve(f, env)
    try:
        assert first.wait_ready().split()[1] == "solo"
        second = subprocess.run([sys.executable, "-m", "dockitchen", "serve", "--config", str(f)],
                                capture_output=True, text=True, timeout=60,
                                env={**os.environ, **env, "DOCKITCHEN_SERVE_CHECK_ONLY": "1"})
        assert second.returncode == 2
        assert "solo" in second.stderr
    finally:
        assert first.stop() == 0


def test_check_only_returns_0_after_claiming_the_port(tmp_path, env):
    f = write_config(tmp_path, "chk", free_port())
    r = subprocess.run([sys.executable, "-m", "dockitchen", "serve", "--config", str(f)], capture_output=True,
                       text=True, timeout=60, env={**os.environ, **env, "DOCKITCHEN_SERVE_CHECK_ONLY": "1"})
    assert r.returncode == 0, r.stderr
    assert not (tmp_path / "state-chk" / "pgdata").exists()


def test_two_instances_isolated_m0(tmp_path, env):
    fa, fb = write_config(tmp_path, "a", free_port()), write_config(tmp_path, "b", free_port())
    ca = server_config.load(type("A", (), {"config": str(fa)})())
    cb = server_config.load(type("A", (), {"config": str(fb)})())
    a, b = Serve(fa, env), Serve(fb, env)
    uris: list[str] = []
    try:
        assert a.wait_ready().split()[1:] == ["a", str(ca.port)]
        assert b.wait_ready().split()[1:] == ["b", str(cb.port)]
        da, db = ca.state_dir / "pgdata", cb.state_dir / "pgdata"
        assert da.is_dir() and db.is_dir() and da != db
        ua, ub = pgmod.start(da), pgmod.start(db)
        uris += [ua, ub]
        assert ua != ub
        ea, eb = create_engine(ua), create_engine(ub)
        with ea.begin() as c:
            c.execute(text("INSERT INTO job (id, tool, status) VALUES ('only-in-a', 'draft', 'queued')"))
        with ea.connect() as c:
            assert c.execute(text("SELECT count(*) FROM job WHERE id = 'only-in-a'")).scalar() == 1
        with eb.connect() as c:
            assert c.execute(text("SELECT count(*) FROM job WHERE id = 'only-in-a'")).scalar() == 0
        ea.dispose()
        eb.dispose()
        shutil.copytree(ca.workspace / "templates" / "answer-page", ca.workspace / "templates" / "only-in-w1")
        names = lambda cfg: {t["name"] for t in mcp_tools.call("list_templates", {}, root=cfg.workspace)
                             ["structuredContent"]["result"]}
        assert "only-in-w1" in names(ca)
        assert "only-in-w1" not in names(cb)
    finally:
        assert a.stop() == 0 and b.stop() == 0
        pgmod.stop()
