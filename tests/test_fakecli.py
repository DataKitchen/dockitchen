"""tests/fakecli.py: fake command-line programs that run on every OS; the checkout keeps every file's bytes."""
import os
import subprocess
from pathlib import Path

from dockitchen import portable
from fakecli import make_cli

ROOT = Path(__file__).resolve().parent.parent


def test_make_cli_runs_on_this_platform(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    make_cli(bindir, "hello", "import sys\nprint('hello', *sys.argv[1:])\nsys.exit(3)\n")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    p = subprocess.run([portable.exe("hello"), "a"], capture_output=True, text=True)
    assert p.returncode == 3, p.stderr
    assert p.stdout.strip() == "hello a"


def test_gitattributes_keeps_bytes():
    assert (ROOT / ".gitattributes").read_bytes().decode() == "* -text\n"
