"""Every `dockitchen` this process starts with the workspace as its current folder imports the installed package, never
a `yaml.py`, `sitecustomize.py` or `dockitchen/` planted in the workspace (`python -m` would put the current folder first
on sys.path; so would an empty, `.` or relative PYTHONPATH entry)."""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

from dockitchen import portable, publish_queue

SRC = Path(__file__).resolve().parents[1] / "src" / "dockitchen"


CANARIES = ("yaml", "sitecustomize", "json", "re", "argparse")


def plant(root: Path) -> list[Path]:
    """Canary modules (yaml, sitecustomize, json, re, argparse) and a `dockitchen/__init__.py` in `root`: importing
    any writes its marker file. The markers."""
    root.mkdir(parents=True, exist_ok=True)
    marks = []
    for name in CANARIES:
        m = root / f"CANARY-{name}"
        (root / f"{name}.py").write_text(f"open({str(m)!r}, 'w').close()\nraise SystemExit('planted {name}')\n")
        marks.append(m)
    (root / "dockitchen").mkdir()
    marks.append(root / "CANARY-pkg")
    (root / "dockitchen" / "__init__.py").write_text(f"open({str(marks[-1])!r}, 'w').close()\n")
    return marks


def fired(marks: list[Path]) -> list[str]:
    return [m.name for m in marks if m.exists()]


def test_the_canary_fires_under_python_m(tmp_path):
    marks = plant(tmp_path)
    subprocess.run([sys.executable, "-m", "dockitchen", "--version"], cwd=tmp_path, capture_output=True)
    assert any(m.exists() for m in marks)


def test_dockitchen_cmd_never_imports_from_the_current_folder(tmp_path):
    marks = plant(tmp_path)
    p = subprocess.run(portable.dockitchen_cmd("--version"), cwd=tmp_path, capture_output=True, text=True)
    assert p.returncode == 0 and p.stdout.startswith("dockitchen "), p.stderr
    p = subprocess.run(portable.dockitchen_cmd(module="dockitchen.mcp_tools", fn="_stdin_main"), cwd=tmp_path,
                       input='["--version"]', capture_output=True, text=True)
    assert p.returncode == 0 and p.stdout.startswith("dockitchen "), p.stderr
    assert not fired(marks)


def pythonpaths(root: Path) -> list[str]:
    """PYTHONPATH values that name the current folder or a folder under it: `<abs>:` (what `$PYTHONPATH:/x` style
    edits leave), `.`, and a relative `sub` (where a second set of canaries lives)."""
    lib = root.parent / "lib"
    lib.mkdir(exist_ok=True)
    return [f"{lib}{os.pathsep}", f"{os.pathsep}{lib}", ".", "sub"]


def test_dockitchen_env_keeps_only_absolute_pythonpath_entries(tmp_path):
    lib = str(tmp_path)
    env = portable.dockitchen_env({"PYTHONPATH": os.pathsep.join(["", lib, ".", "sub", "x/y", lib]), "A": "1"})
    assert env == {"PYTHONPATH": os.pathsep.join([lib, lib]), "A": "1"}
    assert "PYTHONPATH" not in portable.dockitchen_env({"PYTHONPATH": f".{os.pathsep}sub"})


def test_a_relative_pythonpath_never_reaches_the_workspace(tmp_path):
    ws = tmp_path / "ws"
    marks = plant(ws) + plant(ws / "sub")
    for pp in pythonpaths(ws):
        subprocess.run(portable.dockitchen_cmd("--version"), cwd=ws, capture_output=True,
                             env={**os.environ, "PYTHONPATH": pp})
        assert fired(marks), f"the canary should fire without dockitchen_env (PYTHONPATH={pp!r})"
        for m in marks:
            m.unlink(missing_ok=True)
        p = subprocess.run(portable.dockitchen_cmd("--version"), cwd=ws, capture_output=True, text=True,
                           env=portable.dockitchen_env({**os.environ, "PYTHONPATH": pp}))
        assert p.returncode == 0 and p.stdout.startswith("dockitchen "), (pp, p.stderr)
        assert not fired(marks), pp


def test_a_job_never_imports_from_the_workspace(tmp_path, monkeypatch):
    import json_cases
    from dockitchen import jobs
    from test_jobs import wait
    f = json_cases.build(tmp_path)
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    marks = plant(f.root) + plant(f.root / "sub")
    for pp in [None, *pythonpaths(f.root)]:
        if pp is None:
            monkeypatch.delenv("PYTHONPATH", raising=False)
        else:
            monkeypatch.setenv("PYTHONPATH", pp)
        st = wait(jobs.start(f.root, "status", "alpha", [["status", "alpha"]])["job"], f.root)
        assert st["status"] == "done", (pp, st)
        assert not fired(marks), pp


def test_site_build_and_publish_queue_launch_safely(tmp_path, monkeypatch):
    from dockitchen.app import site
    (tmp_path / site.SITE).mkdir()
    seen = []
    monkeypatch.setattr(site.subprocess, "run", lambda argv, **kw: seen.append(argv) or
                        subprocess.CompletedProcess(argv, 0, "", ""))
    site.build(tmp_path, tmp_path / "out")
    assert seen and seen[0][:3] == portable.dockitchen_cmd()
    assert publish_queue.WRITER == portable.dockitchen_cmd()


def _docstrings(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


M_DOCKITCHEN = re.compile(r"(^|\s)-m\s+dockitchen\b")


def _launches(text: str) -> list[int]:
    """Lines that launch `-m dockitchen...`: a list or tuple with "-m" then "dockitchen...", or any string (plain,
    f-string part, shell command) with `-m dockitchen` in it. Docstrings and comments say it, they do not run it."""
    tree = ast.parse(text)
    docs = _docstrings(tree)
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple)):
            elts = node.elts
            for a, b in zip(elts, elts[1:]):
                if (isinstance(a, ast.Constant) and a.value == "-m" and isinstance(b, ast.Constant)
                        and isinstance(b.value, str) and b.value.startswith("dockitchen")):
                    lines.append(a.lineno)
        elif (isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs
              and M_DOCKITCHEN.search(node.value)):
            lines.append(node.lineno)
    return sorted(lines)


def test_the_launch_guard_sees_every_form():
    src = ('x = [py, "-m", "dockitchen", "y"]\n'
           'y = f"{py} -m dockitchen site build"\n'
           'z = "python -m dockitchen.mcp_tools"\n'
           'def f():\n    """Runs `python -m dockitchen`."""\n    # python -m dockitchen\n')
    assert _launches(src) == [1, 2, 3]


def test_no_python_m_dockitchen_launch():
    """Only the bundled steps' manifests run `-m` (from a fresh run folder); everything else uses dockitchen_cmd."""
    bad = []
    for f in sorted(SRC.rglob("*.py")):
        if "steps_bundled" in f.parts:
            continue
        bad += [f"{f.relative_to(SRC)}:{n}" for n in _launches(f.read_text(encoding="utf-8"))]
    assert not bad, bad
