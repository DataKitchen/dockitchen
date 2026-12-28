"""Version pins outside the code keep step with `dockitchen.__version__` (0.7 review). The release bump changes
`__version__`; these tests then fail until every pin that names it is bumped too."""
import re
import tomllib
from pathlib import Path

import dockitchen
from dockitchen import plugin_kit

ROOT = Path(__file__).resolve().parent.parent
VERSION = dockitchen.__version__
MINOR = ".".join(VERSION.split(".")[:2])
PIN = re.compile(r"@v(\d+\.\d+\.\d+)\b")


def _minor(spec: str) -> str:
    return ".".join(spec.split(".")[:2])


def test_ghost_plugin_floor_is_this_minor_version():
    data = tomllib.loads((ROOT / "plugins" / "dockitchen-ghost" / "pyproject.toml").read_text())
    floors = [d.split(">=", 1)[1].strip() for d in data["project"]["dependencies"]
              if re.match(r"dockitchen\s*>=", d)]
    assert floors, "dockitchen-ghost names no dockitchen>= floor"
    assert all(_minor(f) == MINOR for f in floors), (floors, VERSION)


def test_every_release_pin_in_the_docs_is_this_version():
    pages = [ROOT / "README.md", *sorted((ROOT / "docs").rglob("*.md"))]
    stale = [f"{p.relative_to(ROOT)}:{n}: @v{m.group(1)}"
             for p in pages if p.is_file()
             for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
             for m in PIN.finditer(line) if m.group(1) != VERSION]
    assert not stale, f"pins that are not @v{VERSION}: {stale}"


def test_install_page_pins_this_version():
    text = (ROOT / "docs" / "server" / "install.md").read_text(encoding="utf-8")
    assert f"dockitchen@v{VERSION}" in text


def test_plugin_kit_floor_is_this_minor_version():
    assert plugin_kit.fields("destination", "wiki-pins")["dockitchen_floor"] == MINOR
    toml = tomllib.loads(plugin_kit.files("destination", "wiki-pins")["pyproject.toml"])
    assert f"dockitchen>={MINOR}" in toml["project"]["dependencies"]
