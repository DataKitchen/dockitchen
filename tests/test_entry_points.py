"""Step 2.1, Task 12: what the server minions and the Library hook need from the package.

`dockitchen hook library` (the Claude Code PostToolUse hook), `publish-queue process` run by the server with only
$DOCKITCHEN_WORKSPACE set, the program name in messages, and the version.
"""
import ast
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

import dockitchen
from dockitchen.workspace import FILE

SRC = Path(dockitchen.__file__).resolve().parent
REPO = SRC.parents[1]


def _run(args, cwd, stdin="", **env_extra):
    env = {k: v for k, v in os.environ.items() if k not in ("DOCKITCHEN_WORKSPACE", "WRITER_DOCS")}
    env.update(env_extra)
    return subprocess.run([sys.executable, "-m", "dockitchen", *args], cwd=cwd, env=env, input=stdin,
                          capture_output=True, text=True)


def _workspace(root: Path, **keys) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / FILE).write_text(yaml.safe_dump({"docs": "writing", **keys}))
    (root / "writing").mkdir(exist_ok=True)
    return root


# -- the hook -------------------------------------------------------------------------------------------------------

def test_hook_subcommand_exit_zero(tmp_path):
    """Empty, garbage and real hook events: always exit 0, and nothing on stdout but a hook answer."""
    ws = _workspace(tmp_path / "ws")
    event = json.dumps({"session_id": "s1", "hook_event_name": "PostToolUse", "tool_name": "Bash"})
    for stdin in ("", "this is not json {", event):
        r = _run(["hook", "library"], ws, stdin=stdin)
        assert r.returncode == 0, (stdin, r.stdout, r.stderr)
        assert "Traceback" not in r.stdout + r.stderr
        if r.stdout.strip():
            assert json.loads(r.stdout)["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    r = _run(["hook", "library"], tmp_path, stdin=event)         # outside any workspace: nothing to do, silently
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")


def _library_ready(root: Path, **keys) -> Path:
    """A workspace where the Library hook has work to do: its state folder holds the canvas list and the Library's
    artifact url, and nothing was published yet, so the hook builds the page and tells the session."""
    ws = _workspace(root, state="st", **keys)
    (ws / "st").mkdir()
    (ws / "st" / "flow_canvases.json").write_text("{}")
    (ws / "st" / "library.json").write_text(json.dumps({"url": "https://example.invalid/lib"}))
    return ws


def test_hook_silent_when_requires_fails(tmp_path):
    """Review Focus 2 / M9: a workspace needing a newer dockitchen gets no hook output at all, exit 0, and no build.
    The control (the same workspace without `requires`) shows the hook would otherwise build and speak."""
    event = json.dumps({"session_id": "s1"})
    control = _library_ready(tmp_path / "control")
    r = _run(["hook", "library"], control, stdin=event)
    assert r.returncode == 0, r.stderr
    assert "dockitchen library --published" in json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
    assert (control / "st" / "library" / "index.html").exists()
    ws = _library_ready(tmp_path / "ws", requires="dockitchen>=99.0.0", upgrade_hint="upgrade it")
    for stdin in ("", event):
        r = _run(["hook", "library"], ws, stdin=stdin)
        assert (r.returncode, r.stdout, r.stderr) == (0, "", ""), r
    assert sorted(p.name for p in (ws / "st").iterdir()) == ["flow_canvases.json", "library.json"]    # built nothing


def test_hook_silent_on_bad_workspace(tmp_path):
    """Parked T4-m1: inside a Claude Code hook a bad --workspace or $DOCKITCHEN_WORKSPACE is no error: exit 0, silent."""
    ws = _workspace(tmp_path / "ws")
    cases = [
        (["--workspace", "no-such-workspace", "hook", "library"], {}),
        (["hook", "library", "--workspace", str(tmp_path / "missing")], {}),
        (["hook", "library", "--workspace"], {}),
        (["hook", "library"], {"DOCKITCHEN_WORKSPACE": "no-such-workspace"}),
        (["hook", "library"], {"DOCKITCHEN_WORKSPACE": str(tmp_path / "missing")}),
    ]
    for args, env in cases:
        r = _run(args, ws, stdin=json.dumps({"session_id": "s1"}), **env)
        assert (r.returncode, r.stdout, r.stderr) == (0, "", ""), (args, env, r)
    r = _run(["--workspace", "no-such-workspace", "status", "x"], ws)    # other commands still refuse a bad one
    assert r.returncode == 2 and "unknown workspace 'no-such-workspace'" in r.stderr


def test_hook_unknown_name(tmp_path):
    r = _run(["hook", "nope"], tmp_path)
    assert r.returncode == 2 and "Traceback" not in r.stderr
    assert r.stderr.strip() == "dockitchen hook: unknown hook 'nope'; known: library"


def test_hook_message_names_dockitchen(tmp_path, monkeypatch, capsys):
    """When the Library changed, the hook tells the session once, with workspace-relative paths and the
    `dockitchen` command (no writer/.venv)."""
    ws = _workspace(tmp_path / "ws", state="st")
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(ws))
    (ws / "st").mkdir()
    (ws / "st" / "library.json").write_text(json.dumps({"url": "https://example.invalid/lib"}))
    from dockitchen import library
    from dockitchen.hooks import library_hook
    library._pending().parent.mkdir(parents=True)
    library._pending().write_text("sig1\n")
    monkeypatch.setattr(library, "stale", lambda: False)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"session_id": "s1"})))
    assert library_hook.main() == 0
    msg = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "file_path=st/library/index.html" in msg and "st/library/files.json" in msg
    assert "`dockitchen library --published`" in msg and "writer/.venv" not in msg
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"session_id": "s1"})))
    assert library_hook.main() == 0 and capsys.readouterr().out == ""           # once per session per change


# -- the publish queue, as the server runs it -----------------------------------------------------------------------

def test_publish_queue_from_any_cwd(tmp_path):
    """Only $DOCKITCHEN_WORKSPACE set, run from an unrelated folder: `process --dry-run` finds the workspace's
    pending request (here with a target the workspace lacks, so it reports it and publishes nothing)."""
    ws = _workspace(tmp_path / "ws")
    req = ws / "writing" / "demo" / "publish_requests" / "20261211-120000-blog.yaml"
    req.parent.mkdir(parents=True)
    req.write_text(yaml.safe_dump({"doc": "demo", "target": "blog", "status": "pending"}))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    for args in (["publish-queue", "process", "--dry-run"], ["publish-queue", "process"]):
        r = _run(args, elsewhere, DOCKITCHEN_WORKSPACE=str(ws))
        assert r.returncode == 0, r.stderr
        out = json.loads(r.stdout)
        assert [(o["doc"], o["target"], o["status"]) for o in out] == [("demo", "blog", "failed")]
        assert out[0]["error"] == "unknown target 'blog'"
    r = _run(["publish-queue", "process", "--dry-run"], elsewhere)         # and without it: one line, exit 2
    assert r.returncode == 2 and "Traceback" not in r.stderr and len(r.stderr.strip().splitlines()) == 1


# -- messages and version -------------------------------------------------------------------------------------------

OLD = re.compile(r"writer\.py|writer/\.venv|(?:^|[`\"'(]|\s)W (?=[a-z])")


def _docstring_nodes(tree) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def test_no_writer_py_in_messages():
    """No string the package prints, raises, writes or passes to argparse names `writer.py`, `writer/.venv` or the
    old `W <command>` shorthand (docstrings are not messages, except publish_queue's, which is its --help)."""
    hits = []
    for f in sorted(SRC.rglob("*.py")):
        tree = ast.parse(f.read_text())
        skip = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
                if OLD.search(node.value):
                    hits.append(f"{f.relative_to(SRC)}:{node.lineno}: {node.value.strip()[:90]!r}")
    for f in sorted(SRC.rglob("*.py")):          # a docstring that becomes --help text counts as a message
        text = f.read_text()
        if "__doc__" in text and OLD.search(ast.get_docstring(ast.parse(text)) or ""):
            hits.append(f"{f.relative_to(SRC)}: module docstring (used as help)")
    assert not hits, "\n".join(hits)


def test_engine_help_says_dockitchen(tmp_path):
    r = _run(["status"], tmp_path)          # missing argument: argparse prints the usage line with the program name
    assert r.returncode == 2 and r.stderr.startswith("usage: dockitchen status")


def test_version_007(tmp_path):
    r = _run(["--version"], tmp_path)
    assert r.returncode == 0 and r.stdout.strip() == "dockitchen 0.0.7"
    # tomllib is 3.11+ and the package supports 3.10: read the [project] version line directly.
    assert re.search(r'^version = "([^"]+)"', (REPO / "pyproject.toml").read_text(), re.M).group(1) == "0.0.7"
    assert json.loads((REPO / ".claude-plugin" / "plugin.json").read_text())["version"] == "0.0.7"
    assert json.loads((REPO / ".claude-plugin" / "marketplace.json").read_text())["plugins"][0]["version"] == "0.0.7"
