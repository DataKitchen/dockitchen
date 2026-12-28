"""The plugin registry (Step 2.2b Task 1): bundled, entry-point, pack and workspace plugins, api_version, precedence."""
import importlib.metadata
import json
import types

import pytest
import yaml

from dockitchen import cli, workspace
from dockitchen.engine import templates_lib
from dockitchen.plugins import registry
from dockitchen.plugins.registry import API_VERSION, Plugin, PluginError


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    from dockitchen import notify, publishers, steps_bundled
    from dockitchen.backends import images
    monkeypatch.setattr(steps_bundled, "register", lambda: None)      # these tests count plugins: no bundled steps
    monkeypatch.setattr(publishers, "register", lambda: None)         # ... and no bundled destinations
    monkeypatch.setattr(images, "register", lambda: None)             # ... image makers
    monkeypatch.setattr(notify, "register", lambda: None)             # ... or notifiers
    saved = dict(registry._bundled)
    registry._bundled.clear()
    registry._reset()
    workspace._load.cache_clear()
    yield
    registry._bundled.clear()
    registry._bundled.update(saved)
    registry._reset()
    workspace._load.cache_clear()


class _EP:
    def __init__(self, module, dist="acme-plugins", name="x"):
        self.name, self._module = name, module
        self.dist = types.SimpleNamespace(name=dist)

    def load(self):
        return self._module


def _entry_points(monkeypatch, *eps):
    def fake(**kw):
        assert kw.get("group") == "dockitchen.plugins"
        return list(eps)
    monkeypatch.setattr(importlib.metadata, "entry_points", fake)
    registry._reset()


def _module(kind="step", name="shout", api_version=1, **extra):
    attr = {"backend": "BACKEND", "step": "STEP", "destination": "DESTINATION"}[kind]
    return types.SimpleNamespace(KIND=kind, NAME=name, API_VERSION=api_version, **{attr: extra.get("obj", {"from": "ep"})})


def _manifest(path, **kw):
    data = {"api_version": 1, "kind": "step", "name": "shout", "command": ["shout"], **kw}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({k: v for k, v in data.items() if v is not None}))
    return path


def test_bundled_found():
    marker = object()
    registry.register_bundled("backend", "demo", marker)
    p = registry.find("backend", "demo")
    assert isinstance(p, Plugin) and (p.name, p.kind, p.api_version, p.source, p.obj) == (
        "demo", "backend", API_VERSION, "bundled", marker)
    assert API_VERSION == 1


def test_entry_point_loaded(monkeypatch):
    _entry_points(monkeypatch, _EP(_module("step", "shout", obj={"timeout": 5})))
    p = registry.find("step", "shout")
    assert p.source == "entry-point:acme-plugins" and p.obj == {"timeout": 5} and p.api_version == 1


def test_entry_points_read_once(monkeypatch):
    calls = []
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda **kw: calls.append(kw) or [])
    registry.all_plugins()
    registry.all_plugins()
    assert len(calls) == 1


def test_api_version_mismatch_refused(monkeypatch):
    _entry_points(monkeypatch, _EP(_module("step", "old", api_version=7)))
    with pytest.raises(PluginError) as e:
        registry.find("step", "old")
    msg = str(e.value)
    assert "old" in msg and "1" in msg and "7" in msg


def test_precedence_workspace_pack_entry(tmp_workspace, monkeypatch):
    _entry_points(monkeypatch, _EP(_module("step", "shout", obj={"from": "entry"})))
    assert registry.find("step", "shout").obj == {"from": "entry"}
    root = tmp_workspace(org={"name": "acme", "path": "org/acme"}).resolve()
    pack = root / "org" / "acme"
    _manifest(pack / "plugins" / "shout" / "plugin.yaml", description="pack")
    (pack / "dockitchen.org.yaml").write_text(yaml.safe_dump({"plugins": {"shout": "plugins/shout/plugin.yaml"}}))
    workspace._load.cache_clear()
    won = registry.find("step", "shout")                                     # pack beats entry point
    assert won.source == f"pack:{pack / 'plugins' / 'shout' / 'plugin.yaml'}"
    assert won.obj["description"] == "pack" and won.obj["_path"] == str(pack / "plugins" / "shout" / "plugin.yaml")
    _manifest(root / "mine" / "plugin.yaml", description="workspace")
    (root / workspace.FILE).write_text(yaml.safe_dump(
        {"org": {"name": "acme", "path": "org/acme"}, "plugins": {"shout": "mine/plugin.yaml"}}))
    workspace._load.cache_clear()
    won = registry.find("step", "shout")                                     # workspace beats pack
    assert won.source == f"workspace:{root / 'mine' / 'plugin.yaml'}" and won.obj["description"] == "workspace"
    assert [(w.source.split(":")[0], l.source.split(":")[0]) for w, l in registry.shadowed()] == [
        ("workspace", "pack"), ("workspace", "entry-point")]
    assert [p.source.split(":")[0] for p in registry.all_plugins("step")] == ["workspace"]


def test_a_builtin_wins_every_name_clash(tmp_workspace, monkeypatch):
    """0.7 P2 (the design doc): a built-in always wins a name clash. A workspace, pack or installed plugin of a
    bundled plugin's kind and name is refused with the reason, never used, and not merely shadowed."""
    registry.register_bundled("step", "shout", {"from": "bundled"})
    _entry_points(monkeypatch, _EP(_module("step", "shout", obj={"from": "entry"})))
    root = tmp_workspace(org={"name": "acme", "path": "org/acme"}).resolve()
    pack = root / "org" / "acme"
    _manifest(pack / "plugins" / "shout" / "plugin.yaml")
    (pack / "dockitchen.org.yaml").write_text(yaml.safe_dump({"plugins": {"shout": "plugins/shout/plugin.yaml"}}))
    _manifest(root / "mine" / "plugin.yaml")
    (root / workspace.FILE).write_text(yaml.safe_dump(
        {"org": {"name": "acme", "path": "org/acme"}, "plugins": {"shout": "mine/plugin.yaml"}}))
    workspace._load.cache_clear()
    assert registry.find("step", "shout").obj == {"from": "bundled"}
    assert registry.shadowed() == []
    clashes = [e for e in registry.refused() if e.name == "shout"]
    assert sorted(e.source.split(":")[0] for e in clashes) == ["entry-point", "pack", "workspace"]
    assert all(e.kind == "step" and "a built-in always wins a name clash" in e.reason for e in clashes)
    registry.register_bundled("backend", "shout", object())         # another kind's built-in clashes with nothing
    assert registry.find("step", "shout").obj == {"from": "bundled"}


def test_unknown_name_lists_known():
    registry.register_bundled("backend", "alpha", object())
    registry.register_bundled("backend", "beta", object())
    with pytest.raises(PluginError) as e:
        registry.find("backend", "gamma")
    assert "gamma" in str(e.value) and "alpha" in str(e.value) and "beta" in str(e.value)


LAPTOP_WHY = "installed; no server allowlist here, so every installed plugin runs"


def test_plugins_command_shows_source_why_and_clashes(monkeypatch, capsys):
    registry.register_bundled("step", "shout", {"from": "bundled"})
    registry.register_bundled("backend", "fake", object())
    _entry_points(monkeypatch, _EP(_module("step", "shout")), _EP(_module("step", "yell"), name="yell"))
    assert cli.main(["plugins"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert "backend fake bundled  (allowed: built in)" in out
    assert "step shout bundled  (allowed: built in)" in out
    assert f"step yell entry-point:acme-plugins  (allowed: {LAPTOP_WHY})" in out
    assert out[out.index("refused:") + 1].startswith("  step shout entry-point:acme-plugins: a built-in step named "
                                                     "shout ships with DocKitchen")
    assert "blocked:" not in out and "shadowed:" not in out
    assert cli.main(["plugins", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert {"kind": "step", "name": "yell", "source": "entry-point:acme-plugins", "api_version": 1, "api": "1",
            "allowed": True, "why": LAPTOP_WHY} in data["plugins"]
    assert [(e["name"], e["kind"], e["source"]) for e in data["refused"]] == [
        ("shout", "step", "entry-point:acme-plugins")]
    assert data["blocked"] == [] and data["shadowed"] == []


def test_manifest_schema_rejects_missing_api_version(tmp_workspace):
    root = tmp_workspace(plugins={"shout": "plugin.yaml"})
    (root / "plugin.yaml").write_text(yaml.safe_dump({"kind": "step", "name": "shout"}))
    workspace._load.cache_clear()
    registry._reset()
    with pytest.raises(PluginError) as e:
        registry.find("step", "shout")
    assert "api_version" in str(e.value) and "api (a range" in str(e.value)       # 0.7: either form, one required
    sch = json.loads((registry.SCHEMAS / "manifest.schema.json").read_text())
    assert templates_lib.check_schema({}, sch, "manifest") == ["manifest: missing kind"]
    assert templates_lib.check_schema({"api_version": 1, "kind": "step"}, sch, "manifest") == []
    assert templates_lib.check_schema({"api": ">=1,<2", "kind": "notifier"}, sch, "manifest") == []
    assert templates_lib.check_schema({"api": "one", "kind": "step"}, sch, "manifest") != []
    json.loads((registry.SCHEMAS / "findings.schema.json").read_text())


def test_refused_loser_does_not_block_winner(tmp_workspace, monkeypatch, capsys):
    root = tmp_workspace(plugins={"shout": "plugin.yaml"})
    _manifest(root / "plugin.yaml")
    _entry_points(monkeypatch, _EP(_module("step", "shout", api_version=7)))
    workspace._load.cache_clear()
    assert registry.find("step", "shout").source.startswith("workspace:")
    assert [(e.name, e.kind) for e in registry.refused()] == [("shout", "step")]
    assert cli.main(["plugins"]) == 0
    out = capsys.readouterr().out
    assert "refused:" in out and "step shout entry-point:acme-plugins" in out and "7" in out
    assert cli.main(["plugins", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["refused"][0]["source"] == "entry-point:acme-plugins"


def test_refused_only_candidate_raises_naming_reason(tmp_workspace):
    root = tmp_workspace(plugins={"shout": "plugin.yaml"})
    (root / "plugin.yaml").write_text(yaml.safe_dump({"kind": "step"}))
    workspace._load.cache_clear()
    with pytest.raises(PluginError) as e:
        registry.find("step", "shout")
    assert "api_version" in str(e.value) and "plugin.yaml" in str(e.value)


def test_entry_point_load_raising_is_isolated(monkeypatch):
    class Boom(_EP):
        def load(self):
            raise ImportError("no module named nope")
    registry.register_bundled("step", "shout", {"from": "bundled"})
    _entry_points(monkeypatch, Boom(None, name="shout"), _EP(_module("step", "other")))
    assert registry.find("step", "shout").source == "bundled"
    assert registry.find("step", "other").source.startswith("entry-point:")
    assert any("nope" in e.reason for e in registry.refused())
    registry._bundled.clear()
    with pytest.raises(PluginError, match="nope"):
        registry.find("step", "shout")


def test_entry_point_missing_kind_attribute_refused(monkeypatch):
    mod = types.SimpleNamespace(KIND="step", NAME="shout", API_VERSION=1)      # no STEP
    _entry_points(monkeypatch, _EP(mod))
    with pytest.raises(PluginError, match="STEP"):
        registry.find("step", "shout")
    assert registry.all_plugins("step") == []
    assert {p.kind for p in registry.all_plugins()} == {"backend"}     # the bundled backends are always listed (P1)


def test_refusal_of_other_kind_does_not_block(monkeypatch):
    registry.register_bundled("backend", "shout", object())
    _entry_points(monkeypatch, _EP(_module("step", "shout", api_version=7)))
    assert registry.find("backend", "shout").source == "bundled"
    with pytest.raises(PluginError, match="7"):
        registry.find("step", "shout")


@pytest.mark.trust_gate
def test_plugins_command_shows_a_publishers_map_entry_winning(tmp_workspace, capsys):
    """I5 (Review Focus 1): a `publishers:` map entry wins over a plugin at publish time (Ruling T8a); a map-only name
    is listed too. 0.7 (decision B): a map entry named like a built-in is refused, "rename it", and the built-in wins."""
    root = tmp_workspace(publishers={"file": "pub.py", "blog": "pub.py"})
    (root / "pub.py").write_text("def file(doc, text, settings):\n    pass\n\ndef blog(doc, text, settings):\n    pass\n")
    registry.register_bundled("destination", "file", object())
    registry.register_bundled("destination", "webhook", object())
    workspace._load.cache_clear()
    pub = f"publishers:{root.resolve() / 'pub.py'}"
    assert cli.main(["plugins"]) == 0
    out = capsys.readouterr().out.splitlines()
    why = "(allowed: workspace code; runs once a person approves it, as code_approval: ask says)"
    assert f"destination blog {pub}  {why}" in out
    assert "destination webhook bundled  (allowed: built in)" in out
    assert "destination file bundled  (allowed: built in)" in out
    assert not any(line.startswith(f"destination file {pub}") for line in out)
    refused = [line for line in out if line.startswith(f"  destination file {pub}: ")]
    assert refused and "rename it" in refused[0] and "built-in always wins" in refused[0]
    assert cli.main(["plugins", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert {"kind": "destination", "name": "blog", "source": pub, "api_version": API_VERSION, "api": "",
            "allowed": True, "why": why[len("(allowed: "):-1]} in data["plugins"]
    assert data["shadowed"] == []
    assert [(r["name"], r["source"]) for r in data["refused"]] == [("file", pub)]
