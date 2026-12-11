"""No DataKitchen value in the package's string constants, except what tests/leak_allowlist.txt names.

Each allowlist line is `<path>[:<lines>] | <reason> | <removed in>`, the path relative to src/dockitchen/ and the
lines a number or a range. A hit is allowed when its constant's lines overlap an entry's lines (no lines: the whole
file). This file scans the package source only, never itself."""
import ast
import re
from pathlib import Path

import dockitchen

SRC = Path(dockitchen.__file__).resolve().parent
ALLOWLIST = Path(__file__).resolve().parent / "leak_allowlist.txt"
VENDOR = re.compile(r"datakitchen|dkinternal|Pharma Post|writers/datakitchen|claude-opus-5-5")

# Task 3 removal list (Ruling P2): literals Task 3 moves into the workspace (legacy_kinds, audiences). Task 3 deletes
# this list. engine/branches.py's pharma names hold no literal the pattern matches, so only doc_kind.py is here.
T3_SKIP = {"doc_kind.py"}

# Not vendor values: the engine's judge model is a model id, and the canvas shows model ids by display name.
MODEL_IDS = {("engine/runner.py", "JUDGE_MODEL"), ("flow_canvas.py", "model_name")}


def allowlist(text: str | None = None) -> list[tuple[str, int | None, int | None]]:
    out = []
    for raw in (ALLOWLIST.read_text() if text is None else text).splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = [f.strip() for f in line.split("|")]
        assert len(fields) == 3 and all(fields), f"allowlist line needs <path>[:<lines>] | <reason> | <removed in>: {raw!r}"
        path, _, lines = fields[0].partition(":")
        lo = hi = None
        if lines:
            a, _, b = lines.partition("-")
            lo, hi = int(a), int(b or a)
        out.append((path, lo, hi))
    return out


def _exempt_nodes(rel: str, tree: ast.AST) -> set[int]:
    """ids of the constants under a MODEL_IDS assignment or function."""
    out: set[int] = set()
    for node in ast.walk(tree):
        name = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        elif isinstance(node, ast.FunctionDef):
            name = node.name
        if name and (rel, name) in MODEL_IDS:
            out |= {id(n) for n in ast.walk(node)}
    return out


def hits(src: Path, entries) -> list[str]:
    out = []
    for f in sorted(src.rglob("*.py")):
        rel = f.relative_to(src).as_posix()
        if rel in T3_SKIP:
            continue
        tree = ast.parse(f.read_text())
        exempt = _exempt_nodes(rel, tree)
        for n in ast.walk(tree):
            if not (isinstance(n, ast.Constant) and isinstance(n.value, str) and VENDOR.search(n.value)):
                continue
            if id(n) in exempt:
                continue
            if any(p == rel and (lo is None or (n.lineno <= hi and n.end_lineno >= lo)) for p, lo, hi in entries):
                continue
            out.append(f"{rel}:{n.lineno}: {n.value[:80]!r}")
    return out


def test_no_vendor_literals():
    found = hits(SRC, allowlist())
    assert not found, "vendor values in the package (move them to the workspace file, or allowlist them):\n" + \
        "\n".join(found)


def test_scan_catches_a_planted_literal(tmp_path):
    """The scan is not vacuous: a vendor string in a constant is found, an allowlisted one is not, a comment is not."""
    (tmp_path / "a.py").write_text('# datakitchen in a comment\nX = "writers/datakitchen-x"\n')
    (tmp_path / "b.py").write_text('def f():\n    """About claude-opus-5-5."""\n')
    assert hits(tmp_path, []) == ["a.py:2: 'writers/datakitchen-x'", "b.py:2: 'About claude-opus-5-5.'"]
    assert hits(tmp_path, allowlist("a.py | test | never\nb.py:1-2 | test | never\n")) == []
    assert hits(tmp_path, allowlist("b.py:3 | test | never\n")) == ["a.py:2: 'writers/datakitchen-x'",
                                                                     "b.py:2: 'About claude-opus-5-5.'"]


def test_allowlist_entries_exist():
    """A stale entry fails: its file is gone, or its lines run past the end of the file."""
    stale = []
    for path, lo, hi in allowlist():
        f = SRC / path
        if not f.is_file():
            stale.append(f"{path}: no such file")
        elif hi is not None and (lo > hi or hi > len(f.read_text().splitlines())):
            stale.append(f"{path}:{lo}-{hi}: past the end of the file")
    assert not stale, "stale entries in leak_allowlist.txt:\n" + "\n".join(stale)
