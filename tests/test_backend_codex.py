"""The codex-cli backend against a fake `codex` script on PATH (Step 2.2b Task 4). Never a real call."""
import json
import os
import time

import pytest

from dockitchen.backends import BackendError, codex_cli, get_backend
from dockitchen.backends import env as backend_env
from fakecli import alive, make_cli

SCRIPT = r'''import json, os, sys, time
a = sys.argv[1:]
if a == ["--version"]:
    print("codex-cli 9.9.9"); sys.exit(0)
rec = {"argv": a, "stdin": sys.stdin.read(), "cwd": os.getcwd()}
open(os.environ["FAKE_CODEX_REC"], "w").write(json.dumps(rec))
mode = os.environ.get("FAKE_CODEX_MODE", "ok")
if mode == "fail":
    sys.stderr.write("boom: bad model"); sys.exit(3)
if mode == "grandchild":
    import subprocess
    g = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    open(os.environ["FAKE_CODEX_PID"], "w").write(str(g.pid))
    time.sleep(60)
if mode == "hang":
    import time; time.sleep(60)
if mode != "nolast":
    open(a[a.index("--output-last-message") + 1], "w").write("the answer\n")
'''


@pytest.fixture
def fake(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    make_cli(bindir, "codex", SCRIPT)
    rec = tmp_path / "rec.json"
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_CODEX_REC", str(rec))
    monkeypatch.delenv("FAKE_CODEX_MODE", raising=False)
    # The backend's child gets an allowlisted environment (Task 8); the shim's own controls ride along.
    real = backend_env.backend_env
    monkeypatch.setattr(backend_env, "backend_env", lambda *a, **k: {
        **real(*a, **k), **{k: v for k, v in os.environ.items() if k.startswith("FAKE_CODEX_")}})
    return rec


def test_argv_and_stdin(fake):
    c = get_backend("codex-cli").complete("SYS", "USER", "gpt-5")
    rec = json.loads(fake.read_text())
    a = rec["argv"]
    assert a[:7] == ["exec", "--model", "gpt-5", "--sandbox", "read-only", "--skip-git-repo-check",
                     "--output-last-message"]
    assert a[7].endswith("last.md") and a[8] == "-" and len(a) == 9
    assert rec["stdin"] == "SYS\n\n---\n\nUSER"
    assert c.text == "the answer\n"
    assert c.model == "gpt-5" and c.cost_usd is None
    assert c.command[:2] == ["codex", "exec"]


def test_runs_in_fresh_temp_dir(fake):
    get_backend("codex-cli").complete("s", "u", "m")
    cwd = json.loads(fake.read_text())["cwd"]
    assert "writer-codex-" in cwd and not os.path.exists(cwd)


def test_nonzero_exit_has_stderr_tail(fake, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_MODE", "fail")
    with pytest.raises(BackendError, match="exit 3") as e:
        get_backend("codex-cli").complete("s", "u", "m")
    assert "boom: bad model" in str(e.value) and "boom: bad model" in e.value.stderr


def test_timeout_kills(fake, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_MODE", "hang")
    monkeypatch.setattr(codex_cli, "TIMEOUT_S", 1)
    with pytest.raises(BackendError, match="timed out after 1s"):
        get_backend("codex-cli").complete("s", "u", "m")


def test_missing_last_message(fake, monkeypatch):
    monkeypatch.setenv("FAKE_CODEX_MODE", "nolast")
    with pytest.raises(BackendError, match="last message"):
        get_backend("codex-cli").complete("s", "u", "m")


def test_read_dirs_refused(fake):
    with pytest.raises(BackendError, match="codex-cli backend can't read files"):
        get_backend("codex-cli").complete("s", "u", "m", read_dirs=["/x"])
    assert not fake.exists()


def test_check_ok(fake):
    state, reason = get_backend("codex-cli").check()
    assert state == "ok" and "9.9.9" in reason


def test_check_skipped_when_absent(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert get_backend("codex-cli").check() == ("skipped", "codex not on PATH")


def test_timeout_kills_grandchildren(fake, monkeypatch, tmp_path):
    pidfile = tmp_path / "gpid"
    monkeypatch.setenv("FAKE_CODEX_MODE", "grandchild")
    monkeypatch.setenv("FAKE_CODEX_PID", str(pidfile))
    monkeypatch.setattr(codex_cli, "TIMEOUT_S", 1)
    t = time.monotonic()
    with pytest.raises(BackendError, match="timed out"):
        get_backend("codex-cli").complete("s", "u", "m")
    assert time.monotonic() - t < 10
    pid = int(pidfile.read_text())
    for _ in range(50):
        if not alive(pid):
            break
        time.sleep(0.1)
    else:
        pytest.fail("grandchild survived")


def test_missing_binary_at_call_time(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(BackendError, match="codex not on PATH; install the Codex CLI"):
        get_backend("codex-cli").complete("s", "u", "m")
