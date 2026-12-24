import json
import os
import subprocess
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from dockitchen import portable
from dockitchen.backends import BackendError, get_backend
from dockitchen.backends.claude_cli import ClaudeCLI
from dockitchen.backends.fake import FakeBackend
from dockitchen.backends.images import NoImageBackend, get_image_backend


def _patch(monkeypatch, result):
    seen = {}

    def fake_run(cmd, input, capture_output, text, timeout, cwd=None, env=None):
        seen.update(cmd=cmd, input=input, timeout=timeout, cwd=cwd, env=env)
        if "--system-prompt-file" in cmd:       # Windows (claude.cmd): read it before its folder goes
            seen["system_file"] = Path(cmd[cmd.index("--system-prompt-file") + 1]).read_text(encoding="utf-8")
        if isinstance(result, Exception):
            raise result
        return result(cmd)
    monkeypatch.setattr(subprocess, "run", fake_run)
    return seen


def test_claude_cli_builds_command_and_parses_json(monkeypatch):
    body = {"result": "hi", "is_error": False,
            "usage": {"input_tokens": 5, "output_tokens": 2, "cache_creation_input_tokens": 10,
                      "cache_read_input_tokens": 3},
            "modelUsage": {"claude-sonnet-5-5": {}}, "duration_ms": 1200}
    seen = _patch(monkeypatch, lambda cmd: CompletedProcess(cmd, 0, json.dumps(body), ""))
    c = ClaudeCLI().complete("SYS", "USER", "claude-sonnet-5-5")
    assert Path(seen["cmd"][0]).stem == "claude" and seen["cmd"][1] == "-p" and "--no-session-persistence" in seen["cmd"]
    if portable.WINDOWS:        # the fake claude is a .cmd there
        assert seen["system_file"] == "SYS" and "--system-prompt" not in seen["cmd"]
    else:
        assert seen["cmd"][seen["cmd"].index("--system-prompt") + 1] == "SYS"
    assert seen["cmd"][seen["cmd"].index("--tools") + 1] == "" and seen["input"] == "USER"
    assert "--strict-mcp-config" in seen["cmd"] and "--disable-slash-commands" in seen["cmd"]
    assert seen["cmd"][seen["cmd"].index("--setting-sources") + 1] == ""
    assert "--bare" not in seen["cmd"]
    assert seen["cwd"] and seen["cwd"] != os.getcwd()
    assert seen["timeout"] == 600
    assert (c.text, c.input_tokens, c.output_tokens) == ("hi", 18, 2)
    assert c.model == "claude-sonnet-5-5" and c.duration_s == 1.2 and c.command[0] == "claude"
    assert c.command[c.command.index("--system-prompt") + 1] == "SYS"
    if not portable.WINDOWS:
        assert c.command[1:] == seen["cmd"][1:]


def test_claude_cmd_on_windows_gets_its_system_prompt_in_a_file(monkeypatch, tmp_path):
    """cmd.exe cuts a .cmd program's argument at its first line break: a many-line system prompt goes in a file."""
    from dockitchen.backends import claude_cli
    monkeypatch.setattr(portable, "WINDOWS", True)
    monkeypatch.setattr(portable, "exe", lambda name: rf"C:\npm\{name}.CMD")
    argv = claude_cli._argv(["claude", "-p", "--system-prompt", "one\ntwo % \"three\"", "--tools", ""], str(tmp_path))
    assert argv[:2] == [r"C:\npm\claude.CMD", "-p"] and "--system-prompt" not in argv and argv[-2:] == ["--tools", ""]
    f = Path(argv[argv.index("--system-prompt-file") + 1])
    assert f.parent == tmp_path and f.read_text(encoding="utf-8") == "one\ntwo % \"three\""
    monkeypatch.setattr(portable, "exe", lambda name: rf"C:\bin\{name}.exe")      # a real program gets it as is
    assert claude_cli._argv(["claude", "--system-prompt", "a\nb"], str(tmp_path))[1:] == ["--system-prompt", "a\nb"]


def test_claude_cli_nonzero_raises_with_stderr(monkeypatch):
    _patch(monkeypatch, lambda cmd: CompletedProcess(cmd, 1, "", "usage limit reached"))
    with pytest.raises(BackendError, match="usage limit") as e:
        ClaudeCLI().complete("s", "u", "m")
    assert e.value.stderr == "usage limit reached"


def test_claude_cli_nonzero_stderr_falls_back_to_stdout(monkeypatch):
    _patch(monkeypatch, lambda cmd: CompletedProcess(cmd, 2, "from stdout", ""))
    with pytest.raises(BackendError) as e:
        ClaudeCLI().complete("s", "u", "m")
    assert e.value.stderr == "from stdout"


def test_claude_cli_is_error_raises(monkeypatch):
    _patch(monkeypatch, lambda cmd: CompletedProcess(
        cmd, 0, json.dumps({"is_error": True, "result": "boom"}), ""))
    with pytest.raises(BackendError, match="boom") as e:
        ClaudeCLI().complete("s", "u", "m")
    assert e.value.stderr == "boom"


def test_claude_cli_missing_binary(monkeypatch):
    _patch(monkeypatch, FileNotFoundError("claude"))
    with pytest.raises(BackendError, match="could not run claude"):
        ClaudeCLI().complete("s", "u", "m")


def test_claude_cli_timeout(monkeypatch):
    _patch(monkeypatch, subprocess.TimeoutExpired("claude", 600))
    with pytest.raises(BackendError, match="timed out after 600s"):
        ClaudeCLI().complete("s", "u", "m")


def test_fake_backend_list_and_calls():
    b = FakeBackend(["a", "b"])
    assert b.complete("s", "u", "m").text == "a"
    c = b.complete("s2", "u2", "m2")
    assert (c.text, c.model, c.input_tokens, c.command) == ("b", "m2", 0, ["fake"])
    assert b.calls == [("s", "u", "m"), ("s2", "u2", "m2")]
    with pytest.raises(BackendError, match="ran out of responses"):
        b.complete("s", "u", "m")


def test_fake_backend_callable():
    b = FakeBackend(lambda s, u, m: f"{s}|{u}|{m}")
    assert b.complete("s", "u", "m").text == "s|u|m"


def test_get_backend(monkeypatch, tmp_path):
    assert isinstance(get_backend(), ClaudeCLI)
    f = tmp_path / "r.json"
    f.write_text('["x"]')
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(f))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    assert get_backend().complete("s", "u", "m").text == "x"
    with pytest.raises(ValueError):
        get_backend("nope")


def test_no_image_backend():
    with pytest.raises(NoImageBackend, match="no image backend configured"):
        get_image_backend("none").generate("a prompt", None, "out.png")
    with pytest.raises(ValueError):
        get_image_backend("nope")


def test_backend_names_and_cost_default():
    from dockitchen.backends import Completion
    assert ClaudeCLI.name == "claude-cli" and FakeBackend.name == "fake"
    assert Completion("t", "m", 1, 2, 0.1).cost_usd is None
    assert FakeBackend(["x"]).complete("s", "u", "m").cost_usd is None


def test_claude_cli_web_tools_only_when_asked(monkeypatch):
    seen = []

    def run(cmd, **kw):
        seen.append((cmd, kw["timeout"]))
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"result": "ok"}), "")
    monkeypatch.setattr(subprocess, "run", run)
    b = ClaudeCLI()
    b.complete("s", "u", "m")
    b.complete("s", "u", "m", web=True)
    plain, web = seen
    assert plain[0][plain[0].index("--tools") + 1] == "" and "--allowedTools" not in plain[0]
    assert web[0][web[0].index("--tools") + 1] == web[0][web[0].index("--allowedTools") + 1] == "WebSearch,WebFetch"
    assert web[1] > plain[1]


def test_web_refused_by_a_backend_without_it():
    from dockitchen.engine.cli import _LazyBackend
    lazy = _LazyBackend.__new__(_LazyBackend)
    lazy._last, lazy._build = None, lambda name: FakeBackend(["x"])
    with pytest.raises(BackendError, match="can't search the web"):
        lazy.complete("s", "u", "fake:m", web=True)


def test_web_header(tmp_path):
    from dockitchen.engine.personas import _header
    assert _header("web: true\nmodel: m\n# Reviewer")["web"] == "true"
    assert "web" not in _header("# Reviewer\nweb: true\n")


def test_lazy_backend_passes_web_only_when_asked():
    from dockitchen.engine.cli import _LazyBackend
    seen = []

    class Web:
        name, web = "webby", True

        def complete(self, system, user, model, read_dirs=None, **kw):
            seen.append(kw)
            from dockitchen.backends import Completion
            return Completion("t", model, 0, 0, 0)
    lazy = _LazyBackend.__new__(_LazyBackend)
    lazy._last, lazy._made, lazy._build = None, {}, lambda name: Web()
    lazy.complete("s", "u", "fake:m")
    lazy.complete("s", "u", "fake:m", web=True)
    assert seen == [{}, {"web": True}] and _LazyBackend.web is True
