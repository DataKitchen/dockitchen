"""The README is the repo's front page and the PyPI page: every link in it resolves, and every `dockitchen` command in
it is a real one. The install lines themselves run in CI (the `readme` job in .github/workflows/ci.yml)."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

from dockitchen import __version__

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
REPO = "https://github.com/DataKitchen/dockitchen"
RAW = "https://raw.githubusercontent.com/DataKitchen/dockitchen/main/"
SITE = "https://datakitchen.github.io/dockitchen/"
# Hosts the README may link to without a file behind them in this repo.
EXTERNAL = ("https://pypi.org/project/dockitchen/", "https://img.shields.io/", f"{REPO}/actions/workflows/",
            f"{REPO}/releases/latest/download/", f"{REPO}/discussions", f"{REPO}/issues",
            "https://api.scorecard.dev/projects/github.com/DataKitchen/dockitchen/badge",
            "https://scorecard.dev/viewer/?uri=github.com/DataKitchen/dockitchen",
            "https://www.bestpractices.dev/projects/19030")

LINKS = re.findall(r"\]\((https?://[^)\s]+)\)", README) + re.findall(r"https?://[^\s)\"`|]+", README)


def _site_page(url: str) -> Path:
    """The docs/ file the docs site serves at `url` (mkdocs' directory URLs; a folder's README.md is its index)."""
    rel = url[len(SITE):].strip("/")
    if not rel:
        return ROOT / "docs" / "README.md"
    page = ROOT / "docs" / f"{rel}.md"
    return page if page.is_file() else ROOT / "docs" / rel / "README.md"


def test_readme_has_links():
    assert any(u.startswith(SITE) for u in LINKS) and any(u.startswith(f"{REPO}/blob/") for u in LINKS)


@pytest.mark.parametrize("url", sorted(set(LINKS)))
def test_every_readme_link_resolves(url):
    url = url.rstrip(".,")
    if url.startswith(EXTERNAL) or url == f"{REPO}/" or url.startswith("https://<"):
        return
    if url.startswith(SITE):
        assert _site_page(url).is_file(), f"{url}: no docs page behind it"
    elif url.startswith((f"{REPO}/blob/main/", f"{REPO}/tree/main/")):
        assert (ROOT / url.split("/main/", 1)[1]).exists(), url
    elif url.startswith(RAW):
        assert (ROOT / url[len(RAW):]).is_file(), url
    elif re.match(rf"{re.escape(REPO)}(@v{re.escape(__version__)})?#subdirectory=", url):  # pip install from a folder
        assert (ROOT / url.split("=", 1)[1] / "pyproject.toml").is_file(), url
    else:
        pytest.fail(f"{url}: an unknown host; add it to EXTERNAL if it is meant")


def test_every_dockitchen_command_in_the_readme_exists():
    commands = set(re.findall(r"(?:^|`)dockitchen ([a-z][a-z-]*)", README, re.M))
    assert "start" in commands
    for sub in sorted(commands):
        r = subprocess.run([sys.executable, "-m", "dockitchen", sub, "--help"], capture_output=True, text=True)
        assert r.returncode == 0, (sub, r.stderr[-500:])


def test_the_readme_mcp_line_matches_the_docs():
    line = "claude mcp add --transport http dockitchen"
    assert line in README
    assert line in (ROOT / "docs" / "how-to" / "use-it-from-ai-tools.md").read_text(encoding="utf-8")
