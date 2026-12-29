"""Regression tests for what the property-based tests in tests/fuzz found (0.7.3): each input was refused with an
unexpected exception (a traceback) or let through, where the module's own error should have refused it."""
from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

import pytest

from dockitchen import claims, comments, mcp_tools, plugin_kit, workspace
from dockitchen.engine import branches
from dockitchen.engine.cli import BadInput
from dockitchen.packs import manifest
from dockitchen.plugins import registry
from dockitchen.server import config as server_config

HUGE = "9" * 5000           # int() refuses a number of more than 4300 digits with ValueError


# -- names with a trailing newline (`$` in a Python pattern matches before one) --------------------------------------

def test_a_name_with_a_trailing_newline_is_refused():
    with pytest.raises(BadInput):
        claims._check_doc("my-doc\n")
    with pytest.raises(BadInput):
        comments._check_id("c20261229-101500-chris\n")
    with pytest.raises(plugin_kit.KitError):
        plugin_kit.check_name("wiki\n")
    assert not branches.NAME_RE.match("short\n")
    assert not comments.TARGET_RE.match("p3\n") and not comments.DUE_RE.match("2026-12-29\n")
    claims._check_doc("my-doc")
    comments._check_id("c20261229-101500-chris")
    plugin_kit.check_name("wiki")


# -- the workspace file ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("data", [
    {"publish": {1: True, "a": False}},           # keys of mixed types: sorting them raised TypeError
    {"docs": "~no-such-account-here"},            # expanduser raised RuntimeError
    {"docs": "~\x00"},                            # expanduser raised ValueError (embedded null byte)
    {"state": "a\x00b"},
])
def test_workspace_file_refuses_with_workspace_error(data):
    with pytest.raises(workspace.WorkspaceError):
        workspace._from_mapping(Path(tempfile.gettempdir()).resolve(), data)


# -- a pack's file and a plugin manifest -----------------------------------------------------------------------------

def test_pack_requires_with_a_huge_number_is_a_problem_not_a_crash():
    data, problems = manifest.parse(f"format: 1\nrequires: dockitchen >={HUGE}.0\n", installed="0.7.3")
    assert any("write it as dockitchen >=X.Y" in p for p in problems)


def test_plugin_api_with_a_huge_number_is_refused(tmp_path):
    p = tmp_path / "plugin.yaml"
    p.write_text(f"kind: step\napi: '>={HUGE}'\ncommand: [python, run.py]\n")
    with pytest.raises(registry.PluginError, match="not a version range"):
        registry._load_manifest("big", p, "workspace")


# -- a server's config.yaml ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, says", [
    ("caps: [1, 2]\n", "invalid configuration value"),                 # AttributeError
    ("models: {1: x, backend: fake}\n", "models: unknown keys"),       # TypeError (sorting the keys)
    ("signin: {0: x, join: true}\n", "signin: unknown keys"),
    ("trusted_proxies: false\n", "trusted_proxies: expected a list"),   # TypeError (iterating a bool)
    ("state_dir: ~no-such-account-here\n", "no home folder"),          # RuntimeError
    ("host: [\n", "not valid YAML"),                                    # yaml's own error, not a ValueError
])
def test_server_config_refuses_with_value_error(tmp_path, text, says):
    p = tmp_path / "config.yaml"
    p.write_text(text)
    with pytest.raises(ValueError, match=says):
        server_config.load(argparse.Namespace(config=str(p)), environ={})


# -- MCP arguments: the schema's minItems, maxItems and additionalProperties are enforced ----------------------------

def test_mcp_check_enforces_item_counts_and_value_types():
    revert = mcp_tools.TOOLS["revert"]
    with pytest.raises(mcp_tools.ArgError, match="0-200 entries, got 201"):
        mcp_tools.check(revert, {"doc": "d", "step": "s001", "paragraphs": ["p1"] * 201})
    mcp_tools.check(revert, {"doc": "d", "step": "s001", "paragraphs": ["p1"] * 200})
    with pytest.raises(mcp_tools.ArgError, match="1-50 entries, got 0"):
        mcp_tools.check(mcp_tools.TOOLS["edit_many"], {"doc": "d", "version": "s001", "edits": []})
    with pytest.raises(mcp_tools.ArgError, match=r"settings\.note: must be a string"):
        mcp_tools.check(mcp_tools.TOOLS["request_publish"], {"doc": "d", "settings": {"note": None}})
    mcp_tools.check(mcp_tools.TOOLS["request_publish"], {"doc": "d", "settings": {"note": "hi"}})
