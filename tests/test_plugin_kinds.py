"""0.7 P1: one model for every kind. Image makers and notifiers are plugin kinds in the same registry, entry-point
group and manifest schema; a plugin declares the plugin API versions it supports as a range (`api`), and the older
`api_version: 1` still loads."""
import importlib.metadata
import json
import types
from pathlib import Path

import pytest
import yaml

from dockitchen import cli, notify, workspace
from dockitchen.backends import images
from dockitchen.plugins import registry
from dockitchen.plugins.registry import API_VERSION, PluginError
from dockitchen.testing import contract


@pytest.fixture(autouse=True)
def _fresh():
    registry._reset()
    workspace._load.cache_clear()
    yield
    registry._reset()
    workspace._load.cache_clear()


class _EP:
    def __init__(self, module, dist="acme-plugins", name="x"):
        self.name, self._module = name, module
        self.dist = types.SimpleNamespace(name=dist)

    def load(self):
        return self._module


def _entry_points(monkeypatch, *eps):
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda **kw: list(eps))
    registry._reset()


def _module(kind, name, obj, **versions):
    versions = versions or {"API_VERSION": 1}
    return types.SimpleNamespace(KIND=kind, NAME=name, **versions, **{registry.ATTR[kind]: obj})


class Shout:
    name = "shout"

    def body(self, event, payload):
        return {"message": payload["text"].upper(), "event": event}


class Painter:
    def generate(self, prompt, start_image, out_path):
        Path(out_path).write_bytes(b"\x89PNG\r\n\x1a\n")
        return images.ImageResult(Path(out_path), {"prompt": prompt[:10]})


# -- the API range ------------------------------------------------------------------------------------------------

def test_one_constant():
    from dockitchen import step_api
    from dockitchen.engine import step_host  # noqa: F401 - it reads the registry's
    assert registry.API_VERSION == step_api.API_VERSION == API_VERSION == 1


@pytest.mark.parametrize("text,ok", [(">=1,<2", True), ("1", True), ("==1", True), (">=1", True), ("<2", True),
                                     (">=2,<3", False), ("!=1", False), ("<1", False), (" >= 1 , < 2 ", True)])
def test_api_accepts(text, ok):
    assert registry.api_problem(text) is None
    assert registry.api_accepts(text) is ok


@pytest.mark.parametrize("text", ["", "one", ">=1.0", "~=1", ">=1,,<2", "=>1", 1])
def test_api_problem(text):
    assert registry.api_problem(text)


def test_entry_point_with_an_api_range_loads(monkeypatch):
    _entry_points(monkeypatch, _EP(_module("notifier", "shout", Shout, API=">=1,<2")))
    p = registry.find("notifier", "shout")
    assert (p.api, p.api_version, p.obj) == (">=1,<2", API_VERSION, Shout)


def test_entry_point_outside_its_range_refused_naming_both_versions(monkeypatch):
    _entry_points(monkeypatch, _EP(_module("notifier", "future", Shout, API=">=2,<3")))
    with pytest.raises(PluginError) as e:
        registry.find("notifier", "future")
    assert str(e.value) == ("plugin 'future': it supports plugin API >=2,<3; this dockitchen runs plugin API "
                            f"{API_VERSION}")
    assert [(r.name, r.kind, r.source) for r in registry.refused()] == [("future", "notifier", "entry-point:acme-plugins")]


def test_entry_point_with_a_bad_range_or_none_refused(monkeypatch):
    _entry_points(monkeypatch, _EP(_module("notifier", "typo", Shout, API="one")),
                  _EP(types.SimpleNamespace(KIND="notifier", NAME="bare", NOTIFIER=Shout)))
    with pytest.raises(PluginError, match="not a version range"):
        registry.find("notifier", "typo")
    with pytest.raises(PluginError, match="declares no plugin API version"):
        registry.find("notifier", "bare")


def test_api_and_api_version_both_must_hold(monkeypatch):
    _entry_points(monkeypatch, _EP(_module("notifier", "both", Shout, API=">=1", API_VERSION=2)))
    with pytest.raises(PluginError, match="api_version 2"):
        registry.find("notifier", "both")


def _ws_manifest(tmp_workspace, data: dict):
    root = tmp_workspace(plugins={"shout": "plugin.yaml"})
    (root / "plugin.yaml").write_text(yaml.safe_dump(data))
    workspace._load.cache_clear()
    return root


def test_manifest_with_an_api_range(tmp_workspace):
    _ws_manifest(tmp_workspace, {"api": ">=1,<2", "kind": "step", "command": ["shout"]})
    assert registry.find("step", "shout").api == ">=1,<2"


def test_manifest_outside_its_range_refused(tmp_workspace):
    _ws_manifest(tmp_workspace, {"api": ">=2", "kind": "step", "command": ["shout"]})
    with pytest.raises(PluginError) as e:
        registry.find("step", "shout")
    assert "plugin.yaml" in str(e.value) and ">=2" in str(e.value) and f"plugin API {API_VERSION}" in str(e.value)


def test_manifest_with_api_version_1_still_loads(tmp_workspace):
    _ws_manifest(tmp_workspace, {"api_version": 1, "kind": "step", "command": ["shout"]})
    assert registry.find("step", "shout").api == "1"


@pytest.mark.parametrize("kind", ["notifier", "image_maker", "backend"])
def test_code_kinds_never_come_as_a_workspace_manifest(tmp_workspace, kind):
    _ws_manifest(tmp_workspace, {"api_version": 1, "kind": kind, "module": "x.py"})
    with pytest.raises(PluginError, match="only as an installed package"):
        registry.find(kind, "shout")


# -- the five kinds -----------------------------------------------------------------------------------------------

def test_five_kinds_and_their_bundled_plugins():
    assert registry.KINDS == ("backend", "step", "destination", "image_maker", "notifier")
    assert registry.find("image_maker", "none").source == "bundled"
    assert {p.name for p in registry.all_plugins("notifier")} >= {"slack", "webhook"}


def test_plugins_command_lists_every_kind(monkeypatch, capsys):
    _entry_points(monkeypatch, _EP(_module("image_maker", "painter", Painter, API=">=1,<2")))
    assert cli.main(["plugins"]) == 0
    out = capsys.readouterr().out.splitlines()
    for line in ("image_maker none bundled  (allowed: built in)",
                 "image_maker painter entry-point:acme-plugins  (allowed: installed; no server allowlist here, so "
                 "every installed plugin runs)",
                 "notifier slack bundled  (allowed: built in)", "notifier webhook bundled  (allowed: built in)"):
        assert line in out
    assert cli.main(["plugins", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)["plugins"]
    assert {r["kind"] for r in rows} == set(registry.KINDS)
    assert {"kind": "image_maker", "name": "painter", "source": "entry-point:acme-plugins", "api_version": 1,
            "api": ">=1,<2", "allowed": True,
            "why": "installed; no server allowlist here, so every installed plugin runs"} in rows


# -- image makers -------------------------------------------------------------------------------------------------

def test_image_maker_entry_point_is_used(monkeypatch, tmp_path):
    _entry_points(monkeypatch, _EP(_module("image_maker", "painter", Painter)))
    res = images.get_image_backend("painter").generate("a cat", None, tmp_path / "a.png")
    assert res.path.is_file() and res.record == {"prompt": "a cat"}


def test_bundled_none_still_refuses_and_unknown_is_a_value_error():
    with pytest.raises(images.NoImageBackend):
        images.get_image_backend("none").generate("x", None, Path("x.png"))
    with pytest.raises(ValueError, match="unknown image backend: 'nope'"):
        images.get_image_backend("nope")


# -- notifiers ----------------------------------------------------------------------------------------------------

def _sent(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "_post", lambda url, body: sent.append((url, body)))
    monkeypatch.setenv("HOOK", "https://hooks.example.com/abc")
    return sent


def test_slack_and_webhook_bodies_unchanged(monkeypatch):
    sent = _sent(monkeypatch)
    rules = notify.rules_from([{"on": ["publish"], "kind": "slack", "secret": "HOOK"},
                               {"on": ["publish"], "kind": "webhook", "secret": "HOOK"}])
    p = notify.payload("publish", "alpha", "s002", "ann", publish={"target": "file", "path": "<a>"})
    assert notify.send_to(rules, "publish", p) == []
    assert sent[0][1] == {"text": "DocKitchen: published alpha (s002) to file: &lt;a&gt;"}
    assert sent[1][1] == {**p, "text": p["text"]}


def test_installed_notifier_is_a_rule_kind(monkeypatch):
    _entry_points(monkeypatch, _EP(_module("notifier", "shout", Shout)))
    sent = _sent(monkeypatch)
    rules = notify.rules_from([{"on": ["publish"], "kind": "shout", "secret": "HOOK"}])
    p = notify.payload("publish", "alpha", "s002", "ann", publish={"target": "file"})
    assert notify.send_to(rules, "publish", p) == []
    assert sent == [("https://hooks.example.com/abc", {"message": p["text"].upper(), "event": "publish"})]


def test_an_unknown_rule_kind_loads_and_is_reported_per_rule(monkeypatch, tmp_workspace, capsys):
    """0.7 review: an unknown notifier kind no longer breaks the whole workspace. Any well-formed name loads; sending
    warns for that rule, and `doctor` and `dockitchen plugins` name it. A malformed kind is still refused."""
    _entry_points(monkeypatch, _EP(_module("notifier", "shout", Shout)))
    tmp_workspace(notify=[{"on": ["publish"], "kind": "teams", "secret": "HOOK"},
                          {"on": ["publish"], "kind": "slack", "secret": "HOOK"}])
    s = workspace.settings()
    assert [r.kind for r in s.notify] == ["teams", "slack"]
    sent = _sent(monkeypatch)
    out = notify.send("publish", notify.payload("publish", "alpha", "s002", "ann", publish={"target": "file"}))
    assert len(sent) == 1 and len(out) == 1 and out[0].startswith("notification teams (secret HOOK) failed: no notifier")
    assert notify.rule_problems(s.notify) == [
        "notify entry 1 in the workspace file (secret HOOK): no notifier teams: no notifier plugin of that name; "
        "known: shout, slack, webhook; its notifications are not sent"]
    capsys.readouterr()
    assert cli.main(["plugins", "--json"]) == 0
    refused = json.loads(capsys.readouterr().out)["refused"]
    assert [(r["name"], r["kind"], r["source"]) for r in refused] == [("teams", "notifier", "notify:entry 1")]
    from dockitchen import setup_cli
    monkeypatch.setattr(setup_cli, "_doctor_backends", lambda checks: True)
    assert setup_cli.doctor_cmd([]) == 1
    assert "notify entry 1 in the workspace file (secret HOOK): no notifier teams" in capsys.readouterr().out
    for bad in ("e mail", "", 3, "-x", "a/b"):
        with pytest.raises(workspace.WorkspaceError, match="kind must be a notifier's name"):
            notify.rules_from([{"on": ["publish"], "kind": bad, "secret": "HOOK"}])


def test_a_notifier_that_fails_is_a_warning_without_the_url(monkeypatch):
    class Bad:
        def body(self, event, payload):
            return ["not", "an", "object"]
    _entry_points(monkeypatch, _EP(_module("notifier", "bad", Bad)))
    sent = _sent(monkeypatch)
    rules = notify.rules_from([{"on": ["publish"], "kind": "bad", "secret": "HOOK"}])
    out = notify.send_to(rules, "publish", notify.payload("publish", "alpha", "s002", "ann", publish={"target": "f"}))
    assert sent == [] and out == ["notification bad (secret HOOK) failed: notifier bad returned no JSON object"]
    assert "hooks.example.com" not in out[0]


# -- contract checks ----------------------------------------------------------------------------------------------

def test_contract_bundled_kinds_pass():
    assert contract.check("none", "image_maker") == []
    assert contract.check("slack", "notifier") == [] and contract.check("webhook", "notifier") == []
    assert contract.notes("none", "image_maker") == []


def test_contract_image_maker(monkeypatch):
    class NoGenerate:
        pass
    _entry_points(monkeypatch, _EP(_module("image_maker", "painter", Painter)),
                  _EP(_module("image_maker", "blank", NoGenerate)))
    assert contract.check_image_maker("painter") == []
    assert contract.notes("painter", "image_maker") == [
        "image_maker painter: generate() not run (it may call a paid service); only its shape was checked"]
    assert contract.check_image_maker("blank") == ["image_maker blank: it has no generate(prompt, start_image, out_path)"]


def test_contract_notifier(monkeypatch):
    class Raises:
        def body(self, event, payload):
            raise RuntimeError("boom")

    class NotJson:
        def body(self, event, payload):
            return {"when": object()}
    _entry_points(monkeypatch, _EP(_module("notifier", "shout", Shout)), _EP(_module("notifier", "raises", Raises)),
                  _EP(_module("notifier", "notjson", NotJson)))
    assert contract.check_notifier("shout") == []
    assert len(contract.check_notifier("raises")) == len(notify.EVENTS)
    assert "boom" in contract.check_notifier("raises")[0]
    assert "not JSON" in contract.check_notifier("notjson")[0]
    assert contract.check("shout") == []            # by name: every kind that has it


def _lookup():
    import socket
    try:
        socket.getaddrinfo("contract-check.invalid", 443)
    except Exception:  # noqa: BLE001 - it hides the failure; the replay still reports it
        pass


@pytest.mark.parametrize("where", ["build", "body"])
def test_contract_notifier_runs_offline(monkeypatch, where):
    class Peeks:
        def __init__(self):
            if where == "build":
                _lookup()

        def body(self, event, payload):
            if where == "body":
                _lookup()
            return {"text": "x"}
    _entry_points(monkeypatch, _EP(_module("notifier", "peeks", Peeks)))
    problems = contract.check_notifier("peeks")
    assert problems and problems[0].startswith("notifier peeks: it tried to reach the network"), problems


@pytest.mark.parametrize("where", ["build", "generate-shape"])
def test_contract_image_maker_runs_offline(monkeypatch, where):
    class Peeks:
        def __init__(self):
            if where == "build":
                _lookup()

        @property
        def generate(self):
            if where == "generate-shape":
                _lookup()
            return lambda prompt, start_image, out_path: None
    _entry_points(monkeypatch, _EP(_module("image_maker", "peeks", Peeks)))
    problems = contract.check_image_maker("peeks")
    assert problems and problems[0].startswith("image_maker peeks: it tried to reach the network"), problems


def test_plugin_check_command_takes_the_new_kinds(capsys):
    assert cli.main(["plugin", "check", "slack", "--kind", "notifier"]) == 0
    assert "plugin slack: ok" in capsys.readouterr().out


# -- 0.7 review: less repeated work ---------------------------------------------------------------------------------

def test_plugins_command_reads_the_refusals_once(tmp_workspace, monkeypatch, capsys):
    _ws_manifest(tmp_workspace, {"api": ">=2", "kind": "step", "command": ["shout"]})
    real, calls = registry.refused, []
    monkeypatch.setattr(registry, "refused", lambda *a, **kw: calls.append(1) or real(*a, **kw))
    cli.main(["plugins"])
    assert len(calls) == 1
    assert "shout" in capsys.readouterr().out


def test_clash_scan_registers_the_builtins_once_per_process(tmp_workspace, monkeypatch):
    root = _ws_manifest(tmp_workspace, {"api": ">=1,<2", "kind": "step", "command": ["shout"]})
    calls = []
    monkeypatch.setattr(registry, "_register_bundled", lambda: calls.append(1))
    monkeypatch.setattr(registry, "_CLASH_SCAN", {"registered": False, "skip": False})
    s = workspace.settings(root)
    registry.builtin_clashes(s)
    registry.builtin_clashes(s)
    assert len(calls) == 1


def test_hook_skips_the_clash_scan(tmp_workspace, monkeypatch):
    root = _ws_manifest(tmp_workspace, {"api": ">=1,<2", "kind": "step", "command": ["shout"]})
    calls = []
    monkeypatch.setattr(registry, "_register_bundled", lambda: calls.append(1))
    monkeypatch.setattr(registry, "_CLASH_SCAN", {"registered": False, "skip": False})
    monkeypatch.setitem(cli.HOOKS, "noop", ("library_hook", "test"))
    import dockitchen.hooks.library_hook as hook
    monkeypatch.setattr(hook, "main", lambda: None)
    assert cli.main(["--workspace", str(root), "hook", "noop"]) == 0
    assert calls == []
