"""Step 2.4, Task 1: `--json` on every command (Design calls 1 and 2, Review Focus 1). With the flag, stdout is
exactly one JSON object: the envelope `{"code", "lines", "warnings", ...}` or the error object `{"error", "code"}`;
anything else (a child process, a traceback, argparse's usage) goes to stderr."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

import json_cases
from dockitchen import jsonout

SCHEMAS = Path(__file__).resolve().parents[1] / "src" / "dockitchen" / "schemas" / "json"


@pytest.fixture
def case_ws(tmp_path, monkeypatch):
    f = json_cases.build(tmp_path)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    return f


def one_object(out: str) -> dict:
    """stdout holds exactly one JSON object on one line."""
    assert out.endswith("\n") and out.count("\n") == 1, out
    obj = json.loads(out)
    assert isinstance(obj, dict), out
    return obj


def error_object(code: int, out: str) -> dict:
    obj = one_object(out)
    assert set(obj) == {"error", "code"} and obj["code"] == code == 2, obj
    assert obj["error"] and "\n" not in obj["error"] and len(obj["error"]) <= 300
    return obj


PRINTING_STEP = '''import os
import subprocess
import sys


def run(doc, target, note, ctx):
    print("from print")                                                     # Python level: into `lines`
    subprocess.run([sys.executable, "-c", "print('hello')"], check=True)    # a child inheriting stdout
    subprocess.run(["git", "--version"], check=True)                        # git inheriting stdout
    os.write(1, b"raw fd write\\n")                                         # file descriptor 1 itself
    return doc
'''


def test_one_object_when_a_child_writes_to_stdout(case_ws):
    code_dir = case_ws.docs / json_cases.DOC / "recipe" / "code"
    code_dir.mkdir(parents=True, exist_ok=True)
    (code_dir / "noisy.py").write_text(PRINTING_STEP)
    json_cases.add_step(case_ws, "s002", after="s001", action="python", run="code/noisy.py")
    code, out, err = json_cases.run_json(["run", json_cases.DOC, "s002", "--json"])
    obj = one_object(out)
    assert code == 0 and obj["code"] == 0, out + err
    assert "hello" in err and "git version" in err and "raw fd write" in err
    assert "hello" not in out and "git version" not in out
    assert obj["warnings"] == [] and isinstance(obj["lines"], list)


def test_usage_error_is_error_object(case_ws):
    code, out, err = json_cases.run_json(["run", "--json"])
    obj = error_object(code, out)
    assert "required" in obj["error"] and "usage:" in err


def test_bad_input_error_object(case_ws):
    code, out, err = json_cases.run_json(["status", "nosuch", "--json"])
    assert "no document 'nosuch'" in error_object(code, out)["error"]


def test_outside_workspace_error_object(case_ws, tmp_path, monkeypatch):
    monkeypatch.delenv("DOCKITCHEN_WORKSPACE")
    (case_ws.home / ".config" / "dockitchen" / "config.yaml").unlink()     # no named workspace either
    empty = tmp_path / "empty"
    empty.mkdir()
    code, out, err = json_cases.run_json(["status", "alpha", "--json"], cwd=empty)
    assert "workspace" in error_object(code, out)["error"]


def test_crash_error_object(case_ws, monkeypatch, capfd):
    from dockitchen import cli
    from dockitchen.engine import cli as engine_cli

    def boom(args):
        raise KeyError("boom")
    monkeypatch.setattr(engine_cli, "cmd_status", boom)
    capfd.readouterr()
    code = cli.main(["status", json_cases.DOC, "--json"])
    out, err = capfd.readouterr()
    assert error_object(code, out)["error"] == "KeyError: 'boom'"
    assert "Traceback" in err and "Traceback" not in out


def test_stop_is_not_an_error(case_ws):
    code, out, err = json_cases.run_json(["run", json_cases.DOC, "s001", "--fresh", "--no-review", "--no-steps",
                                          "--json"])
    obj = one_object(out)
    assert code == 1 and obj["code"] == 1, out + err
    assert any(ln.startswith("STOP s001") for ln in obj["lines"])


def test_flag_anywhere_before_dashdash(case_ws):
    for argv in (["--json", "status", "alpha"], ["status", "--json", "alpha"], ["status", "alpha", "--json"],
                 ["--workspace", str(case_ws.root), "status", "alpha", "--json"]):
        code, out, err = json_cases.run_json(argv)
        assert code == 0 and one_object(out)["code"] == 0, (argv, out, err)
    code, out, _ = json_cases.run_json(["--json", "template", "list"])          # a native shape: still its own
    assert code == 0 and [r["name"] for r in json.loads(out)] == ["notes", "post"]
    assert jsonout.take_json_flag(["status", "--", "--json"]) == (False, ["status", "--", "--json"])
    assert jsonout.take_json_flag(["--json", "status", "a", "--", "--json"]) == (True, ["status", "a", "--", "--json"])
    assert jsonout.take_json_flag(["--json", "template", "list"]) == (True, ["template", "list", "--json"])
    assert jsonout.take_json_flag(["publish-queue", "--json", "process"]) == (True, ["publish-queue", "process"])
    assert jsonout.take_json_flag(["status", "a"]) == (False, ["status", "a"])


def test_command_name():
    assert jsonout.command_name(["status", "a"]) == "status"
    assert jsonout.command_name(["template", "show", "post"]) == "template show"
    assert jsonout.command_name(["workspace"]) == "workspace"
    assert jsonout.command_name(["workspace", "--json"]) == "workspace"
    assert jsonout.command_name(["publish-queue", "process", "--dry-run"]) == "publish-queue process"
    assert jsonout.command_name(["--help"]) == ""


def test_help_with_json_is_one_object(case_ws):
    for argv in (["run", "--help", "--json"], ["--help", "--json"], ["template", "list", "--help", "--json"]):
        code, out, err = json_cases.run_json(argv)
        obj = one_object(out)
        assert code == 0 and obj["code"] == 0, (argv, out, err)
        assert any("usage:" in ln for ln in obj["lines"])


def test_native_error_paths_become_error_objects(case_ws):
    code, out, err = json_cases.run_json(["template", "show", "nosuch", "--json"])
    assert "no template 'nosuch'" in error_object(code, out)["error"]
    code, out, err = json_cases.run_json(["publish", "--pending", "alpha", "--json"])    # BadInput in a native
    assert "--pending takes no document" in error_object(code, out)["error"]


def test_error_message_is_one_short_line():
    msg = jsonout.error_message("first   line\twith  space\nsecond line", "x")
    assert msg == "first line with space"
    assert len(jsonout.error_message("word " * 200, "x")) <= 300
    assert jsonout.error_message("", "status") == "status failed"


def test_put_and_warn(capsys):
    assert not jsonout.active()
    jsonout.put(a=1)                        # no-op when inactive
    jsonout.warn("careful")
    assert capsys.readouterr().err == "warning: careful\n"

    def fn(argv):
        jsonout.put(doc="alpha")
        jsonout.warn("careful")
        print("a line")
        return 0
    code = jsonout.run(["status", "alpha"], fn)
    out, err = capsys.readouterr()
    assert code == 0 and json.loads(out) == {"code": 0, "lines": ["a line"], "warnings": ["careful"], "doc": "alpha"}
    assert err == "warning: careful\n"


def test_nested_run_keeps_the_outer_object(capsys):
    def inner(argv):
        print("inner line")
        return 0

    def outer(argv):
        jsonout.put(doc="alpha")
        assert jsonout.run(["status", "x"], inner) == 0      # its object goes into the outer command's lines
        jsonout.warn("after")
        return 0
    assert jsonout.run(["status", "alpha"], outer) == 0
    obj = json.loads(capsys.readouterr().out)
    assert obj["doc"] == "alpha" and obj["warnings"] == ["after"] and len(obj["lines"]) == 1
    assert json.loads(obj["lines"][0])["lines"] == ["inner line"]


def test_error_schema(case_ws):
    import jsonschema
    schema = json.loads((SCHEMAS / "error.json").read_text())
    assert schema.get("additionalProperties") is False
    for argv in (["run", "--json"], ["status", "nosuch", "--json"], ["template", "show", "nosuch", "--json"],
                 ["--workspace", "nowhere-at-all", "status", "--json"]):
        code, out, _ = json_cases.run_json(argv)
        jsonschema.validate(error_object(code, out), schema)


def test_returned_2_error_names_the_cause(case_ws, tmp_path, monkeypatch):
    """A command that says why on stderr (or prints `<x> error: ...`) and returns 2 without raising: the error object
    carries that reason, not `<command> failed` (Task 3 review)."""
    code, out, _ = json_cases.run_json(["site", "check", "--site", str(tmp_path / "nope"), "--json"])
    assert error_object(code, out)["error"].startswith("no site folder at ")
    monkeypatch.delenv("DOCKITCHEN_LEAK_WORDS", raising=False)
    code, out, _ = json_cases.run_json(["leaks", str(case_ws.root), "--json"])
    assert error_object(code, out)["error"] == "no leak words: set $DOCKITCHEN_LEAK_WORDS or pass --words-file"
    json_cases.add_step(case_ws, "s002", after="s999", action="revise", persona="writers/house", body="x\n")
    code, out, _ = json_cases.run_json(["status", json_cases.DOC, "--json"])
    assert error_object(code, out)["error"].startswith("graph error: ")
    assert "names no step" in error_object(code, out)["error"]


def test_returned_2_reason_order(capsys):
    def fn(argv):
        print("a line")
        print("warning: later", file=sys.stderr)        # a warning is not the reason
        print("error: the real reason", file=sys.stderr)
        print("warning: after it", file=sys.stderr)
        return 2
    assert jsonout.run(["site", "check"], fn) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "the real reason", "code": 2}

    def quiet(argv):
        print("the last thing it said")
        return 2
    jsonout.run(["view", "x"], quiet)
    assert json.loads(capsys.readouterr().out)["error"] == "the last thing it said"
    jsonout.run(["view", "x"], lambda argv: 2)
    assert json.loads(capsys.readouterr().out)["error"] == "view failed"


CANARY = "tok-canary-5f3a9c"


def test_error_sentence_scrubs_urls(capsys):
    """A URL in the reason loses its user part, query and fragment (publishers/webhook.shown), where tokens sit."""
    def fn(argv):
        print(f"error: push to https://bot:{CANARY}@git.example.com/a/b.git?token={CANARY}#{CANARY} failed",
              file=sys.stderr)
        return 2
    jsonout.run(["commit"], fn)
    obj = json.loads(capsys.readouterr().out)
    assert obj == {"error": "push to https://git.example.com/a/b.git failed", "code": 2}
    assert CANARY not in json.dumps(obj)
    assert CANARY not in jsonout.error_message(f"x https://h/p?k={CANARY}", "c")


def test_interrupt_is_an_error_object(capsys):
    """Review P6: Ctrl-C during a command under --json still prints the error object (exit 2)."""
    def stopped(argv):
        print("half way")
        raise KeyboardInterrupt
    code = jsonout.run(["status", "alpha"], stopped)
    out = capsys.readouterr()
    assert error_object(code, out.out)["error"] == "interrupted"
    assert "half way" in out.err


def test_refusal_check_that_breaks_is_a_crash(capsys, monkeypatch):
    """Review P4: when telling a refusal from a crash itself fails, the object is still printed."""
    def broken(e):
        raise ImportError("engine broke")
    monkeypatch.setattr(jsonout, "_refusal", broken)

    def boom(argv):
        raise KeyError("boom")
    code = jsonout.run(["status", "alpha"], boom)
    out = capsys.readouterr()
    assert error_object(code, out.out)["error"] == "KeyError: 'boom'"
    assert "Traceback" in out.err


def test_no_descriptor_redirect_still_one_object(capsys, monkeypatch):
    """Review P3: when descriptor 1 cannot be pointed at stderr, the command runs without the redirect and the
    object is still printed; no descriptor is left open."""
    import os
    closed = []
    real_close = os.close

    def no_dup2(a, b):
        raise OSError("refused")
    monkeypatch.setattr(jsonout.os, "dup2", no_dup2)
    monkeypatch.setattr(jsonout.os, "close", lambda fd: (closed.append(fd), real_close(fd)))

    def fine(argv):
        print("ok")
        return 0
    code = jsonout.run(["status", "alpha"], fine)
    monkeypatch.undo()
    obj = one_object(capsys.readouterr().out)
    assert code == 0 and obj["lines"] == ["ok"] and len(closed) == 1
