import json
import os
import sys

import pytest

from dockitchen import images_store, jobs, mcp_tools, portable
from dockitchen.backends import env, get_backend

_REAL_TUNING = env.tuning     # captured before conftest's test-hook wrapper replaces it

SHIM = f'''#!{sys.executable}
import json, os, sys
d = {{k: v for k, v in os.environ.items()}}
open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "dump.json"), "w").write(json.dumps(d))
a = sys.argv
if "--output-last-message" in a:
    open(a[a.index("--output-last-message") + 1], "w").write("ok")
    sys.stdin.read()
else:
    sys.stdin.read()
    print(json.dumps({{"result": "ok", "usage": {{}}}}))
'''

SECRETS = {"DOCKITCHEN_SERVER_SESSION_KEY": "sk", "ANTHROPIC_API_KEY": "ak", "SLACK_WEBHOOK_URL": "https://h",
           "CLAUDE_CODE_OAUTH_TOKEN": "tok"}


@pytest.fixture
def shims(tmp_path, monkeypatch):
    b = tmp_path / "bin"
    b.mkdir()
    for n in ("claude", "codex"):
        (b / n).write_text(SHIM)
        (b / n).chmod(0o755)
    monkeypatch.setenv("PATH", f"{b}{os.pathsep}{os.environ['PATH']}")
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy")
    monkeypatch.setenv("http_proxy", "http://proxy")
    return b / "dump.json"


def test_claude_env_holds_no_server_secret(shims):
    get_backend("claude-cli").complete("s", "u", "m")
    d = json.loads(shims.read_text())
    assert d["CLAUDE_CODE_OAUTH_TOKEN"] == "tok"
    for k in ("DOCKITCHEN_SERVER_SESSION_KEY", "ANTHROPIC_API_KEY", "SLACK_WEBHOOK_URL"):
        assert k not in d


def test_codex_env_holds_no_server_secret(shims, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", "/ch")
    get_backend("codex-cli").complete("s", "u", "m")
    d = json.loads(shims.read_text())
    assert d["CODEX_HOME"] == "/ch"
    for k in ("DOCKITCHEN_SERVER_SESSION_KEY", "ANTHROPIC_API_KEY", "SLACK_WEBHOOK_URL", "CLAUDE_CODE_OAUTH_TOKEN"):
        assert k not in d


def test_worker_env_has_no_server_secret(tmp_path, monkeypatch):
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    e = env.worker_env("claude-cli", None, tmp_path)
    assert e["CLAUDE_CODE_OAUTH_TOKEN"] == "tok"
    assert e["DOCKITCHEN_WORKSPACE"] == str(tmp_path) and e["DOCKITCHEN_PROGRESS"] == "1"
    assert "DOCKITCHEN_USER_CONFIG" in e
    for k in ("DOCKITCHEN_SERVER_SESSION_KEY", "ANTHROPIC_API_KEY", "SLACK_WEBHOOK_URL"):
        assert k not in e


def test_no_proxy_vars_passed(monkeypatch):
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.setenv(k, "x")
    assert not [k for k in env.backend_env("litellm") if "proxy" in k.lower()]


def _dump_cmd(tmp_path, out):
    script = tmp_path / "dump.py"
    script.write_text(f"import json, os, sys\nsys.stdin.read() if not sys.stdin.isatty() else None\n"
                      f"open({str(out)!r}, 'w').write(json.dumps(dict(os.environ)))\n"
                      f"print(json.dumps({{'ok': True}}))\n")
    return lambda *a, **k: [sys.executable, str(script)]


def test_jobs_start_child_env_scrubbed(tmp_path, monkeypatch):
    out = tmp_path / "jobenv.json"
    monkeypatch.setattr(portable, "dockitchen_cmd", _dump_cmd(tmp_path, out))
    monkeypatch.setenv("DOCKITCHEN_SERVER_SESSION_KEY", "sk")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://h")
    monkeypatch.setenv("DOCKITCHEN_USER", "ann")
    root = tmp_path / "ws"
    root.mkdir()
    r = jobs.start(root, "t", None, [["status"]])
    proc = jobs._procs[r["job"]]
    proc.wait(timeout=30)
    d = json.loads(out.read_text())
    assert "DOCKITCHEN_SERVER_SESSION_KEY" not in d and "SLACK_WEBHOOK_URL" not in d
    assert d["DOCKITCHEN_USER"] == "ann"


def test_run_sync_child_env_scrubbed(tmp_path, monkeypatch):
    out = tmp_path / "syncenv.json"
    monkeypatch.setattr(portable, "dockitchen_cmd", _dump_cmd(tmp_path, out))
    monkeypatch.setenv("DOCKITCHEN_SERVER_SESSION_KEY", "sk")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://h")
    monkeypatch.setenv("DOCKITCHEN_USER", "ann")
    root = tmp_path / "ws"
    root.mkdir()
    mcp_tools.run_sync(["status"], root, {})
    d = json.loads(out.read_text())
    assert "DOCKITCHEN_SERVER_SESSION_KEY" not in d and "SLACK_WEBHOOK_URL" not in d
    assert d["DOCKITCHEN_USER"] == "ann"


def test_secret_mapped_to_fixed_credential_name():
    environ = {"PATH": "/bin", "DK_TEAM_KEY": "v", "ANTHROPIC_API_KEY": "other"}
    e = env.backend_env("anthropic", environ, secret="DK_TEAM_KEY")
    assert e["ANTHROPIC_API_KEY"] == "v" and "DK_TEAM_KEY" not in e
    e = env.backend_env("litellm", {"OA": "1", "G": "2"}, secret={"OPENAI_API_KEY": "OA", "GEMINI_API_KEY": "G"})
    assert e == {"OPENAI_API_KEY": "1", "GEMINI_API_KEY": "2"}


def test_server_flag_passed_to_worker(tmp_path):
    assert env.worker_env("fake", None, tmp_path, environ={"DOCKITCHEN_SERVER": "1"})["DOCKITCHEN_SERVER"] == "1"
    assert "DOCKITCHEN_SERVER" not in env.worker_env("fake", None, tmp_path, environ={})


def test_user_config_env_override(tmp_path, monkeypatch):
    from dockitchen import userconfig
    monkeypatch.setenv("DOCKITCHEN_USER_CONFIG", str(tmp_path / "c.yaml"))
    assert userconfig.path() == tmp_path / "c.yaml"


def test_image_fetch_refuses_metadata_address():
    with pytest.raises(images_store.ImageInputError):
        images_store.fetch_url("https://169.254.169.254/x")


def test_worker_tuning_is_an_allowlist_and_carries_no_hooks():
    """Task 8 fix round: test_done_when's app workers lost PYTHONPATH and its model file, test-only variables. They
    stay out of production: only WRITER_*, the config/cache/trust folders and the Sapling checker key pass."""
    environ = {"PYTHONPATH": "/hook", "DONE_WHEN_MODEL": "/m", "DOCKITCHEN_SERVER_SESSION_KEY": "sk",
               "ANTHROPIC_API_KEY": "ak", "WRITER_BACKEND": "fake", "DOCKITCHEN_TRUST": "refuse"}
    assert _REAL_TUNING(environ) == {"WRITER_BACKEND": "fake", "DOCKITCHEN_TRUST": "refuse"}


def test_claude_env_keeps_the_account_name_for_a_keychain_sign_in(shims, monkeypatch):
    """Claude Code reads a subscription sign-in from the macOS keychain under $USER: without it, "Not logged in"."""
    monkeypatch.setenv("USER", "pat")
    monkeypatch.setenv("LOGNAME", "pat")
    get_backend("claude-cli").complete("s", "u", "m")
    d = json.loads(shims.read_text())
    assert d["USER"] == "pat" and d["LOGNAME"] == "pat"
