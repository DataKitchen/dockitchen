"""Every `dockitchen` this process starts with the workspace as its current folder imports the installed package, never
a `yaml.py` or `dockitchen/` planted in the workspace (`python -m` would put the current folder first on sys.path)."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from dockitchen import portable, publish_queue

SRC = Path(__file__).resolve().parents[1] / "src" / "dockitchen"


def plant(root: Path) -> list[Path]:
    """A canary `yaml.py` and `dockitchen/__init__.py` in `root`: importing either writes its marker file. The
    markers."""
    marks = [root / "CANARY-yaml", root / "CANARY-pkg"]
    (root / "yaml.py").write_text(f"open({str(marks[0])!r}, 'w').close()\nraise SystemExit('planted yaml')\n")
    (root / "dockitchen").mkdir()
    (root / "dockitchen" / "__init__.py").write_text(f"open({str(marks[1])!r}, 'w').close()\n")
    return marks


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
    assert not any(m.exists() for m in marks)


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
    marks = plant(f.root)
    st = wait(jobs.start(f.root, "status", "alpha", [["status", "alpha"]])["job"], f.root)
    assert st["status"] == "done", st
    assert not any(m.exists() for m in marks)


def test_site_build_and_publish_queue_launch_safely(tmp_path, monkeypatch):
    from dockitchen.app import site
    (tmp_path / site.SITE).mkdir()
    seen = []
    monkeypatch.setattr(site.subprocess, "run", lambda argv, **kw: seen.append(argv) or
                        subprocess.CompletedProcess(argv, 0, "", ""))
    site.build(tmp_path, tmp_path / "out")
    assert seen and seen[0][:3] == portable.dockitchen_cmd()
    assert publish_queue.WRITER == portable.dockitchen_cmd()


def test_no_python_m_dockitchen_launch():
    """Only the bundled steps' manifests run `-m` (from a fresh run folder); everything else uses dockitchen_cmd."""
    bad = []
    for f in sorted(SRC.rglob("*.py")):
        if "steps_bundled" in f.parts:
            continue
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"""["']-m["'],\s*["']dockitchen""", line):
                bad.append(f"{f.relative_to(SRC)}:{n}")
    assert not bad, bad
