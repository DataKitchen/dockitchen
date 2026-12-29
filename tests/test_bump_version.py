"""0.7.2: `scripts/bump_version.py OLD NEW` bumps the release's own version strings and nothing else. The 0.7.1 bump
was a blanket perl replace, which also changed a dependency pin (`pixeltable-pgserver>=0.6.0,<0.7.0`) and a sentence
("written by 0.7.0 or earlier"). Run here on a temp copy of the files it reads, never on the repo itself."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import dockitchen

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "bump_version.py"
OLD = dockitchen.__version__
NEW = "9.8.7"
COPY = ["pyproject.toml", "uv.lock", "README.md", "CHANGELOG.md", "docs", "install", "plugins", "skills",
        ".claude-plugin", "src/dockitchen/__init__.py", "src/dockitchen/data/agents/SKILL.md",
        "tests/test_package.py", "tests/test_entry_points.py"]


def _copy(tmp: Path) -> Path:
    root = tmp / "repo"
    for rel in COPY:
        src, dst = ROOT / rel, root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", ".venv", "*.egg-info"))
        else:
            shutil.copyfile(src, dst)
    return root


def _run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), "--root", str(root), *args], capture_output=True, text=True)


def _snapshot(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): p.read_bytes().decode("utf-8", "replace") for p in sorted(root.rglob("*")) if p.is_file()}


def test_bump_changes_the_release_strings_only(tmp_path):
    root = _copy(tmp_path)
    (root / "CHANGELOG.md").write_text("# Changelog\n\nIntro.\n\n## Unreleased\n\n- Fixed: a thing.\n\n"
                                       f"## {OLD} (2026-12-28)\n\n- Older.\n", encoding="utf-8")
    pyproject = root / "pyproject.toml"
    pyproject.write_text(pyproject.read_text() + f'\n# pinned: "pixeltable-pgserver>=0.6.0,<{OLD}"\n'
                         f'extra = ["somedep=={OLD}", "other~={OLD}", "third>{OLD}"]\n', encoding="utf-8")
    prose = root / "docs" / "server" / "install.md"
    prose.write_text(prose.read_text() + f"\nA unit written by {OLD} or earlier, and one from before {OLD}.\n",
                     encoding="utf-8")
    before = _snapshot(root)
    r = _run(root, OLD, NEW, "--date", "2027-01-02")
    assert r.returncode == 0, r.stderr
    after = _snapshot(root)
    changed = sorted(k for k in before if before[k] != after[k])
    for rel in changed:                                     # every changed file is printed
        assert rel in r.stdout
    must = {"pyproject.toml", "uv.lock", "src/dockitchen/__init__.py", ".claude-plugin/plugin.json",
            ".claude-plugin/marketplace.json", "install/install.sh", "install/install.ps1", "skills/dockitchen/SKILL.md",
            "src/dockitchen/data/agents/SKILL.md", "docs/server/upgrade.md", "docs/server/install.md", "README.md",
            "CHANGELOG.md", "tests/test_package.py", "tests/test_entry_points.py"}
    assert must <= set(changed), must - set(changed)
    py = after["pyproject.toml"]
    assert f'version = "{NEW}"' in py
    assert f"pixeltable-pgserver>=0.6.0,<{OLD}" in py and f"somedep=={OLD}" in py and f"other~={OLD}" in py
    assert f"third>{OLD}" in py
    assert f"written by {OLD} or earlier, and one from before {OLD}." in after["docs/server/install.md"]
    assert f"dockitchen@v{NEW}" in after["docs/server/install.md"]
    assert f"__version__ = \"{NEW}\"" in after["src/dockitchen/__init__.py"]
    assert f"This skill is version {NEW}." in after["skills/dockitchen/SKILL.md"]
    assert f"## {NEW} (2027-01-02)\n\n- Fixed: a thing." in after["CHANGELOG.md"]
    assert "## Unreleased" not in after["CHANGELOG.md"] and f"## {OLD} (2026-12-28)" in after["CHANGELOG.md"]
    # the uv.lock entry of dockitchen itself, not any other package that happens to share the version
    assert f'name = "dockitchen"\nversion = "{NEW}"' in after["uv.lock"]
    assert after["uv.lock"].count(f'"{NEW}"') == 1
    # what is left is history: "0.7.1" in prose ("since 0.7.1", "## Upgrading to 0.7.1") and the changelog's old notes
    for rel in ("pyproject.toml", "install/install.sh", ".claude-plugin/plugin.json", "src/dockitchen/__init__.py"):
        assert f'"{OLD}"' not in after[rel], rel


def test_dry_run_writes_nothing_and_says_what_it_would_change(tmp_path):
    root = _copy(tmp_path)
    before = _snapshot(root)
    r = _run(root, OLD, NEW, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert _snapshot(root) == before
    assert "pyproject.toml" in r.stdout and "dry run" in r.stdout.lower()


def test_refuses_an_old_version_that_is_not_the_current_one(tmp_path):
    root = _copy(tmp_path)
    before = _snapshot(root)
    r = _run(root, "0.0.1", NEW)
    assert r.returncode != 0 and "pyproject.toml" in r.stderr
    assert _snapshot(root) == before


def test_refuses_a_version_that_is_not_x_y_z(tmp_path):
    root = _copy(tmp_path)
    assert _run(root, OLD, "1.2").returncode != 0
