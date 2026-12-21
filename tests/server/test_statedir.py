import base64
import json
import os
import stat
import subprocess
import sys

import pytest

from dockitchen.server import statedir


def test_second_acquire_refused(tmp_path):
    fh = statedir.acquire(tmp_path)
    try:
        code = (
            "import sys\nfrom pathlib import Path\nfrom dockitchen.server import statedir\n"
            "try:\n    statedir.acquire(Path(sys.argv[1]))\nexcept statedir.AlreadyRunning:\n    sys.exit(7)\n"
        )
        r = subprocess.run([sys.executable, "-c", code, str(tmp_path)])
        assert r.returncode == 7
    finally:
        fh.close()


def test_keys_written_0600_and_stable(tmp_path):
    k = statedir.ensure_keys(tmp_path, environ={})
    assert len(k.token) == 32 and len(k.session) == 32 and k.token != k.session
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert len(files) == 2
    assert os.name == "nt" or all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in files)   # no 0600 on Windows
    assert statedir.ensure_keys(tmp_path, environ={}) == k


def _b64(n):
    return base64.urlsafe_b64encode(bytes(range(n))).decode()


def test_env_overrides_keys(tmp_path):
    env = {"DOCKITCHEN_SERVER_TOKEN_KEY": _b64(40), "DOCKITCHEN_SERVER_SESSION_KEY": _b64(32)}
    k = statedir.ensure_keys(tmp_path, environ=env)
    assert k.token == bytes(range(40)) and k.session == bytes(range(32))


def test_short_env_key_refused(tmp_path):
    with pytest.raises(ValueError):
        statedir.ensure_keys(tmp_path, environ={"DOCKITCHEN_SERVER_TOKEN_KEY": _b64(16)})
    with pytest.raises(ValueError):
        statedir.ensure_keys(tmp_path, environ={"DOCKITCHEN_SERVER_SESSION_KEY": "not base64 !!"})


def test_port_held_names_instance(tmp_path):
    reg = tmp_path / "reg"
    reg.mkdir()
    fh = statedir.claim_port("team", 8766, tmp_path / "a", registry=reg)
    try:
        with pytest.raises(statedir.PortTaken) as e:
            statedir.claim_port("other", 8766, tmp_path / "b", registry=reg)
        assert e.value.instance == "team"
    finally:
        fh.close()


def test_two_instances_distinct_locks_and_keys(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    fa, fb = statedir.acquire(a), statedir.acquire(b)
    try:
        assert statedir.ensure_keys(a, environ={}) != statedir.ensure_keys(b, environ={})
    finally:
        fa.close()
        fb.close()


def test_ports_dir_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))        # Path.home() on Windows
    reg = tmp_path / "ports"
    env = {"DOCKITCHEN_PORTS_DIR": str(reg)}
    assert statedir.ports_dir(env) == reg
    fh = statedir.claim_port("team", 8767, tmp_path / "s", registry=statedir.ports_dir(env))
    fh.close()
    assert (reg / "8767.lock").is_file()
    assert json.loads((reg / "8767.lock").read_text())["instance"] == "team"
    assert not (home / ".dockitchen").exists()
    assert statedir.ports_dir({}) == home / ".dockitchen" / "ports"


def test_held_lock_error_names_instance_and_pid(tmp_path):
    fh = statedir.acquire(tmp_path, instance="team")
    try:
        with pytest.raises(statedir.AlreadyRunning) as e:
            statedir.acquire(tmp_path, instance="team")
        msg = str(e.value)
        assert "'team'" in msg and f"pid {os.getpid()}" in msg and "serve.lock" in msg
    finally:
        fh.close()


def test_existing_key_file_tightened_and_bad_length_refused(tmp_path):
    k = statedir.ensure_keys(tmp_path, environ={})
    f = next(p for p in tmp_path.rglob("*.key") if p.read_bytes() == k.token)
    f.chmod(0o644)
    assert statedir.ensure_keys(tmp_path, environ={}) == k
    assert os.name == "nt" or stat.S_IMODE(f.stat().st_mode) == 0o600      # no 0600 on Windows
    f.write_bytes(b"short")
    with pytest.raises(ValueError, match=f.name):
        statedir.ensure_keys(tmp_path, environ={})
    assert f.read_bytes() == b"short"


def test_env_key_rejects_non_urlsafe_characters(tmp_path):
    std = base64.b64encode(b"\xfb\xff" * 20).decode()  # contains + and /
    assert "+" in std or "/" in std
    with pytest.raises(ValueError, match="URL-safe"):
        statedir.ensure_keys(tmp_path, environ={"DOCKITCHEN_SERVER_TOKEN_KEY": std})
    with pytest.raises(ValueError, match="URL-safe"):
        statedir.ensure_keys(tmp_path, environ={"DOCKITCHEN_SERVER_TOKEN_KEY": _b64(40) + "!!"})
