"""Step 2.1, Task 6: the state file's name lives in one place.

`config.state_file_for` picks `state.yaml` or the old `writer.yaml`; `migrate.py` renames one to the other. Every other
module reaches the state file through `doc_paths(doc).state_file`, `config.state_file_for` or `config.is_doc`, so no
other source file may name `writer.yaml` as a path.

Task 8: where a document's version is lives in engine/heads.py (`main` in heads.yaml, each person's `current` in
`.state/<user>.yaml`), and `steps.set_current` is the one way to move it. So no other module writes a `["current"]`
key (an assignment, a `del`, `.pop("current")`, `.setdefault("current", …)` or `.update(current=…)`). userconfig.py
is the exception: its `current` is the current workspace, not a document's."""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "dockitchen"
ALLOWED = {"engine/config.py", "engine/migrate.py"}
PATHLIKE = re.compile(r"(?:^|[/\\])writer\.yaml$")       # "writer.yaml", "doc/writer.yaml"; not prose in a docstring
QUOTED = re.compile(r"""["'`/]writer\.yaml["'`]""")       # pages and scripts: a quoted path


def _offenders() -> list[str]:
    bad = []
    for f in sorted(SRC.rglob("*")):
        rel = f.relative_to(SRC).as_posix()
        if not f.is_file() or "__pycache__" in f.parts or rel in ALLOWED:
            continue
        if f.suffix == ".py":
            for node in ast.walk(ast.parse(f.read_text(), str(f))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and PATHLIKE.search(node.value):
                    bad.append(f"{rel}:{node.lineno}")
        elif f.suffix in (".html", ".js", ".sh"):
            for n, line in enumerate(f.read_text().splitlines(), 1):
                if QUOTED.search(line):
                    bad.append(f"{rel}:{n}")
    return bad


CURRENT_ALLOWED = {"engine/heads.py", "engine/steps.py", "userconfig.py"}
KEY_CALLS = {"pop", "setdefault", "__setitem__", "__delitem__"}


def _current_writes(tree: ast.AST) -> list[int]:
    lines = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del))
                and isinstance(node.slice, ast.Constant) and node.slice.value == "current"):
            lines.append(node.lineno)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if (node.func.attr in KEY_CALLS and node.args and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "current"):
                lines.append(node.lineno)
            elif node.func.attr == "update" and any(k.arg == "current" for k in node.keywords):
                lines.append(node.lineno)
    return lines


def _current_offenders() -> list[str]:
    bad = []
    for f in sorted(SRC.rglob("*.py")):
        rel = f.relative_to(SRC).as_posix()
        if "__pycache__" in f.parts or rel in CURRENT_ALLOWED:
            continue
        bad += [f"{rel}:{n}" for n in _current_writes(ast.parse(f.read_text(), str(f)))]
    return bad


def test_no_direct_state_paths():
    bad = _offenders()
    assert not bad, f"'writer.yaml' named outside config.py and migrate.py (use doc_paths/state_file_for): {bad}"


def test_the_scan_finds_a_planted_path(tmp_path, monkeypatch):
    """The scan is not vacuous: a module that joins 'writer.yaml' onto a folder is caught."""
    me = sys.modules[__name__]
    (tmp_path / "engine").mkdir()
    (tmp_path / "engine" / "x.py").write_text('"""Docs about writer.yaml are fine."""\np = root / "writer.yaml"\n')
    (tmp_path / "page.html").write_text("<script>fetch(doc + '/writer.yaml')</script>\n")
    monkeypatch.setattr(me, "SRC", tmp_path)
    assert me._offenders() == ["engine/x.py:2", "page.html:1"]


def test_current_written_only_by_heads_and_steps():
    bad = _current_offenders()
    assert not bad, f"a ['current'] key written outside engine/heads.py and engine/steps.py (use steps.set_current, " \
                    f"heads.set_user_current or heads.pick): {bad}"


def test_the_current_scan_finds_planted_writes(tmp_path, monkeypatch):
    me = sys.modules[__name__]
    (tmp_path / "engine").mkdir()
    (tmp_path / "engine" / "x.py").write_text(
        'state["current"] = s\nstate.pop("current", None)\ndel state["current"]\nstate.update(current=s)\n'
        'x = state["current"]\nstate.get("current")\n')
    (tmp_path / "engine" / "heads.py").write_text('state["current"] = s\n')
    monkeypatch.setattr(me, "SRC", tmp_path)
    assert me._current_offenders() == ["engine/x.py:1", "engine/x.py:2", "engine/x.py:3", "engine/x.py:4"]
