import importlib.metadata
import subprocess
import sys
from pathlib import Path

import dockitchen
from dockitchen.cli import TAGLINE

ROOT = Path(__file__).resolve().parent.parent


def test_version():
    assert dockitchen.__version__ == "0.0.1" == importlib.metadata.version("dockitchen")


def test_help_first_line():
    out = subprocess.run(["dockitchen", "--help"], capture_output=True, text=True, check=True).stdout
    lines = [ln for ln in out.splitlines() if ln.strip() and not ln.startswith("usage:") and not ln.startswith("  ")]
    assert TAGLINE == "DocKitchen: Repeatable content, made by your team with AI."
    assert lines[0] == TAGLINE


def test_python_m():
    assert subprocess.run([sys.executable, "-m", "dockitchen", "--help"], capture_output=True).returncode == 0


def test_version_flag():
    out = subprocess.run(["dockitchen", "--version"], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "dockitchen 0.0.1"


def test_license():
    text = (ROOT / "LICENSE").read_text()
    assert text.lstrip().startswith("Apache License")
    assert "Version 2.0, January 2004" in text
