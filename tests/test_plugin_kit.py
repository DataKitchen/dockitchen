"""0.7 P4: `dockitchen plugin new <kind> <name>` makes a starter package that passes its own tests and
`dockitchen plugin check` as made, and the contract check of a destination runs a recorded-HTTP publish."""
import base64
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import tomllib
import types

import pytest

from dockitchen import cli, plugin_kit, workspace
from dockitchen.plugins import registry
from dockitchen.publishers import PublishResult
from dockitchen.testing import contract

NAMES = {"backend": "kit-model", "step": "kit-step", "destination": "kit-blog", "image_maker": "kit-painter",
         "notifier": "kit-chat"}
COMMON = {"pyproject.toml", "README.md", ".gitignore", ".github/workflows/ci.yml", "tests/test_plugin.py"}


@pytest.fixture(autouse=True)
def _fresh():
    registry._reset()
    workspace._load.cache_clear()
    yield
    registry._reset()
    workspace._load.cache_clear()


def _install(pkg, site):
    """What `pip install -e` does for DocKitchen's purpose, without a build backend or the network: a .dist-info
    whose entry_points.txt is the pyproject's, and the package's src/ on the path (PYTHONPATH, set by the caller)."""
    meta = tomllib.loads((pkg / "pyproject.toml").read_text())["project"]
    info = site / f"{meta['name'].replace('-', '_')}-{meta['version']}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {meta['name']}\nVersion: {meta['version']}\n")
    eps = meta["entry-points"]["dockitchen.plugins"]
    (info / "entry_points.txt").write_text("[dockitchen.plugins]\n" + "".join(f"{k} = {v}\n" for k, v in eps.items()))


def _env(tmp_path, *paths):
    env = {k: v for k, v in os.environ.items() if k not in ("DOCKITCHEN_WORKSPACE", "WRITER_DOCS", "PYTHONPATH")}
    env["PYTHONPATH"] = os.pathsep.join(str(p) for p in paths)
    return env


@pytest.mark.parametrize("kind", registry.KINDS)
def test_each_kind_passes_its_own_tests_and_the_check(kind, tmp_path):
    name = NAMES[kind]
    pkg = plugin_kit.make(kind, name, tmp_path / f"dockitchen-{name}")
    site = tmp_path / "site"
    _install(pkg, site)
    env = _env(tmp_path, site, pkg / "src")
    tests = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist",
                            "--basetemp", str(tmp_path / "pt")], cwd=pkg, env=env, capture_output=True, text=True,
                           timeout=300)
    assert tests.returncode == 0, tests.stdout + tests.stderr
    assert re.search(r"\d+ passed", tests.stdout) and "skipped" not in tests.stdout
    check = subprocess.run([sys.executable, "-m", "dockitchen", "plugin", "check", name, "--kind", kind], cwd=tmp_path,
                           env=env, capture_output=True, text=True, timeout=300)
    assert check.returncode == 0, check.stdout + check.stderr
    assert f"plugin {name}: ok" in check.stdout
    listed = subprocess.run([sys.executable, "-m", "dockitchen", "plugins"], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=300).stdout
    assert f"{kind} {name} entry-point:dockitchen-{name}" in listed


@pytest.mark.parametrize("kind", registry.KINDS)
def test_the_files_of_each_kind(kind):
    name = NAMES[kind]
    made = plugin_kit.files(kind, name)
    package = f"dockitchen_{name.replace('-', '_')}"
    want = COMMON | {f"src/{package}/__init__.py", f"src/{package}/plugin.py"}
    assert want <= set(made)
    assert (f"src/{package}/plugin.yaml" in made) == (kind in registry.MANIFEST_KINDS)
    for rel, text in made.items():
        assert not plugin_kit.PLACEHOLDER.search(text), rel
    py = tomllib.loads(made["pyproject.toml"])
    assert py["project"]["name"] == f"dockitchen-{name}"
    assert py["project"]["entry-points"]["dockitchen.plugins"] == {name: f"{package}.plugin"}
    plugin = made[f"src/{package}/plugin.py"]
    assert f'KIND = "{kind}"' in plugin and f'NAME = "{name}"' in plugin and 'API = ">=1,<2"' in plugin
    ci = made[".github/workflows/ci.yml"]
    assert f"dockitchen plugin check {name} --kind {kind}" in ci
    assert "id-token: write" in ci and "pypa/gh-action-pypi-publish" in ci        # trusted publishing
    assert "${{ matrix.python }}" in ci
    uses = re.findall(r"uses: (\S+)(.*)", ci)          # 0.7 review: every action pinned by commit, version in a comment
    assert uses and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u) and re.fullmatch(r"\s+# v\d+(\.\d+)*", c)
                        for u, c in uses), uses
    assert '"${GITHUB_REF_NAME}" != "v${version}"' in ci        # a release tag must match the pyproject version


def test_the_destination_uses_p0_and_a_destination_file_names_it_in_how():
    made = plugin_kit.files("destination", "kit-blog")
    plugin = made["src/dockitchen_kit_blog/plugin.py"]
    assert "from dockitchen.keys import get_for" in plugin and "from dockitchen.publishers.net import request" in plugin
    assert "TODO" not in plugin and "except ImportError" not in plugin and "urllib.request" not in plugin
    readme = made["README.md"]
    assert "how: kit-blog" in readme and "\ndestination: kit-blog" not in readme


def test_the_destination_manifest_works_in_a_workspace_too(tmp_path, tmp_workspace, monkeypatch):
    pkg = plugin_kit.make("destination", "kit-blog", tmp_path / "pkg")
    manifest = pkg / "src" / "dockitchen_kit_blog" / "plugin.yaml"
    tmp_workspace(plugins={"kit-blog": str(manifest)})
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda **kw: [])
    registry._reset()
    monkeypatch.setattr("dockitchen.trust.require", lambda items: None)
    p = registry.find("destination", "kit-blog")
    assert p.source.startswith("workspace:")
    assert contract.check_destination("kit-blog") == []


def test_names_kinds_and_folders_are_checked(tmp_path):
    for bad in ("Wiki", "1wiki", "wiki_x", "wiki--x", "-wiki", ""):
        with pytest.raises(plugin_kit.KitError, match="lowercase"):
            plugin_kit.files("step", bad)
    with pytest.raises(plugin_kit.KitError, match="one of backend"):
        plugin_kit.files("widget", "wiki")
    (tmp_path / "full").mkdir()
    (tmp_path / "full" / "x").write_text("")
    with pytest.raises(plugin_kit.KitError, match="not empty"):
        plugin_kit.make("step", "wiki", tmp_path / "full")
    (tmp_path / "empty").mkdir()
    assert plugin_kit.make("step", "wiki", tmp_path / "empty") == tmp_path / "empty"


def test_the_command(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["plugin", "new", "notifier", "team-chat"]) == 0
    out = capsys.readouterr().out
    assert "made " in out and "dockitchen plugin check team-chat --kind notifier" in out
    assert (tmp_path / "dockitchen-team-chat" / "src" / "dockitchen_team_chat" / "plugin.py").is_file()
    assert cli.main(["plugin", "new", "notifier", "team-chat"]) == 2
    assert "not empty" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["plugin", "new", "widget", "x"])


def test_the_command_json(tmp_path):
    p = subprocess.run([sys.executable, "-m", "dockitchen", "plugin", "new", "step", "wiki", "--dir",
                        str(tmp_path / "w"), "--json"], capture_output=True, text=True, env=_env(tmp_path))
    out = json.loads(p.stdout)
    assert out["code"] == 0 and out["kind"] == "step" and out["name"] == "wiki"
    assert "src/dockitchen_wiki/step.py" in out["files"]


# -- the contract check of a destination: an empty replay around the dry run, and CONTRACT_TAPE ------------------------

class _EP:
    def __init__(self, module):
        self.name, self._module, self.dist = module.NAME, module, types.SimpleNamespace(name="acme")

    def load(self):
        return self._module


def _destination(monkeypatch, cls):
    mod = types.SimpleNamespace(KIND="destination", NAME="acme", API=">=1,<2", DESTINATION=cls)
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda **kw: [_EP(mod)])
    registry._reset()


class _Base:
    name = "acme"
    CONTRACT_SETTINGS = {"url": "https://acme.example.com/posts", "secret": "PUBLISH_ACME_KEY"}

    def validate(self, settings):
        return []

    def preview(self, doc, settings):
        return "would send"

    def publish(self, doc, settings, dry_run=False):
        import urllib.request
        if dry_run:
            return PublishResult("(dry run)", {})
        with urllib.request.urlopen(urllib.request.Request(settings["url"], data=b"{}", method="POST")) as r:
            return PublishResult(settings["url"], {"status": r.status, "key": os.environ.get(settings["secret"])})


def test_a_dry_run_that_sends_fails_the_check(monkeypatch):
    class Leaky(_Base):
        def publish(self, doc, settings, dry_run=False):
            try:
                return super().publish(doc, settings, dry_run=False)
            except Exception:  # noqa: BLE001 - it hides the failure; the replay still reports it
                return PublishResult("(dry run)", {})
    _destination(monkeypatch, Leaky)
    problems = contract.check_destination("acme")
    assert len(problems) == 1 and "a dry run must send nothing" in problems[0]


def test_contract_tape_runs_a_real_publish_with_no_network(monkeypatch):
    tape = [{"request": {"method": "POST", "url": "https://acme.example.com/posts"}, "response": {"status": 201}}]

    class Recorded(_Base):
        CONTRACT_TAPE = tape

        def publish(self, doc, settings, dry_run=False):
            res = super().publish(doc, settings, dry_run)
            return PublishResult(res.target, {k: v for k, v in res.record.items() if k != "key"})
    _destination(monkeypatch, Recorded)
    assert contract.check_destination("acme") == []

    class Mismatch(Recorded):
        CONTRACT_TAPE = [{"request": {"method": "PUT", "url": "https://acme.example.com/posts"}}]
    _destination(monkeypatch, Mismatch)
    (problem,) = contract.check_destination("acme")
    assert "CONTRACT_TAPE" in problem and "expected PUT" in problem

    class Unused(Recorded):
        CONTRACT_TAPE = tape * 2
    _destination(monkeypatch, Unused)
    (problem,) = contract.check_destination("acme")
    assert "never requested" in problem


def test_contract_tape_catches_a_secret_in_the_record(monkeypatch):
    class Keeper(_Base):
        CONTRACT_TAPE = [{"request": {"method": "POST", "url": "https://acme.example.com/posts"}}]
    monkeypatch.setenv("PUBLISH_ACME_KEY", "real-value")
    _destination(monkeypatch, Keeper)
    (problem,) = contract.check_destination("acme")
    assert "never record a secret" in problem
    assert os.environ["PUBLISH_ACME_KEY"] == "real-value"        # put back after the check


def test_contract_key_gives_the_tape_publish_a_key_of_the_services_shape(monkeypatch):
    """0.7 P6: a service whose keys have a shape (Ghost's <id>:<secret>) builds the check's key around the canary; a
    record that holds that key is still caught."""
    seen = []

    class Shaped(_Base):
        CONTRACT_TAPE = [{"request": {"method": "POST", "url": "https://acme.example.com/posts"}}]
        CONTRACT_KEY = staticmethod(lambda canary: "id1:" + canary.encode().hex())

        def publish(self, doc, settings, dry_run=False):
            res = super().publish(doc, settings, dry_run)
            seen.append(res.record.get("key"))
            return res
    _destination(monkeypatch, Shaped)
    (problem,) = contract.check_destination("acme")
    assert "never record a secret" in problem
    assert seen[-1].startswith("id1:") and "canary" not in seen[-1]


# -- 0.7 review: the whole check offline, and a wider canary search -----------------------------------------------------

def _lookup():
    import socket
    try:
        socket.getaddrinfo("contract-check.invalid", 443)
    except Exception:  # noqa: BLE001 - it hides the failure; the replay still reports it
        pass


def test_validate_with_no_settings_runs_offline(monkeypatch):
    class Peeks(_Base):
        def validate(self, settings):
            if not settings:
                _lookup()
            return []
    _destination(monkeypatch, Peeks)
    (problem,) = contract.check_destination("acme")
    assert "tried to reach the network" in problem and "host name lookup" in problem


def test_a_backend_check_runs_offline(monkeypatch):
    class Pinger:
        def check(self):
            _lookup()
            return "ok", "reachable"

        def complete(self, system, user, model, read_dirs=None):
            raise AssertionError
    mod = types.SimpleNamespace(KIND="backend", NAME="acme", API=">=1,<2", BACKEND=Pinger)
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda **kw: [_EP(mod)])
    registry._reset()
    (problem,) = contract.check_backend("acme")
    assert problem.startswith("backend acme: it tried to reach the network")


@pytest.mark.parametrize("record", [
    lambda key, header: {"auth": header},                                            # the header as sent
    lambda key, header: {"basic": header.split()[1]},                                # its credential
    lambda key, header: {"blob": base64.b64encode(f"svc:{key}".encode()).decode()},  # base64 of *:canary
])
def test_the_canary_search_covers_auth_headers_and_base64(monkeypatch, record):
    class Basic(_Base):
        CONTRACT_TAPE = [{"request": {"method": "POST", "url": "https://acme.example.com/posts"}}]

        def publish(self, doc, settings, dry_run=False):
            import urllib.request
            if dry_run:
                return PublishResult("(dry run)", {})
            key = os.environ[settings["secret"]]
            header = "Basic " + base64.b64encode(f"admin:{key}".encode()).decode()
            req = urllib.request.Request(settings["url"], data=b"{}", method="POST", headers={"Authorization": header})
            with urllib.request.urlopen(req):
                return PublishResult(settings["url"], record(key, header))
    _destination(monkeypatch, Basic)
    (problem,) = contract.check_destination("acme")
    assert "never record a secret" in problem


@pytest.mark.parametrize("kind, name", [("destination", "wordpress"), ("step", "link-check"), ("notifier", "slack"),
                                        ("image_maker", "none"), ("backend", "fake")])
def test_plugin_new_refuses_a_builtin_name_of_that_kind(kind, name, tmp_path, capsys):
    """0.7 review: a built-in always wins a name clash, so a starter package under a built-in's name would never run."""
    with pytest.raises(plugin_kit.KitError, match=f"a built-in {kind} named {name}"):
        plugin_kit.files(kind, name)
    assert cli.main(["plugin", "new", kind, name, "--dir", str(tmp_path / "x")]) == 2
    assert "built-in" in capsys.readouterr().err and not (tmp_path / "x").exists()
    assert plugin_kit.files("notifier", "wordpress")          # another kind's built-in name is fine
