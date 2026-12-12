"""`dockitchen connect model`, `doctor` backend lines and the missing-backend stop messages (Step 2.2b Task 5).
Fake `claude`/`codex` scripts on PATH, a fake keyring module, getpass patched. Never a real call or the real keychain."""
import json
import os
import stat
import sys
import types

import pytest

from dockitchen import cli
from dockitchen.backends import BackendError, get_backend
from dockitchen.plugins import registry

CLAUDE = """#!{py}
import sys
if sys.argv[1:] == ["--version"]:
    print("{version} (Claude Code)")
else:
    print('{{"result": "pong", "usage": {{"input_tokens": 3, "output_tokens": 1}}}}')
"""


def _fake_claude(tmp_path, monkeypatch, version):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    exe = bindir / "claude"
    exe.write_text(CLAUDE.format(py=sys.executable, version=version))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture
def no_extras(monkeypatch):
    """No codex, no litellm/anthropic, no keys: only the fake claude (if a test adds it) and fake backends."""
    for mod in ("anthropic", "litellm"):
        monkeypatch.setitem(sys.modules, mod, None)
    monkeypatch.setattr("importlib.util.find_spec", lambda name, *a: None if name in ("anthropic", "litellm") else object())
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "WRITER_BACKEND"):
        monkeypatch.delenv(k, raising=False)


def _lines(capsys):
    return capsys.readouterr().out.splitlines()


def test_doctor_backend_lines(tmp_path, monkeypatch, capsys, tmp_workspace, no_extras):
    tmp_workspace()
    _fake_claude(tmp_path, monkeypatch, "2.1.346")
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + "/usr/bin" + os.pathsep + "/bin")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert cli.main(["doctor"]) == 0
    out = _lines(capsys)
    block = out[out.index("backends") + 1:]
    assert "  claude-cli ok (2.1.346)" in block
    assert "  anthropic skipped: install dockitchen[anthropic]" in block
    assert "  litellm skipped: install dockitchen[litellm]" in block
    assert any(line.startswith("  codex-cli skipped: codex not on PATH") for line in block)
    assert "  fake ok (test backend)" in block


def test_claude_too_old_fails_with_both_versions_and_exit_1(tmp_path, monkeypatch, capsys, tmp_workspace, no_extras):
    tmp_workspace()
    _fake_claude(tmp_path, monkeypatch, "2.0.9")
    assert cli.main(["doctor"]) == 1
    assert "  claude-cli failed: claude 2.0.9 is older than 2.1.0; update Claude Code" in _lines(capsys)


def test_claude_missing_fails_when_writer_uses_it(tmp_path, monkeypatch, capsys, tmp_workspace, no_extras):
    tmp_workspace()
    monkeypatch.setenv("PATH", str(tmp_path))
    assert cli.main(["doctor"]) == 1
    assert any(line.startswith("  claude-cli failed: claude not on PATH") for line in _lines(capsys))


def test_claude_failure_ignored_when_writer_uses_another_backend(tmp_path, monkeypatch, capsys, tmp_workspace, no_extras):
    tmp_workspace(defaults={"models": {"writer": "fake:m"}})
    monkeypatch.setenv("PATH", str(tmp_path))
    assert cli.main(["doctor"]) == 0
    assert any(line.startswith("  claude-cli failed:") for line in _lines(capsys))


def test_other_backend_failure_never_changes_exit(tmp_path, monkeypatch, tmp_workspace, no_extras):
    tmp_workspace()
    _fake_claude(tmp_path, monkeypatch, "2.1.0")
    codex = tmp_path / "bin" / "codex"
    codex.write_text("#!/bin/sh\nexit 3\n")
    codex.chmod(0o755)
    assert cli.main(["doctor"]) == 0


def test_connect_model_lists(tmp_path, monkeypatch, capsys, no_extras):
    _fake_claude(tmp_path, monkeypatch, "2.1.346")
    assert cli.main(["connect", "model"]) == 0
    out = capsys.readouterr().out
    assert "claude-cli ok (2.1.346)" in out and "fake ok (test backend)" in out
    assert cli.main(["connect", "model", "anthropic"]) == 0
    assert capsys.readouterr().out.strip() == "anthropic skipped: install dockitchen[anthropic]"


def _keyring(monkeypatch):
    store = {}
    mod = types.ModuleType("keyring")
    mod.get_password = lambda s, n: store.get((s, n))
    mod.set_password = lambda s, n, v: store.__setitem__((s, n), v)
    monkeypatch.setitem(sys.modules, "keyring", mod)
    return store


def test_connect_model_key_stores_through_keyring(monkeypatch, capsys):
    store = _keyring(monkeypatch)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": " sk-secret \n")
    assert cli.main(["connect", "model", "anthropic", "--key"]) == 0
    assert store == {("dockitchen", "ANTHROPIC_API_KEY"): "sk-secret"}
    out = capsys.readouterr().out
    assert "stored ANTHROPIC_API_KEY" in out and "sk-secret" not in out
    assert cli.main(["connect", "model", "litellm", "--key", "--key-name", "GEMINI_API_KEY"]) == 0
    assert ("dockitchen", "GEMINI_API_KEY") in store


def test_connect_model_key_without_keyring(monkeypatch, capsys):
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "sk")
    assert cli.main(["connect", "model", "anthropic", "--key"]) == 2
    assert "install dockitchen[keyring] or set ANTHROPIC_API_KEY in your environment" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["claude-cli", "--key"], ["anthropic", "--key", "--key-name", "OPENAI_API_KEY"],
                                  ["litellm", "--key", "--key-name", "OLLAMA_API_BASE"], ["nope"], ["--key"]])
def test_connect_model_refusals(monkeypatch, argv, capsys):
    store = _keyring(monkeypatch)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "sk")
    assert cli.main(["connect", "model", *argv]) == 2
    assert store == {}


def test_connect_model_test_runs_fake_backend(tmp_path, monkeypatch, capsys):
    resp = tmp_path / "r.json"
    resp.write_text(json.dumps(["pong"]))
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(resp))
    assert cli.main(["connect", "model", "fake", "--test"]) == 0
    assert "fake test ok: 'pong'" in capsys.readouterr().out


def test_connect_model_test_against_fake_claude(tmp_path, monkeypatch, capsys, no_extras):
    _fake_claude(tmp_path, monkeypatch, "2.1.346")
    assert cli.main(["connect", "model", "claude-cli", "--test"]) == 0
    assert "claude-cli test ok: 'pong'" in capsys.readouterr().out


def test_connect_model_test_caps_max_tokens_and_reports_failure(monkeypatch, capsys):
    seen = []

    class Probe:
        name = "probe"

        def complete(self, system, user, model, read_dirs=None):
            seen.append((MAX_TOKENS_HOLDER.MAX_TOKENS, model))
            raise BackendError("no credit")

    MAX_TOKENS_HOLDER = sys.modules[__name__]
    monkeypatch.setattr(MAX_TOKENS_HOLDER, "MAX_TOKENS", 64000, raising=False)
    monkeypatch.setitem(registry._bundled, ("backend", "probe"), registry.Plugin("probe", "backend", 1, "bundled", Probe))
    assert cli.main(["connect", "model", "probe", "--test", "--model", "m1"]) == 1
    assert seen == [(1, "m1")] and MAX_TOKENS_HOLDER.MAX_TOKENS == 64000
    assert "probe test failed: no credit" in capsys.readouterr().err


def test_connect_model_test_needs_a_model_for_codex(monkeypatch, capsys, no_extras):
    assert cli.main(["connect", "model", "codex-cli", "--test"]) == 2
    assert "pass --model" in capsys.readouterr().err


@pytest.mark.parametrize("backend, setup, expect", [
    ("claude-cli", "nopath", "could not run claude"),
    ("codex-cli", "nopath", "codex not on PATH"),
    ("anthropic", "nosdk", "the anthropic backend needs the SDK"),
    ("anthropic", "nokey", "no ANTHROPIC_API_KEY"),
    ("litellm", "nopkg", "the litellm backend needs the package"),
])
def test_missing_backend_stop_names_connect_model(tmp_path, monkeypatch, backend, setup, expect):
    if setup == "nopath":
        monkeypatch.setenv("PATH", str(tmp_path))
    elif setup == "nosdk":
        monkeypatch.setitem(sys.modules, "anthropic", None)
    elif setup == "nokey":
        monkeypatch.setitem(sys.modules, "anthropic", types.ModuleType("anthropic"))
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    else:
        monkeypatch.setitem(sys.modules, "litellm", None)
    with pytest.raises(BackendError) as e:
        get_backend(backend).complete("s", "u", "m")
    assert expect in str(e.value) and "dockitchen connect model" in str(e.value)
