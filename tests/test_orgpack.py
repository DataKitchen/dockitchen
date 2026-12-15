"""The `org:` key (Step 2.2a Task 3): a workspace names an organization pack, a git repo pinned by commit. DocKitchen
checks it out into the cache (or uses the user config's local clone), reads its `dockitchen.org.yaml` and merges it
under the workspace file: the workspace wins.

Every pack here is a local git repo built in tmp from tests/fixtures/orgpack; no test touches the network or the real
cache ($DOCKITCHEN_CACHE points into tmp, see conftest.py)."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from dockitchen import cli, orgpack, userconfig, workspace
from dockitchen.workspace import FILE

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "orgpack"


def _git(cwd, *args) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture(autouse=True)
def _fresh_settings():
    workspace._load.cache_clear()
    yield
    workspace._load.cache_clear()


@pytest.fixture
def pack(tmp_path):
    """make(**overrides) copies the fixture pack into a new git repo (branch main), with `overrides` merged into its
    dockitchen.org.yaml (a None value drops the key). Returns (repo path, head sha)."""
    home = Path(os.environ["HOME"])
    (home / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                     "[init]\n\tdefaultBranch = main\n")
    n = 0

    def make(**overrides):
        nonlocal n
        n += 1
        repo = tmp_path / f"pack{n}"
        shutil.copytree(FIXTURE, repo)
        data = yaml.safe_load((repo / orgpack.PACK_FILE).read_text())
        data.update(overrides)
        data = {k: v for k, v in data.items() if v is not None}
        (repo / orgpack.PACK_FILE).write_text(yaml.safe_dump(data, sort_keys=False))
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "pack")
        return repo, _git(repo, "rev-parse", "HEAD")
    return make


def _org(repo, sha, name="acme"):
    return {"name": name, "repo": str(repo), "rev": sha}


# --- R3: a workspace without `org:` reads as 0.0.7 did ---------------------------------------------------------------

def test_workspace_without_org_unchanged(tmp_workspace):
    root = tmp_workspace(docs="d", actions="acts", plugin_deps=["x.py"], venvs={"pw": "v/bin/python"},
                         title_words={"x": "X"}, procedures={"canvas": "p.md"}, git={"sync": "manual"},
                         something_new=1).resolve()
    got = workspace.settings().as_json()
    r = str(root)

    def j(rel):         # f"{r}/{rel}" on POSIX; the OS's separator on Windows
        return str(root.joinpath(*rel.split("/")))
    old = {  # every key 0.0.7's as_json() produced, with the value it gave this file
        "root": r, "docs": j("d"), "state": j(".dockitchen"), "actions": j("acts"), "site_repo": None,
        "plugin_deps": [j("x.py")], "plugin_pythonpath": [], "venvs": {"pw": j("v/bin/python")},
        "agent_rules": None, "instructions": None, "templates": None, "personas": None, "destinations": None,
        "requires": None, "upgrade_hint": None, "defaults": {}, "audiences": {}, "legacy_kinds": {},
        "publish_labels": {}, "reviewer_labels": {}, "title_words": {"x": "X"}, "site_repo_url": None,
        "procedures": {"canvas": j("p.md")}, "git": {"sync": "manual"}, "extra": {"something_new": 1}}
    assert {k: got[k] for k in old} == old
    new = {k: v for k, v in got.items() if k not in old}
    assert new == {"org": None, "org_root": None, "publishers": {}, "plugins": {}, "include_labels": {}, "kind_accent": None,
                   "site_hero_script": None, "library_title": None, "publisher_kinds": {}, "voice_references": []}
    assert workspace.settings().layers("templates") == (root / "templates",)


# --- merging ---------------------------------------------------------------------------------------------------------

def test_pack_keys_fill_workspace(tmp_workspace, pack):
    repo, sha = pack(title_words={"a": "A"})
    tmp_workspace(org=_org(repo, sha))
    s = workspace.settings()
    assert s.title_words == {"a": "A"}
    assert s.org == orgpack.OrgSpec("acme", str(repo), sha)
    assert s.org_root == orgpack.cache_dir(s.org)
    assert s.include_labels == {"faq": "FAQ"} and s.kind_accent == "#123456"


def test_pack_sets_publisher_kinds_and_voice_references(tmp_workspace, pack):
    """Step 2.2b Task 11: the two keys come from the pack; the workspace's map entries win, its list replaces."""
    repo, sha = pack(publisher_kinds={"post": "blog", "qa": "answer"}, voice_references=["references/a.md"])
    tmp_workspace(org=_org(repo, sha))
    s = workspace.settings()
    assert s.publisher_kinds == {"post": "blog", "qa": "answer"} and s.voice_references == ("references/a.md",)
    workspace._load.cache_clear()
    tmp_workspace(org=_org(repo, sha), publisher_kinds={"qa": "blog"}, voice_references=["b.md"])
    s = workspace.settings()
    assert s.publisher_kinds == {"post": "blog", "qa": "blog"} and s.voice_references == ("b.md",)


def test_pack_voice_references_must_be_relative(tmp_workspace, pack):
    repo, sha = pack(voice_references=["../out.md"])
    tmp_workspace(org=_org(repo, sha))
    with pytest.raises(orgpack.OrgError, match="voice_references"):
        workspace.settings()


def test_workspace_entry_wins(tmp_workspace, pack):
    repo, sha = pack(title_words={"a": "A", "b": "B"}, kind_accent="#000000", plugin_deps=["actions/brand.py"])
    root = tmp_workspace(org=_org(repo, sha), title_words={"a": "X"}, kind_accent="#ffffff", plugin_deps=["mine.py"])
    s = workspace.settings()
    assert s.title_words == {"a": "X", "b": "B"}         # maps: merged per entry
    assert s.kind_accent == "#ffffff"                      # scalars: the workspace wins
    assert s.plugin_deps == (root.resolve() / "mine.py",)  # lists: the workspace's replaces the pack's


def test_pack_paths_resolve_from_pack_root(tmp_workspace, pack, monkeypatch):
    repo, sha = pack()
    root = tmp_workspace(org=_org(repo, sha), publishers={"site_answer": "pubs/answer.py"}).resolve()
    (root / "sub").mkdir()
    monkeypatch.chdir(root / "sub")
    s = workspace.settings()
    pr = s.org_root
    assert pr is not None and pr != root
    assert s.actions == pr
    assert s.agent_rules == pr / "docs" / "rules.md"
    assert s.procedures == {"canvas": pr / "docs" / "flow.md"}
    assert s.plugin_deps == (pr / "actions" / "brand.py",)
    assert s.publishers == {"site_draft": pr / "publishers" / "site_draft.py",       # declared by the pack
                            "site_answer": root / "pubs" / "answer.py"}             # declared by the workspace
    assert s.agent_rules.read_text() == "Pack rules.\n"


def test_layers(tmp_workspace, pack):
    repo, sha = pack()
    root = tmp_workspace(org=_org(repo, sha), personas="people").resolve()
    s = workspace.settings()
    assert s.layers("templates") == (root / "templates", s.org_root / "templates")
    assert s.layers("personas") == (root / "people", s.org_root / "personas")
    with pytest.raises(ValueError):
        s.layers("docs")


# --- fetching and pinning --------------------------------------------------------------------------------------------

def test_missing_rev_stops(tmp_workspace, pack):
    repo, _ = pack()
    tmp_workspace(org=_org(repo, "0" * 40))
    with pytest.raises(orgpack.OrgError) as e:
        workspace.settings()
    assert "dockitchen org fetch" in str(e.value)
    assert isinstance(e.value, workspace.WorkspaceError)          # the CLI prints it as one line
    assert not orgpack.cache_dir(orgpack.OrgSpec("acme", str(repo), "0" * 40)).exists()
    assert cli.main(["org", "status"]) == 1                       # status reports the error, no traceback


def test_no_network_uses_cache(tmp_workspace, pack, monkeypatch):
    repo, sha = pack()
    tmp_workspace(org=_org(repo, sha))
    first = workspace.settings().org_root
    workspace._load.cache_clear()
    for f in repo.rglob("*"):                                      # git's objects are read-only: Windows won't delete them
        f.chmod(0o700 if f.is_dir() else 0o600)
    shutil.rmtree(repo)                                            # the repo is gone: no network

    def no_git(*a, **k):
        raise AssertionError("a cached pack must not run git")
    monkeypatch.setattr(orgpack, "_git", no_git)
    s = workspace.settings()
    assert s.org_root == first and s.title_words == {"a": "A", "b": "B"}


def test_half_checkout_not_trusted(tmp_workspace, pack):
    repo, sha = pack()
    spec = orgpack.OrgSpec("acme", str(repo), sha)
    d = orgpack.cache_dir(spec)
    d.mkdir(parents=True)
    (d / "leftover").write_text("an interrupted checkout\n")
    tmp_workspace(org=_org(repo, sha))
    s = workspace.settings()
    assert s.org_root == d and not (d / "leftover").exists()
    assert (d / orgpack.PACK_FILE).is_file() and (d / orgpack.MARKER).is_file()


def test_cache_dir_env(monkeypatch, tmp_path):
    spec = orgpack.OrgSpec("acme", "x", "abc1234")
    monkeypatch.delenv("DOCKITCHEN_CACHE")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert orgpack.cache_dir(spec) == tmp_path / "xdg" / "dockitchen" / "orgs" / "acme" / "abc1234"
    monkeypatch.delenv("XDG_CACHE_HOME")
    assert orgpack.cache_dir(spec) == Path.home() / ".cache" / "dockitchen" / "orgs" / "acme" / "abc1234"


def test_bad_org_value(tmp_workspace):
    tmp_workspace(org={"name": "acme", "repo": "x", "rev": "main"})
    with pytest.raises(orgpack.OrgError, match="rev"):
        workspace.settings()


# --- the local override ----------------------------------------------------------------------------------------------

def _override(name, path):
    f = userconfig.path()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(yaml.safe_dump({"orgs": {name: {"path": str(path)}}}))


def test_override_drift_warns(tmp_workspace, pack, tmp_path, capsys):
    repo, sha = pack()
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(repo), str(clone))
    (clone / "docs" / "rules.md").write_text("Local rules.\n")
    _git(clone, "commit", "-qam", "local change")
    head = _git(clone, "rev-parse", "HEAD")
    _override("acme", clone)
    tmp_workspace(org=_org(repo, sha))
    s = workspace.settings()
    assert s.org_root == clone.resolve()                          # the run uses the override
    assert s.agent_rules.read_text() == "Local rules.\n"
    warning = f"using local pack at {clone.resolve()} ({head[:7]}), workspace pins {sha[:7]}"
    assert orgpack.status(s.org)["warning"] == warning
    assert cli.main(["org", "status"]) == 0
    assert warning in capsys.readouterr().out
    assert cli.main(["doctor"]) == 0
    assert warning in capsys.readouterr().out


def test_override_at_pin_no_warning(tmp_workspace, pack):
    repo, sha = pack()
    _override("acme", repo)
    tmp_workspace(org=_org(repo, sha))
    st = orgpack.status(workspace.settings().org)
    assert st["override"] == str(repo.resolve()) and st["warning"] is None


def test_userconfig_keeps_orgs(tmp_workspace):
    _override("acme", "/somewhere")
    root = tmp_workspace()
    userconfig.add("w", root)
    assert userconfig.load()["orgs"] == {"acme": {"path": "/somewhere"}}


# --- the pack file ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key,value", [("venvs", {"pw": "bin/python"}), ("site_repo", "../site")])
def test_machine_keys_refused_in_pack(tmp_workspace, pack, key, value):
    repo, sha = pack(**{key: value})
    tmp_workspace(org=_org(repo, sha))
    with pytest.raises(orgpack.OrgError, match=key):
        workspace.settings()


def test_unknown_pack_keys_kept(tmp_workspace, pack):
    repo, sha = pack(future_key={"x": 1})
    tmp_workspace(org=_org(repo, sha))
    s = workspace.settings()
    assert orgpack.load(s.org).extra == {"future_key": {"x": 1}}
    assert "future_key" not in s.extra


def test_pack_name_must_match(tmp_workspace, pack):
    repo, sha = pack(name="other")
    tmp_workspace(org=_org(repo, sha))
    with pytest.raises(orgpack.OrgError, match="other"):
        workspace.settings()


# --- the commands ----------------------------------------------------------------------------------------------------

def _git_workspace(tmp_workspace, **keys):
    root = tmp_workspace(**keys)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "start")
    return root


def test_org_update_rewrites_rev(tmp_workspace, pack, capsys):
    repo, first = pack()
    (repo / "docs" / "rules.md").write_text("Newer rules.\n")
    _git(repo, "commit", "-qam", "newer")
    second = _git(repo, "rev-parse", "HEAD")
    root = _git_workspace(tmp_workspace, org=_org(repo, first), title_words={"z": "Z"})
    assert cli.main(["org", "update"]) == 0                         # default: the remote's main
    data = yaml.safe_load((root / FILE).read_text())
    assert data["org"]["rev"] == second and data["title_words"] == {"z": "Z"}
    assert _git(root, "log", "-1", "--format=%s").startswith("dockitchen org update: acme @ " + second[:7])
    assert _git(root, "status", "--porcelain") == ""
    assert orgpack.MARKER in os.listdir(orgpack.cache_dir(orgpack.OrgSpec("acme", str(repo), second)))
    workspace._load.cache_clear()
    assert workspace.settings().agent_rules.read_text() == "Newer rules.\n"
    assert cli.main(["org", "update", "--rev", first]) == 0
    assert yaml.safe_load((root / FILE).read_text())["org"]["rev"] == first
    capsys.readouterr()
    assert cli.main(["org", "update", "--rev", "0" * 40]) == 2       # a rev the repo lacks: the file is unchanged
    assert yaml.safe_load((root / FILE).read_text())["org"]["rev"] == first
    assert "dockitchen org fetch" in capsys.readouterr().err


def test_org_fetch_and_status(tmp_workspace, pack, capsys):
    repo, sha = pack()
    root = tmp_workspace(org=_org(repo, sha))
    (root / "templates" / "_shared").mkdir(parents=True)
    (root / "templates" / "_shared" / "common.md").write_text("mine\n")
    spec = orgpack.OrgSpec("acme", str(repo), sha)
    assert cli.main(["org", "fetch"]) == 0
    assert (orgpack.cache_dir(spec) / orgpack.MARKER).is_file()
    capsys.readouterr()
    assert cli.main(["org", "status", "--json"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["rev"] == sha and st["root"] == str(orgpack.cache_dir(spec)) and st["override"] is None
    assert st["shadowed"] == ["templates/_shared/common.md"]


def test_org_without_org_key(tmp_workspace, capsys):
    tmp_workspace()
    assert cli.main(["org", "status"]) == 2
    assert "no org:" in capsys.readouterr().err


def test_doctor_line(tmp_workspace, pack, capsys):
    repo, sha = pack()
    tmp_workspace(org=_org(repo, sha))
    assert cli.main(["doctor"]) == 0
    assert f"org acme @ {sha[:7]} ok" in capsys.readouterr().out
    workspace._load.cache_clear()
    tmp_workspace(org=_org(repo, "0" * 40))
    assert cli.main(["doctor"]) == 1
    assert "dockitchen org fetch" in capsys.readouterr().out


# --- fix round 1 -----------------------------------------------------------------------------------------------------

def test_race_keeps_finished_checkout(tmp_workspace, pack, monkeypatch):
    """Process B saw no marker; process A then renamed its finished checkout into place. B must use it, not delete
    it."""
    repo, sha = pack()
    spec = orgpack.OrgSpec("acme", str(repo), sha)
    d = orgpack.fetch(spec)                                         # A's finished checkout
    calls = []
    real = orgpack._finished

    def stale_first(p):                                             # B's first look happened before A's rename
        calls.append(p)
        return False if len(calls) == 1 else real(p)
    monkeypatch.setattr(orgpack, "_finished", stale_first)

    def no_git(*a, **k):
        raise AssertionError("must reuse the finished checkout")
    monkeypatch.setattr(orgpack, "_git", no_git)
    assert orgpack.fetch(spec) == d
    assert (d / orgpack.MARKER).is_file() and (d / orgpack.PACK_FILE).is_file()


def test_race_finished_after_move_is_put_back(pack, monkeypatch):
    """The marker lands between B's last check and B's move aside: B puts the checkout back."""
    repo, sha = pack()
    spec = orgpack.OrgSpec("acme", str(repo), sha)
    d = orgpack.fetch(spec)
    real = orgpack._finished
    seen = {"n": 0}

    def late(p):
        seen["n"] += 1
        return False if seen["n"] <= 2 else real(p)                 # fetch's check and _discard's re-check miss it
    monkeypatch.setattr(orgpack, "_finished", late)
    monkeypatch.setattr(orgpack, "_git", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no git")))
    assert orgpack.fetch(spec) == d and real(d)
    assert not [p for p in d.parent.iterdir() if p.name.startswith(".trash-")]


def test_git_env_isolated(monkeypatch):
    for k in orgpack.GIT_REPO_VARS:
        monkeypatch.setenv(k, "/elsewhere")
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(orgpack.subprocess, "run", fake_run)
    orgpack._git("status")
    env = seen["env"]
    assert not [k for k in orgpack.GIT_REPO_VARS if k in env]
    assert env["GIT_SSH_COMMAND"] == "ssh -o BatchMode=yes" and env["GIT_TERMINAL_PROMPT"] == "0"
    assert seen["timeout"] <= 120
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i key")
    orgpack._git("status")
    assert seen["env"]["GIT_SSH_COMMAND"] == "ssh -i key"          # the user's own setting is kept


@pytest.mark.parametrize("override", [{"agent_rules": "/etc/passwd"}, {"actions": "../.."},
                                      {"plugin_deps": ["../x.py"]}, {"publishers": {"p": "../../p.py"}},
                                      {"plugins": {"p": "../../plugin.yaml"}}])
def test_pack_path_outside_refused(tmp_workspace, pack, override):
    repo, sha = pack(**override)
    tmp_workspace(org=_org(repo, sha))
    key = next(iter(override))
    with pytest.raises(orgpack.OrgError, match=f"{key}.*outside the pack"):
        workspace.settings()


def test_error_messages_name_the_fix(tmp_workspace, pack, tmp_path):
    repo, sha = pack(name="other")
    tmp_workspace(org=_org(repo, sha))
    with pytest.raises(orgpack.OrgError, match="fix `name:` in the pack or `org.name`"):
        workspace.settings()
    workspace._load.cache_clear()
    _override("acme", tmp_path / "nowhere")
    repo2, sha2 = pack()
    tmp_workspace(org=_org(repo2, sha2))
    with pytest.raises(orgpack.OrgError, match=r"fix or remove orgs\.acme\.path in the user config"):
        workspace.settings()


def test_cache_base_resolved(monkeypatch, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "real", target_is_directory=True)
    monkeypatch.delenv("DOCKITCHEN_CACHE")
    monkeypatch.setenv("XDG_CACHE_HOME", str(link))
    assert orgpack.cache_base() == (tmp_path / "real").resolve() / "dockitchen"
    monkeypatch.delenv("XDG_CACHE_HOME")
    assert orgpack.cache_base() == (Path.home() / ".cache" / "dockitchen").resolve()


# --- Task 10b: a pack inside the workspace (`org: {name, path}`) -----------------------------------------------------
def _path_pack(tmp_workspace, path="org/acme", **keys):
    root = tmp_workspace(org={"name": "acme", "path": path}, **keys)
    (root / path).mkdir(parents=True)
    (root / path / orgpack.PACK_FILE).write_text("name: acme\n")
    return root


def test_path_pack_loads_without_git(tmp_workspace, tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    monkeypatch.setenv(orgpack.CACHE_ENV, str(cache))

    def boom(*a, **k):
        raise AssertionError("git was called")
    monkeypatch.setattr(orgpack, "_git", boom)
    root = _path_pack(tmp_workspace)
    s = workspace.settings()
    assert s.org_root == (root / "org" / "acme").resolve() and s.org.path is not None
    assert not cache.exists()
    # a path pack with no workspace templates/ folder is the first layer (new files go there), the workspace's second
    assert s.layers("templates") == (s.org_root / "templates", root / "templates")


@pytest.mark.parametrize("bad", ["../x", "org/../../x", "/tmp/elsewhere"])
def test_path_pack_must_stay_inside_workspace(tmp_workspace, bad):
    tmp_workspace(org={"name": "acme", "path": bad})
    with pytest.raises(orgpack.OrgError, match="inside the workspace") as e:
        workspace.settings()
    assert "\n" not in str(e.value)


def test_path_pack_needs_pack_file(tmp_workspace):
    root = tmp_workspace(org={"name": "acme", "path": "org/acme"})
    (root / "org" / "acme").mkdir(parents=True)
    with pytest.raises(orgpack.OrgError, match=orgpack.PACK_FILE):
        workspace.settings()


@pytest.mark.parametrize("extra", [{"repo": "git@example.com:acme/p.git"}, {"rev": "abc1234"}])
def test_path_and_repo_are_exclusive(tmp_workspace, extra):
    tmp_workspace(org={"name": "acme", "path": "org/acme", **extra})
    with pytest.raises(orgpack.OrgError, match="path.*repo|repo.*path"):
        workspace.settings()


def test_org_fetch_path_pack_says_nothing_to_fetch(tmp_workspace, capsys):
    _path_pack(tmp_workspace)
    for action in ("fetch", "update"):
        assert cli.main(["org", action]) == 0
        assert "nothing to fetch: the acme pack is part of this workspace" in capsys.readouterr().out
    assert cli.main(["org", "status"]) == 0
    assert "pack in workspace at org/acme" in capsys.readouterr().out
    assert cli.main(["org", "status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["path"] == "org/acme"
    assert cli.main(["doctor"]) == 0
    assert "org acme in workspace ok" in capsys.readouterr().out


# --- Step 2.2a final review fixes ------------------------------------------------------------------------------------
def test_ssh_default_skipped_when_config_sets_it(monkeypatch, tmp_path):
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    cfg = tmp_path / "gitconfig"
    cfg.write_text("[core]\n\tsshCommand = ssh -i k\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
    env = orgpack._git_env()
    assert "GIT_SSH_COMMAND" not in env and env["GIT_TERMINAL_PROMPT"] == "0"
    cfg.write_text("")
    assert orgpack._git_env()["GIT_SSH_COMMAND"] == "ssh -o BatchMode=yes"


def test_repo_starting_with_dash_is_not_an_option(tmp_path, monkeypatch):
    monkeypatch.setenv(orgpack.CACHE_ENV, str(tmp_path / "cache"))
    spec = orgpack.OrgSpec("acme", "--upload-pack=x@h:", "abc1234")
    with pytest.raises(orgpack.OrgError, match="can't check out"):
        orgpack.fetch(spec)
    with pytest.raises(orgpack.OrgError, match="can't read main"):
        orgpack.remote_main(spec)


def test_user_override_of_path_pack_warns(tmp_workspace, tmp_path, capsys):
    _path_pack(tmp_workspace)
    clone = tmp_path / "clone"
    clone.mkdir()
    (clone / orgpack.PACK_FILE).write_text("name: acme\n")
    _override("acme", clone)
    msg = ("warning: user config orgs.acme.path overrides the pack in this workspace at org/acme; "
           "remove it to use the workspace's pack")
    assert cli.main(["org", "status"]) == 0
    assert msg in capsys.readouterr().out
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert msg in out and "in workspace ok" not in out
    assert workspace.settings().org_root == clone.resolve()


def test_settings_json_org_path(tmp_workspace):
    _path_pack(tmp_workspace)
    assert workspace.settings().as_json()["org"]["path"] == "org/acme"


def test_pack_defaults_image_maker_takes_both_forms(tmp_workspace, pack):
    """0.2.11: `defaults.image_maker` in the pack is a plugin name or {plugin, params}; a bad long form never stops the
    pack from loading (documents read it as no maker; status and `plugin check` say why)."""
    long = {"plugin": "acme-figure", "params": {"image_style": "sketch"}}
    repo, sha = pack(defaults={"image_maker": long})
    tmp_workspace(org=_org(repo, sha))
    assert workspace.settings().defaults["image_maker"] == long
    workspace._load.cache_clear()
    repo, sha = pack(defaults={"image_maker": {"plugin": "acme-figure", "params": {"where": "after"}}})
    tmp_workspace(org=_org(repo, sha))
    assert workspace.settings().defaults["image_maker"]["params"] == {"where": "after"}
