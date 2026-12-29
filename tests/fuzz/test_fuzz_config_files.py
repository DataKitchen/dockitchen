"""Configuration files DocKitchen reads (the workspace file, a pack's dockitchen.pack.yaml, a plugin.yaml manifest, a
server's config.yaml) on any content: each is refused with the module's own error that says what is wrong, never an
unexpected exception, and never a hang."""
from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

import yaml
from hypothesis import example, given
from hypothesis import strategies as st

from dockitchen import workspace
from dockitchen.packs import manifest
from dockitchen.plugins import registry
from dockitchen.server import config as server_config

from .strategies import mapping_with, values

# YAML texts: any text, YAML-looking fragments, and real YAML dumped from arbitrary values.
YAML_PIECES = ["a: 1\n", "- x\n", "{", "}", "[", "]", ": ", "&a ", "*a ", "!!python/object:os.system ", "!!binary ",
               "? ", "|\n  x\n", ">\n", "---\n", "...\n", "%YAML 1.1\n", "\t", "  ", "#", "'", '"', "\\u0000", "\x00",
               "on: [x]\n", "~\n", "1e999\n", ".nan\n", "2026-12-29\n", "<<: *a\n"]
yaml_texts = st.one_of(
    st.text(max_size=80),
    st.lists(st.sampled_from(YAML_PIECES), max_size=20).map("".join),
    values.map(lambda v: yaml.safe_dump(v, allow_unicode=True)),
)

# Workspace keys without `org:` (a pack checkout runs git: orgpack's own tests cover it).
WS_KEYS = [k for k in workspace.KEYS if k != "org"]


def _write(folder: str, name: str, text: str) -> Path:
    p = Path(folder) / name
    p.write_text(text, encoding="utf-8", errors="surrogatepass")
    return p


# -- the workspace file ----------------------------------------------------------------------------------------------

@given(data=mapping_with(WS_KEYS))
@example(data={"publish": {1: True, "a": False}})
@example(data={"git": {"sync": ["auto"]}})
@example(data={"notify": [{True: ["publish"], "on": ["publish"], "kind": "slack", "secret": "X"}]})
@example(data={"venvs": {"py": "\x00"}})
@example(data={"docs": "~no-such-account-here"})
@example(data={"docs": "~\x00"})
def test_workspace_settings_refuse_with_workspace_error(data):
    root = Path(tempfile.gettempdir()).resolve()
    try:
        s = workspace._from_mapping(root, data)
    except workspace.WorkspaceError:
        return
    for p in (s.docs, s.state):
        assert isinstance(p, Path)


@given(text=yaml_texts)
@example(text="docs: [\n")
@example(text="docs: !!python/object/apply:os.system [echo hi]\n")
@example(text="[" * 200 + "]" * 200)
def test_workspace_file_refuses_with_workspace_error(text):
    with tempfile.TemporaryDirectory() as d:
        _write(d, workspace.FILE, text)
        try:
            workspace._load.__wrapped__(Path(d).resolve())
        except workspace.WorkspaceError:
            pass


# -- a pack's dockitchen.pack.yaml -----------------------------------------------------------------------------------

PACK_KEYS = list(manifest.schema()["properties"])


@given(text=st.one_of(yaml_texts, mapping_with(PACK_KEYS).map(lambda v: yaml.safe_dump(v, allow_unicode=True))))
@example(text="format: 1\nname: seo\nrequires: dockitchen >=0.7\n")
@example(text="format: 1\nrequires: dockitchen >=" + "9" * 5000 + ".0\n")
def test_pack_file_parse_never_raises(text):
    data, problems = manifest.parse(text, installed="0.7.3")
    assert data is None or isinstance(data, dict)
    assert isinstance(problems, list) and all(isinstance(p, str) for p in problems)
    if data is None:
        assert problems


# -- a plugin.yaml manifest ------------------------------------------------------------------------------------------

PLUGIN_KEYS = list(registry._manifest_schema()["properties"])
plugin_values = st.one_of(values, st.sampled_from(["step", "destination", "backend", ">=1,<2", "1", ">=1", "x.py"]),
                          st.lists(st.sampled_from(["python", "run.py", "", "ANTHROPIC_API_KEY"]), max_size=3))


@given(text=st.one_of(yaml_texts, mapping_with(PLUGIN_KEYS, plugin_values).map(lambda v: yaml.safe_dump(v))))
@example(text="kind: step\napi: '>=" + "9" * 5000 + "'\ncommand: [python, run.py]\n")
@example(text="kind: step\napi_version: 1\ncommand: [python, run.py]\nsecrets: [ANTHROPIC_API_KEY]\n")
@example(text="kind: destination\napi: '>=1'\nmodule: 3\n")
def test_plugin_manifest_refuses_with_plugin_error(text):
    with tempfile.TemporaryDirectory() as d:
        p = _write(d, "plugin.yaml", text)
        try:
            plugin = registry._load_manifest("fuzzed", p, "workspace")
        except registry.PluginError:
            return
    assert plugin.kind in registry.MANIFEST_KINDS


# -- a server's config.yaml ------------------------------------------------------------------------------------------

SERVER_KEYS = ["instance", "host", "bind", "port", "single_user", "public_url", "trusted_proxy", "trusted_proxies",
               "pause_retry_s", "admins", "registration_per_hour", "code_approval", "laptop", "caps", "budgets",
               "models", "signin", "ci", "publish", "notify", "plugins", "packs", "welcome"]
SUB_KEYS = ["allow", "allow_urls", "public_index", "push", "agents_live", "secrets", "allow_private_hosts",
            "site_repo", "schedule", "google_domain", "join", "backend", "roles", "steps", "max_jobs"]
server_values = st.one_of(values, mapping_with(SUB_KEYS))


@given(data=mapping_with(SERVER_KEYS, server_values))
@example(data={"models": {1: "x", "backend": "fake"}})
@example(data={"caps": [1, 2]})
@example(data={"state_dir": "~no-such-account-here"})
@example(data={"trusted_proxies": False})
@example(data={"publish": {"secrets": {"PUBLISH_X": "10.0.0.1"}, "allow_private_hosts": ["169.254.169.254/16"]}})
@example(data={"packs": {"allow_urls": ["https://user:tok@git.example.com/x"]}})
def test_server_config_refuses_with_value_error(data):
    with tempfile.TemporaryDirectory() as d:
        p = _write(d, "config.yaml", yaml.safe_dump(data, allow_unicode=True))
        try:
            cfg = server_config.load(argparse.Namespace(config=str(p)), environ={})
            server_config.validate(cfg)
        except ValueError:
            pass


@given(text=yaml_texts)
@example(text="host: [\n")
def test_server_config_text_refuses_with_value_error(text):
    with tempfile.TemporaryDirectory() as d:
        p = _write(d, "config.yaml", text)
        try:
            server_config.load(argparse.Namespace(config=str(p)), environ={})
        except ValueError:
            pass
