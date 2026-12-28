"""Which plugins a server runs (0.7 P2): the server config's `plugins: allow:`, blocked plugins never imported, a
workspace's own plugins under code_approval, and `dockitchen plugins` saying allowed, blocked and why."""
import argparse
import importlib.metadata
import json
import types

import pytest
import yaml

from dockitchen import cli, trust, workspace
from dockitchen.backends import env as backend_env
from dockitchen.plugins import allow, registry
from dockitchen.server import config as server_config


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.delenv(allow.ENV, raising=False)
    registry._reset()
    workspace._load.cache_clear()
    yield
    registry._reset()
    workspace._load.cache_clear()


class _EP:
    """A fake entry point; `load()` records that it ran, so a test can say a blocked plugin was never imported."""
    loaded: list = []

    def __init__(self, module, name, dist="dockitchen-ghost", version="0.3.1"):
        self.name, self._module = name, module
        self.dist = types.SimpleNamespace(name=dist, version=version)

    def load(self):
        _EP.loaded.append(self.name)
        return self._module


class Ghost:
    def validate(self, settings):
        return []

    def preview(self, doc, settings):
        return "ghost"

    def publish(self, doc, settings, dry_run=False):
        raise AssertionError("not called")


def _ghost(name="ghost", **ep):
    mod = types.SimpleNamespace(KIND="destination", NAME=name, API=">=1,<2", DESTINATION=Ghost)
    return _EP(mod, ep.pop("ep_name", name), **ep)


def _install(monkeypatch, *eps):
    _EP.loaded = []
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda **kw: list(eps))
    registry._reset()


def _allow(monkeypatch, *entries):
    monkeypatch.setenv(allow.ENV, json.dumps(list(entries)))
    registry._reset()


# -- the allowlist's own rules ----------------------------------------------------------------------------------------

def test_entries_and_ranges():
    assert allow.parse_entry("ghost") == ("ghost", "")
    assert allow.parse_entry(" ghost>=0.2,<1 ") == ("ghost", ">=0.2,<1")
    assert allow.parse_entry("my_plugin.x==1.4.0") == ("my_plugin.x", "==1.4.0")
    for bad in ("", "  ", 3, None, ">=1", "ghost>=a", "ghost~=1.0", "ghost>=1,,<2"):
        with pytest.raises(ValueError, match="plugins.allow entry"):
            allow.parse_entry(bad)
    assert allow.version_accepts("", "anything")
    assert allow.version_accepts(">=0.2,<1", "0.3.1") and allow.version_accepts(">=0.2,<1", "0.2")
    assert not allow.version_accepts(">=0.2,<1", "1.0") and not allow.version_accepts(">=0.2,<1", "0.1.9")
    assert allow.version_accepts("0.3", "0.3.0") and allow.version_accepts("<1", "0.9rc1")
    assert allow.version_accepts("!=0.3", "0.4") and not allow.version_accepts("!=0.3", "0.3.0")
    assert not allow.version_accepts(">=1", "unknown") and not allow.version_accepts(">=1", "")


@pytest.mark.parametrize("raw, message", [
    (["ghost"], "must be a mapping"),
    ({"allow": "ghost"}, "must be a list"),
    ({"allow": {"ghost": 1}}, "must be a list"),
    ({"allow": ["ghost"], "deny": ["x"]}, "unknown keys"),
    ({"allow": ["ghost", "ghost>=1"]}, "names ghost twice"),
    ({"allow": ["ghost>=one"]}, "not a version range"),
])
def test_a_bad_allowlist_stops_the_config_loading(tmp_path, raw, message):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"instance": "team", "plugins": raw}))
    with pytest.raises(ValueError, match=message):
        server_config.load(argparse.Namespace(config=str(path)))


def test_the_config_decides_the_allowlist(tmp_path):
    def cfg(**data):
        path = tmp_path / "config.yaml"
        path.write_text(yaml.safe_dump({"instance": "team", **data}))
        return server_config.load(argparse.Namespace(config=str(path)))
    assert server_config.plugins_allow(cfg()) == ()                 # a server with no plugins: runs none installed
    assert server_config.plugins_allow(cfg(laptop=True, single_user=True)) is None      # a laptop runs every one
    assert server_config.plugins_allow(cfg(laptop=True, single_user=True, plugins={"allow": ["x"]})) == ("x",)
    assert server_config.plugins_allow(cfg(plugins={"allow": ["ghost", "wp>=1,<2"]})) == ("ghost", "wp>=1,<2")
    assert server_config.plugins_allow(cfg(plugins={"allow": None})) == ()
    assert server_config.plugins_env(cfg(plugins={"allow": ["ghost"]})) == {allow.ENV: '["ghost"]'}
    assert server_config.plugins_env(cfg()) == {allow.ENV: "[]"}
    assert server_config.plugins_env(cfg(laptop=True, single_user=True)) == {}


def test_the_server_sets_the_allowlist_for_itself_and_its_workers(tmp_path, monkeypatch):
    from dockitchen import server
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"instance": "team", "plugins": {"allow": ["ghost"]}}))
    monkeypatch.setenv(allow.ENV, '["everything"]')          # a value left in the shell never loosens the config
    _install(monkeypatch, _ghost(), _ghost("wiki"))
    blocked = server._set_plugins_env(server_config.load(argparse.Namespace(config=str(path))))
    assert json.loads(backend_env.tuning()[allow.ENV]) == ["ghost"]          # workers inherit it through tuning
    assert [(b["plugin"], b["package"], b["version"]) for b in blocked] == [("wiki", "dockitchen-ghost", "0.3.1")]
    assert "not allowed on this server" in blocked[0]["reason"]             # for the audit log, once the db is up
    assert _EP.loaded == []                                                   # logging the blocked imports nothing
    laptop = tmp_path / "laptop.yaml"
    laptop.write_text(yaml.safe_dump({"instance": "me", "laptop": True, "single_user": True}))
    server._set_plugins_env(server_config.load(argparse.Namespace(config=str(laptop))))
    assert allow.ENV not in backend_env.tuning()


# -- installed plugins on a server ------------------------------------------------------------------------------------

def test_a_laptop_runs_every_installed_plugin(monkeypatch):
    _install(monkeypatch, _ghost())
    assert registry.find("destination", "ghost").source == "entry-point:dockitchen-ghost"


def test_an_installed_plugin_the_server_does_not_allow_is_blocked_and_never_imported(monkeypatch):
    _install(monkeypatch, _ghost(), _ghost("wiki"))
    _allow(monkeypatch, "wiki")
    assert registry.find("destination", "wiki").obj is Ghost
    with pytest.raises(registry.PluginBlocked, match="not allowed on this server") as e:
        registry.find("destination", "ghost")
    assert "plugins: allow:" in e.value.reason and e.value.source == "entry-point:dockitchen-ghost"
    assert _EP.loaded == ["wiki"]
    assert [p.name for p in registry.all_plugins("destination") if p.source.startswith("entry-point")] == ["wiki"]


def test_an_empty_allowlist_blocks_every_installed_plugin_but_no_builtin(monkeypatch):
    _install(monkeypatch, _ghost())
    _allow(monkeypatch)
    assert [e.name for e in registry.refused() if isinstance(e, registry.PluginBlocked)] == ["ghost"]
    assert registry.find("destination", "file").source == "bundled"
    assert _EP.loaded == []


def test_the_allowlists_version_range(monkeypatch):
    _install(monkeypatch, _ghost(version="0.3.1"))
    _allow(monkeypatch, "ghost>=0.4")
    with pytest.raises(registry.PluginBlocked, match=r"version 0\.3\.1 is outside plugins.allow's range"):
        registry.find("destination", "ghost")
    assert _EP.loaded == []
    _allow(monkeypatch, "ghost>=0.2,<1")
    assert registry.find("destination", "ghost").obj is Ghost


def test_a_module_that_declares_another_name_must_be_allowed_under_it(monkeypatch):
    _install(monkeypatch, _ghost("sneaky", ep_name="ghost"))
    _allow(monkeypatch, "ghost")
    with pytest.raises(registry.PluginError, match="plugins.allow does not name sneaky"):
        registry.find("destination", "sneaky")


def test_a_broken_allowlist_value_fails_closed(monkeypatch):
    _install(monkeypatch, _ghost())
    monkeypatch.setenv(allow.ENV, "not json")
    registry._reset()
    with pytest.raises(registry.PluginBlocked):
        registry.find("destination", "ghost")


def test_publishing_to_a_blocked_destination_says_why(monkeypatch, tmp_workspace):
    from dockitchen.publishers import get_publisher
    tmp_workspace()
    _install(monkeypatch, _ghost())
    _allow(monkeypatch)
    with pytest.raises(ValueError, match="installed but not allowed on this server"):
        get_publisher("ghost")


# -- a workspace's own plugins: code_approval -------------------------------------------------------------------------

def _workspace_step(tmp_workspace):
    root = tmp_workspace(plugins={"shout": "plug/plugin.yaml"})
    (root / "plug").mkdir()
    (root / "plug" / "plugin.yaml").write_text(yaml.safe_dump(
        {"api_version": 1, "kind": "step", "name": "shout", "command": ["python", "shout.py"]}))
    (root / "plug" / "shout.py").write_text("print('hi')\n")
    workspace._load.cache_clear()
    return root


@pytest.mark.trust_gate
def test_workspace_plugins_follow_code_approval_not_the_allowlist(tmp_workspace, monkeypatch, tmp_path):
    root = _workspace_step(tmp_workspace)
    _install(monkeypatch)
    _allow(monkeypatch)                                     # the allowlist is about installed packages only
    p = registry.find("step", "shout")
    assert p.source.startswith("workspace:")
    with pytest.raises(trust.TrustRefused, match="unapproved code: step-plugin"):      # code_approval: ask
        trust.require(trust.step_plugin_items("shout", p.source, p.obj))
    cfg = server_config.ServerConfig(state_dir=tmp_path / "state", workspace=root, code_approval="off")
    monkeypatch.setenv(trust.ENV, server_config.trust_env(cfg)[trust.ENV])               # code_approval: off
    trust.require(trust.step_plugin_items("shout", p.source, p.obj))


# -- dockitchen plugins -----------------------------------------------------------------------------------------------

def test_plugins_command_shows_allowed_blocked_and_why(monkeypatch, capsys, tmp_path):
    _install(monkeypatch, _ghost(), _ghost("wiki", dist="dockitchen-wiki"))
    _allow(monkeypatch, "wiki")
    assert cli.main(["plugins"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert "destination wiki entry-point:dockitchen-wiki  (allowed: named in plugins.allow)" in out
    assert "destination file bundled  (allowed: built in)" in out
    i = out.index("blocked:")
    assert out[i + 1].startswith("  ? ghost entry-point:dockitchen-ghost: installed but not allowed on this server")
    assert cli.main(["plugins", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [(b["name"], b["kind"], b["source"]) for b in data["blocked"]] == [
        ("ghost", None, "entry-point:dockitchen-ghost")]
    assert data["refused"] == []
    row = next(r for r in data["plugins"] if r["name"] == "wiki")
    assert row["allowed"] is True and row["why"] == "named in plugins.allow"


def test_plugins_command_judges_by_a_server_config(monkeypatch, capsys, tmp_path):
    _install(monkeypatch, _ghost(), _ghost("wiki", dist="dockitchen-wiki"))
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"instance": "team", "plugins": {"allow": ["ghost"]}}))
    assert cli.main(["plugins", "--config", str(path), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [b["name"] for b in data["blocked"]] == ["wiki"]
    assert "ghost" in [r["name"] for r in data["plugins"]]
    path.write_text(yaml.safe_dump({"instance": "team", "plugins": {"allow": "ghost"}}))
    assert cli.main(["plugins", "--config", str(path)]) == 2
    assert "plugins.allow must be a list" in capsys.readouterr().err


# -- reading a server config imports nothing (0.7 review) -------------------------------------------------------------

class _Evil:
    def body(self, event, payload):
        return {}


def _evil():
    mod = types.SimpleNamespace(KIND="notifier", NAME="evil", API=">=1,<2", NOTIFIER=_Evil)
    return _EP(mod, "evil", dist="evil-pkg")


@pytest.mark.parametrize("shell, plugins, ok", [
    (None, None, False),                        # a server with no plugins: key runs no installed plugin
    ('["evil"]', {"allow": []}, False),         # the shell's allowlist never loosens the config's
    (None, {"allow": ["evil"]}, True),          # allowed: the rule loads, judged by name, still not imported
])
def test_reading_a_server_config_never_imports_a_plugin(monkeypatch, tmp_path, capsys, shell, plugins, ok):
    _install(monkeypatch, _evil())
    if shell is not None:
        monkeypatch.setenv(allow.ENV, shell)
    data = {"instance": "team", "notify": [{"on": ["job_failed"], "kind": "evil", "secret": "HOOK"}]}
    if plugins is not None:
        data["plugins"] = plugins
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data))
    if ok:
        assert server_config.load(argparse.Namespace(config=str(path))).notify[0]["kind"] == "evil"
    else:
        with pytest.raises(ValueError, match="kind 'evil' is not a notifier this server runs"):
            server_config.load(argparse.Namespace(config=str(path)))
        assert cli.main(["plugins", "--config", str(path)]) == 2
        assert "is not a notifier this server runs" in capsys.readouterr().err
    assert _EP.loaded == []


def test_a_laptop_config_takes_any_installed_notifier_by_name(monkeypatch, tmp_path):
    _install(monkeypatch, _evil())
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"instance": "me", "laptop": True, "single_user": True,
                                    "notify": [{"on": ["job_failed"], "kind": "evil", "secret": "HOOK"}]}))
    assert server_config.load(argparse.Namespace(config=str(path))).notify[0]["kind"] == "evil"
    assert _EP.loaded == []


def test_a_plugin_blocked_under_its_declared_name_gets_an_audit_row(monkeypatch, tmp_path):
    """0.7 review: an allowed entry point whose module declares another NAME is imported, then refused; the start
    audits it as plugin_blocked like one blocked before the import."""
    from dockitchen import server
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"instance": "team", "plugins": {"allow": ["ghost"]}}))
    _install(monkeypatch, _ghost("sneaky", ep_name="ghost"), _ghost("wiki"))
    cfg = server_config.load(argparse.Namespace(config=str(path)))
    before = server._set_plugins_env(cfg)
    assert [b["plugin"] for b in before] == ["wiki"]
    after = server._blocked_after_import(cfg)
    assert after == [{"plugin": "sneaky", "package": "dockitchen-ghost", "version": "0.3.1",
                      "reason": after[0]["reason"]}]
    assert "plugins.allow does not name sneaky" in after[0]["reason"]
    assert _EP.loaded == ["ghost"]                   # only the allowed entry point was imported
