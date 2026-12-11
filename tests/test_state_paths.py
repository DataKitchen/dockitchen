"""Step 2.1, Task 6: the state file's name lives in one place.

`config.state_file_for` picks `state.yaml` or the old `writer.yaml`; `migrate.py` renames one to the other. Every other
module reaches the state file through `doc_paths(doc).state_file`, `config.state_file_for` or `config.is_doc`, so no
other source file may name `writer.yaml` as a path. Task 8 extends this scan."""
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
