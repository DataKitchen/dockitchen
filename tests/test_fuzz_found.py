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
    ('workspace: "/srv/a\\0b"\n', "workspace: may not hold a NUL character"),   # as workspace._path refuses it
    ('tls_cert: "/etc/a\\0b.pem"\n', "tls_cert: may not hold a NUL character"),
    ('publish: {site_repo: "/srv/\\0site"}\n', "publish.site_repo: may not hold a NUL character"),
    ("admins: {a: 1}\n", "admins: expected a list"),                   # a mapping is refused (0.7.2 took its keys)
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
    with pytest.raises(mcp_tools.ArgError, match=r"arguments\.paragraphs: at most 200 entries, got 201"):
        mcp_tools.check(revert, {"doc": "d", "step": "s001", "paragraphs": ["p1"] * 201})
    mcp_tools.check(revert, {"doc": "d", "step": "s001", "paragraphs": ["p1"] * 200})
    with pytest.raises(mcp_tools.ArgError, match=r"arguments\.edits: at least 1 entry, got 0"):
        mcp_tools.check(mcp_tools.TOOLS["edit_many"], {"doc": "d", "version": "s001", "edits": []})
    with pytest.raises(mcp_tools.ArgError, match=r"settings\.note: must be a string"):
        mcp_tools.check(mcp_tools.TOOLS["request_publish"], {"doc": "d", "settings": {"note": None}})
    mcp_tools.check(mcp_tools.TOOLS["request_publish"], {"doc": "d", "settings": {"note": "hi"}})


@pytest.mark.parametrize("name, extra", [("request_review", {"reviewer": "bea", "to": "blog"}),
                                         ("request_publish", {})])
def test_true_false_and_number_settings_become_text(name, extra):
    """0.7.2 took `settings: {draft: false}` (live_gate.flag read its text): the schema's text-only values must not
    refuse it now. true/false and numbers become their text; a null or a list is still refused."""
    args = {"doc": "d", **extra, "settings": {"draft": False, "update": True, "weight": 3, "ratio": 0.5, "slug": "s"}}
    mcp_tools.check(mcp_tools.TOOLS[name], args)
    assert args["settings"] == {"draft": "false", "update": "true", "weight": "3", "ratio": "0.5", "slug": "s"}
    for bad in (None, ["a"], {"a": "b"}):
        with pytest.raises(mcp_tools.ArgError, match=r"settings\.note: must be a string"):
            mcp_tools.check(mcp_tools.TOOLS[name], {"doc": "d", **extra, "settings": {"note": bad}})


def test_request_publish_calls_carry_the_settings_as_text():
    args = {"doc": "d", "settings": {"draft": False}}
    mcp_tools.check(mcp_tools.TOOLS["request_publish"], args)
    assert "--set=draft=false" in mcp_tools.TOOLS["request_publish"].calls(args)[0]
    assert mcp_tools._publish_files(args) == {"note-draft": "false"}
