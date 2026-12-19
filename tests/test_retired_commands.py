"""Step 2.6 M1, Task 25: `dockitchen app` and the stdio `dockitchen mcp` are retired; `dockitchen serve --single-user`
replaces both. Each prints one line naming its replacement and exits 2, with or without its old flags, inside a
workspace or not, and its modules are gone. This is the only copy of the check (C17): Task 26 cites it."""
from __future__ import annotations

import importlib
import os
import subprocess
import sys

import pytest

from dockitchen import cli, jsonout

REPLACED = "replaced by `dockitchen serve --single-user`"


def _run(*argv: str, cwd=None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "DOCKITCHEN_WORKSPACE"}
    return subprocess.run([sys.executable, "-m", "dockitchen", *argv], cwd=cwd, env=env, capture_output=True,
                          text=True, timeout=60, stdin=subprocess.DEVNULL)


@pytest.mark.parametrize("argv", [["app"], ["app", "--no-browser", "--port", "0"], ["app", "--json"]])
def test_app_command_gone(argv, tmp_path, tmp_workspace):
    for cwd in (tmp_path, tmp_workspace()):
        p = _run(*argv, cwd=cwd)
        assert p.returncode == 2, p.stderr
        assert p.stdout == ""
        assert p.stderr.strip() == f"dockitchen app: {REPLACED}"
    for module in ("dockitchen.app.server", "dockitchen.app.security", "dockitchen.app.command"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(module)
    assert "app" not in cli.FORWARDING and "app" in jsonout.EXCLUDED


@pytest.mark.parametrize("argv", [["mcp"], ["mcp", "--json"], ["--respect-claims", "mcp"]])
def test_mcp_command_gone(argv, tmp_path):
    p = _run(*argv, cwd=tmp_path)
    assert p.returncode == 2, p.stderr
    assert p.stdout == ""
    assert p.stderr.strip() == f"dockitchen mcp: {REPLACED}"
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("dockitchen.mcp_server")
    assert "mcp" not in cli.FORWARDING and "mcp" in jsonout.EXCLUDED


def test_retired_commands_not_in_the_help():
    p = _run("--help")
    listed = {line.split()[0] for line in p.stdout.splitlines() if line.startswith("    ") and line.split()}
    assert "serve" in listed and "app" not in listed and "mcp" not in listed
