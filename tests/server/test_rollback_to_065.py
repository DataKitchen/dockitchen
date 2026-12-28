"""docs/server/upgrade.md, "Roll back": "Rolling back from 0.7.0 to 0.6.x works the same way: 0.7.0's upgrade 0013 only
adds a column, which 0.6.x does not read" (skip the restore). Checked here for real (0.7.1): a database 0.7 made, with
every upgrade (0013's account.slack_id too) and a Slack ID set, is run by dockitchen 0.6.5 from PyPI in a virtualenv of
its own: its schema check, `serve admin add` (an account row without slack_id), and a whole `serve` start, sign-in and
stop. Then 0.7 runs on it again.

Skipped unless DOCKITCHEN_E2E_OLD_RELEASE=1 (it needs uv and the network to install the old release):

    DOCKITCHEN_E2E_OLD_RELEASE=1 uv run pytest -m old_release tests/server/test_rollback_to_065.py
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import yaml
from sqlalchemy import create_engine, text

import serve_proc
from dockitchen.server import dbupgrade

OLD = "0.6.5"

pytestmark = [
    pytest.mark.old_release,
    pytest.mark.skipif(os.environ.get("DOCKITCHEN_E2E_OLD_RELEASE") != "1",
                       reason="installs dockitchen 0.6.5 from PyPI: set DOCKITCHEN_E2E_OLD_RELEASE=1"),
    pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX server"),
]


def _old_venv(base: Path) -> Path:
    venv = base / "venv-065"
    subprocess.run(["uv", "venv", "-q", "--python", sys.executable, str(venv)], check=True, timeout=300)
    py = venv / "bin" / "python"
    subprocess.run(["uv", "pip", "install", "-q", "--python", str(py), f"dockitchen=={OLD}"], check=True, timeout=600)
    return venv


def _config(base: Path, uri: str) -> Path:
    ws = base / "ws"
    ws.mkdir()
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    cfg = base / "rollback.yaml"
    cfg.write_text(yaml.safe_dump({"instance": "rollback", "workspace": str(ws), "state_dir": str(base / "state"),
                                   "port": serve_proc.free_port(), "database_url": uri, "single_user": True,
                                   "models": {"backend": "fake"}, "welcome": False}))
    return cfg


def _env(base: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("DOCKITCHEN_SERVER", "PYTHONPATH", "VIRTUAL_ENV")}
    return {**env, "DOCKITCHEN_PORTS_DIR": str(base / "ports"), "WRITER_FAKE_RESPONSES": str(base / "r.json")}


def _admin_add(cmd: list[str], cfg: Path, email: str, name: str, env: dict) -> None:
    made = subprocess.run([*cmd, "serve", "--config", str(cfg), "admin", "add", email, "--name", name,
                           "--password-stdin"], input=serve_proc.OWNER_PASSWORD + "\n", capture_output=True, text=True,
                          env=env, timeout=120)
    assert made.returncode == 0, made.stdout + made.stderr


def _serve_once(cmd: list[str], cfg: Path, env: dict) -> dict:
    """Start `serve`, read /api/version, sign the owner in, stop it with SIGTERM: what it answered, and its log."""
    port = yaml.safe_load(cfg.read_text())["port"]
    p = subprocess.Popen([*cmd, "serve", "--config", str(cfg), "--single-user"], env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines: list[str] = []
    ready = threading.Event()

    def read():
        for line in p.stdout:
            lines.append(line)
            if line.startswith("ready rollback "):
                ready.set()
    t = threading.Thread(target=read, daemon=True)
    t.start()
    try:
        assert ready.wait(120) and p.poll() is None, "serve never got ready:\n" + "".join(lines)
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        c.request("GET", "/api/version", headers={"Host": f"127.0.0.1:{port}"})
        version = json.loads(c.getresponse().read())
        serve_proc._sign_in(port)            # the owner 0.7 made signs in
    finally:
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=90)
        t.join(10)
    return {"version": version, "code": p.returncode, "log": "".join(lines)}


def test_065_runs_on_a_database_07_made(pg, tmp_path):
    base = tmp_path
    eng = create_engine(pg)
    assert dbupgrade.upgrade(eng) == 13                         # 0.7: every upgrade, 0013 (account.slack_id) last
    cfg = _config(base, pg)
    env = _env(base)
    new = [sys.executable, "-m", "dockitchen"]
    _admin_add(new, cfg, serve_proc.OWNER_EMAIL, "Owner", env)
    with eng.begin() as c:
        c.execute(text("UPDATE account SET slack_id = 'U012AB3CD'"))

    venv = _old_venv(base)
    old = [str(venv / "bin" / "dockitchen")]
    got = subprocess.run([*old, "--version"], capture_output=True, text=True, env=env, timeout=60)
    assert OLD in got.stdout + got.stderr, got.stdout + got.stderr
    upgrade = subprocess.run([str(venv / "bin" / "python"), "-c",
                              "import sys; from sqlalchemy import create_engine; from dockitchen.server import dbupgrade;"
                              "print(dbupgrade.upgrade(create_engine(sys.argv[1])))", pg],
                             capture_output=True, text=True, env=env, timeout=120)
    assert upgrade.returncode == 0 and upgrade.stdout.split()[-1] == "13", upgrade.stdout + upgrade.stderr
    _admin_add(old, cfg, "second@example.com", "Second", env)    # 0.6.5 writes an account row, no slack_id
    ran = _serve_once(old, cfg, env)
    assert ran["version"]["version"] == OLD, ran
    assert ran["code"] == 0, ran["log"][-3000:]
    assert "Traceback" not in ran["log"], ran["log"][-3000:]

    assert dbupgrade.upgrade(eng) == 13                          # and forward again: 0.7 runs on it as it is
    with eng.connect() as c:
        rows = dict(c.execute(text("SELECT email, slack_id FROM account")).all())
    assert rows == {serve_proc.OWNER_EMAIL: "U012AB3CD", "second@example.com": None}
    ran = _serve_once(new, cfg, env)
    assert ran["code"] == 0 and ran["version"]["version"] != OLD, ran["log"][-3000:]
    eng.dispose()
