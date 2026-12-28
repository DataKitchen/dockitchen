"""0.7 packs: the second, full code review's fixes. A document made from a pack template records the qualified name
(`seo:seo-post`); a lock entry's pinned commit is fetched only when the tag moved or was deleted, and only when an
advertised tag or branch reaches it; the public index is a server config key; the `pack_fetched` spool is the
instance's own; a snapshot's later persona comes from the commit its locked.yaml records; and the small ones."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from dockitchen import packs
from dockitchen.packs import fetch, lock, pull
from test_packs import DRAFT, TEMPLATE, _call, bare_repo, git, gitcfg, pack_files  # noqa: F401
from test_packs_review_fixes import judge_ws  # noqa: F401

@pytest.fixture
def ws(judge_ws):  # noqa: F811
    return judge_ws


COMMIT = ["-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q"]


def _work(ws) -> Path:
    return ws["repo"].parent / "pack-work"


def _push(ws, *refs: str) -> None:
    git(_work(ws), "push", "-q", "-f", str(ws["repo"]), *refs)


def _new_commit(ws, text: str) -> str:
    work = _work(ws)
    (work / "README.md").write_text(text)
    git(work, *COMMIT, "-am", text.strip())
    return git(work, "rev-parse", "HEAD")


def _fresh() -> None:
    fetch.rmtree(fetch.cache_root() / "seo")
    packs._FAILED.clear()


# -- MEDIUM-1 and MEDIUM-2: the pinned-commit fallback --------------------------------------------------------------

def test_a_deleted_tag_fetches_the_pinned_commit_a_branch_still_reaches(ws):
    _new_commit(ws, "# later\n")
    _push(ws, "main")                                   # main moves on: the pinned commit is below its tip
    git(ws["repo"], "tag", "-d", "v1")
    _fresh()
    got = packs.root("seo")
    assert got is not None and got.name == ws["entry"].commit
    assert (got / "README.md").read_text() == "# seo\n"


def test_a_fork_only_commit_is_refused(ws):
    """A commit only a pull request's ref reaches (a fork's, served through the parent repo) is never fetched, even
    pinned in packs.lock with its tag gone."""
    work = _work(ws)
    git(work, "checkout", "-q", "-b", "fork")
    fork = _new_commit(ws, "# from a fork\n")
    git(work, "push", "-q", str(ws["repo"]), f"{fork}:refs/pull/1/head")
    git(work, "checkout", "-q", "main")
    git(ws["repo"], "config", "uploadpack.allowAnySHA1InWant", "true")
    git(ws["repo"], "tag", "-d", "v1")
    lock.write_entry(lock.Entry("seo", str(ws["repo"]), "v1", fork, "Test Person", lock.now()), commit=False)
    _fresh()
    with pytest.raises(packs.PackError, match="no tag or branch"):
        packs._fetch_entry(lock.entry("seo", ws["root"]))
    assert packs.root("seo") is None
    assert fetch.cached("seo", fork) is None
    # a commit pin of the fork's commit: the same
    lock.write_entry(lock.Entry("seo", str(ws["repo"]), fork, fork, "Test Person", lock.now()), commit=False)
    _fresh()
    with pytest.raises(packs.PackError, match="no tag or branch"):
        packs._fetch_entry(lock.entry("seo", ws["root"]))


def test_a_commit_pin_still_works_after_main_moves_on(ws):
    tip = _new_commit(ws, "# pinned\n")                # main's tip, which no tag names
    _push(ws, "main")
    e = packs.install(str(ws["repo"]), tip, "seo", approved_by="Test Person")
    assert e.tag == e.commit == tip
    _new_commit(ws, "# later\n")
    _push(ws, "main")
    _fresh()
    got = packs.root("seo")
    assert got is not None and got.name == tip


def test_no_pinned_fallback_unless_the_listing_shows_the_tag_moved(ws, monkeypatch):
    """A tag that still names the pinned commit is fetched by its tag; a failure then is a failure (no second try by
    the commit id). When the repo can't be listed, nothing is fetched by the commit either."""
    _fresh()
    calls = []

    def failing(source, ref, name, expect=None, *, pinned=False, refs=None):
        calls.append((ref, pinned))
        raise packs.PackError("network down")
    monkeypatch.setattr(fetch, "fetch", failing)
    with pytest.raises(packs.PackError, match="network down"):
        packs._fetch_entry(ws["entry"])
    assert calls == [("v1", False)]
    calls.clear()

    def unlisted(source):
        raise packs.PackError("can't list")
    monkeypatch.setattr(pull, "remote_refs", unlisted)
    with pytest.raises(packs.PackError, match="can't list"):
        packs._fetch_entry(ws["entry"])
    assert calls == []


def test_the_cache_does_not_let_pack_add_take_an_unadvertised_commit(ws):
    """`pack add --ref <sha>` checks the repo's tags and branches even when that commit is already in the cache."""
    work = _work(ws)
    git(work, "checkout", "-q", "-b", "fork")
    fork = _new_commit(ws, "# from a fork\n")
    git(work, "push", "-q", str(ws["repo"]), f"{fork}:refs/pull/1/head")
    git(work, "checkout", "-q", "main")
    src = fetch.cached("seo", ws["entry"].commit)
    dst = fetch.cache_dir("seo", fork)
    shutil.copytree(src, dst)
    (dst / fetch.MARKER).write_text(fork + "\n")
    with pytest.raises(packs.PackError, match="not what any tag or branch"):
        fetch.fetch(str(ws["repo"]), fork, "seo")


# -- BIG-1: a document made from a pack template records the qualified name ----------------------------------------

STEP_TEMPLATE = {**TEMPLATE, "steps": [{"id": "tidy", "label": "Tidy", "action": "revise", "body": "tidy.md",
                                         "calls": 1}]}


@pytest.fixture
def tpl_ws(template_ws, tmp_path, gitcfg, monkeypatch):  # noqa: F811
    """The seo pack (its seo-post template has a revise step with a body) and a workspace template also named
    seo-post, which a document on seo:seo-post must never be switched to."""
    from dockitchen import workspace
    workspace._load.cache_clear()
    own = template_ws["docs"] / "templates" / "seo-post"
    own.mkdir()
    (own / "template.yaml").write_text(yaml.safe_dump({"name": "seo-post", "label": "Workspace SEO post", "version": 7,
                                                       "voice": "writers/house", "brief": "brief.md"}))
    (own / "brief.md").write_text("The workspace's own brief.\n")
    repo = bare_repo(tmp_path, pack_files(**{"templates/seo-post/template.yaml": yaml.safe_dump(STEP_TEMPLATE),
                                             "templates/seo-post/tidy.md": "Tidy it for search.\n"}))
    e = packs.install(str(repo), "v1", "seo", approved_by="Test Person")
    monkeypatch.chdir(template_ws["root"])
    monkeypatch.setenv(pull.CI_ENV, "1")
    return {**template_ws, "repo": repo, "entry": e}


def test_a_pack_template_document_records_the_qualified_name(tpl_ws, capsys, monkeypatch):
    from dockitchen.engine import templates_lib as tl
    from dockitchen.engine.config import doc_paths
    from dockitchen.engine.steps import list_steps
    from dockitchen.packs.cli import main as pack_main
    from test_pack_pull import release
    ws = tpl_ws
    code, out = _call(capsys, ws, "new", "demo", "--template", "seo:seo-post", "--input", "title=A title")
    assert code == 0, out
    recipe = doc_paths("demo").recipe
    src = yaml.safe_load((recipe / "template" / "source.yaml").read_text())
    assert src["template"] == "seo:seo-post"
    lk = yaml.safe_load((recipe / "lock.yaml").read_text())
    assert lk["template"]["name"] == "seo:seo-post"
    assert lk["packs"]["seo"]["commit"] == ws["entry"].commit        # a document on a pack template only: its pack
    assert tl.read_snapshot("demo").name == "seo:seo-post"
    assert "<!-- template:seo:seo-post@1 part:brief -->" in (recipe / "seed.md").read_text()

    # the template's step instructions are the pack's text, marked so
    monkeypatch.setenv("WRITER_TEMPLATE_STEPS", "1")
    code, out = _call(capsys, ws, "add", "demo", "draft", "--body", "Draft it.")
    assert code == 0, out
    draft = [s for s in list_steps("demo") if s.action == "draft"][-1].id
    code, out = _call(capsys, ws, "run", "demo", draft, "--no-review",
                      responses=[f"<text>{DRAFT}</text>", f"<text>{DRAFT}</text>"])
    assert code == 0, out
    tidy = [s for s in list_steps("demo") if s.action == "revise"]
    assert tidy and tidy[-1].extra.get("body_from") == "pack:seo"
    monkeypatch.setenv("WRITER_TEMPLATE_STEPS", "0")

    # diff and upgrade read the pack's template, never the workspace's seo-post
    code, out = _call(capsys, ws, "template", "diff", "demo")
    assert code == 0, out
    assert "seo:seo-post v1 (snapshot) vs v1 (today)" in out
    code, out = _call(capsys, ws, "template", "upgrade", "demo", "--yes")
    assert code == 0, out
    assert "now on seo:seo-post v1" in out
    assert tl.read_snapshot("demo").name == "seo:seo-post"
    assert tl.read_snapshot("demo").label == "SEO post"

    # the app's switch (app/api/notes.py) compares the names: the workspace's seo-post is another template
    snap = tl.read_snapshot("demo")
    assert snap.name != "seo-post" and snap.name in tl.list_templates() and "seo-post" in tl.list_templates()

    # pack use: the document's template is taken again from the new version
    git(ws["root"], "add", "-A")
    git(ws["root"], "commit", "-qm", "demo")
    release(ws["repo"], "v2", **{"templates/seo-post/tidy.md": "Tidy it, for search, again.\n"})
    capsys.readouterr()
    assert pack_main(["update", "--yes"]) == 0
    capsys.readouterr()
    code = pack_main(["use", "demo", "seo", "--yes"])
    out = capsys.readouterr()
    assert code == 0, out.out + out.err
    assert "and its template seo:seo-post is taken again from seo v2" in out.out
    snap = tl.read_snapshot("demo")
    assert snap.name == "seo:seo-post" and snap.part("seo:seo-post/tidy.md") == "Tidy it, for search, again.\n"
    lk = yaml.safe_load((recipe / "lock.yaml").read_text())
    assert lk["packs"]["seo"]["commit"] == packs.installed()["seo"].commit

    # a workspace template's document records its bare name, as 0.6.5 documents do, and upgrades as before
    code, out = _call(capsys, ws, "new", "own", "--template", "seo-post")
    assert code == 0, out
    assert tl.read_snapshot("own").name == "seo-post" and tl.read_snapshot("own").label == "Workspace SEO post"
    code, out = _call(capsys, ws, "template", "upgrade", "own", "--yes")
    assert code == 0 and "now on seo-post v7" in out, out


def test_a_document_on_a_pack_template_alone_locks_its_pack(template_ws, tmp_path, gitcfg, monkeypatch, capsys):  # noqa: F811
    """No pack persona at all (the workspace's voice and reviewer): recipe/lock.yaml still names the pack and its
    commit, and `pack use` sees where the document is."""
    from dockitchen import workspace
    from dockitchen.engine.config import doc_paths
    workspace._load.cache_clear()
    lite = {**TEMPLATE, "voice": "writers/house", "review": {"panel": ["editor"]}}
    repo = bare_repo(tmp_path, pack_files(**{"templates/seo-post/template.yaml": yaml.safe_dump(lite)}))
    e = packs.install(str(repo), "v1", "seo", approved_by="Test Person")
    monkeypatch.chdir(template_ws["root"])
    code, out = _call(capsys, template_ws, "new", "demo", "--template", "seo:seo-post", "--input", "title=A title")
    assert code == 0, out
    recipe = doc_paths("demo").recipe
    assert not (recipe / "packs" / "seo" / "personas").exists()
    lk = yaml.safe_load((recipe / "lock.yaml").read_text())
    assert lk["packs"] == {"seo": {"source": str(repo), "tag": "v1", "commit": e.commit}}
    assert pull.doc_commit("demo", "seo") == e.commit


# -- small ones ---------------------------------------------------------------------------------------------------

def test_no_save_as_pack_on_a_pack_templates_page():
    js = (Path(__file__).resolve().parents[1] / "src" / "dockitchen" / "app" / "static" / "pages" /
          "templates.js").read_text()
    line = next(ln for ln in js.splitlines() if "DK.packMake.button('templates/'" in ln)
    assert "name.indexOf(':') < 0" in line


def test_a_public_index_never_trusts_a_local_folder(tmp_path, gitcfg, monkeypatch):  # noqa: F811
    """file:// repos come only from a private index (the workspace's indexes:), never from the public one."""
    from dockitchen import workspace
    from dockitchen.packs import index
    from test_pack_index import PACK_ENTRY, index_repo, write_folder
    repo = bare_repo(tmp_path, pack_files(), name="local-seo")
    _, pub = index_repo(tmp_path, [dict(PACK_ENTRY, repo=repo.as_uri())])
    _, team = index_repo(tmp_path, [dict(PACK_ENTRY, name="house", repo=repo.as_uri())], name="team")
    ws = write_folder(tmp_path / "ws", {"dockitchen.workspace.yaml": ""})
    monkeypatch.chdir(ws)
    monkeypatch.setenv(index.PUBLIC_ENV, str(pub))
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    monkeypatch.delenv("DOCKITCHEN_LAPTOP", raising=False)
    monkeypatch.delenv(pull.ALLOW_URLS_ENV, raising=False)
    workspace._load.cache_clear()
    assert pull._norm(repo.as_uri()) not in pull.trusted_repos()
    with pytest.raises(packs.PackError, match="private index"):
        pull.require_trusted(repo.as_uri())
    source, listed = pull.resolve("seo")
    with pytest.raises(packs.PackError, match="private index"):
        pull.require_trusted(source, listed)
    (ws / "dockitchen.workspace.yaml").write_text(f"indexes:\n  - {{name: team, url: {team}}}\n")
    workspace._load.cache_clear()
    pull.require_trusted(repo.as_uri())
    pull.require_trusted(*pull.resolve("house"))
    schema = json.loads((Path(fetch.__file__).with_name("index-entry.schema.json")).read_text())
    assert "never the public" in schema["properties"]["repo"]["description"]


# -- MEDIUM-3: the public index is a server config key that reaches workers ------------------------------------------

def _load_cfg(tmp_path, data):
    import argparse
    from dockitchen.server import config as server_config
    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump({"instance": "team", "state_dir": str(tmp_path / "state"), **data}))
    return server_config.load(argparse.Namespace(config=str(p)))


def test_public_index_is_a_server_config_key(tmp_path, monkeypatch):
    from dockitchen import server
    from dockitchen.backends import env as backend_env
    from dockitchen.packs import index
    from dockitchen.server import config as server_config
    assert index.PUBLIC_ENV in backend_env.TUNING
    assert _load_cfg(tmp_path, {"packs": {"public_index": False}}).pack_public_index == "off"     # YAML's off
    assert _load_cfg(tmp_path, {"packs": {"public_index": "off"}}).pack_public_index == "off"
    mirror = "https://git.example.com/mirror/dockitchen-index.git"
    cfg = _load_cfg(tmp_path, {"packs": {"public_index": mirror}})
    assert server_config.packs_env(cfg)[index.PUBLIC_ENV] == mirror
    for bad in ("http://x.example.com/i.git", "relative/path", 3):
        with pytest.raises(ValueError, match="public_index"):
            _load_cfg(tmp_path, {"packs": {"public_index": bad}})
    monkeypatch.setenv(index.PUBLIC_ENV, "https://shell.example.com/left-over.git")
    server._set_plugins_env(cfg)
    assert backend_env.tuning()[index.PUBLIC_ENV] == mirror
    monkeypatch.setenv(index.PUBLIC_ENV, "https://shell.example.com/left-over.git")
    server._set_plugins_env(_load_cfg(tmp_path, {}))
    assert index.PUBLIC_ENV not in backend_env.tuning()               # a team server: never the shell's value
    monkeypatch.setenv(index.PUBLIC_ENV, "off")
    server._set_plugins_env(_load_cfg(tmp_path, {"laptop": True}))
    assert backend_env.tuning()[index.PUBLIC_ENV] == "off"            # a laptop keeps the variable


CHILD = """
import json, sys
from dockitchen.packs import PackError, index, pull
src = index.public_source()
out = {"public": src.url if src else ""}
try:
    pull.require_trusted(sys.argv[1])
    out["trusted"] = True
except PackError:
    out["trusted"] = False
print(json.dumps(out))
"""


def test_a_worker_honours_the_configured_public_index(tmp_path, monkeypatch):
    """A child process (a worker) gets the config's public index through env.TUNING: a mirror listing a pack makes
    its repo trusted there; `off` reads no public index at all."""
    import os
    import subprocess
    import sys
    from dockitchen import server
    from dockitchen.backends import env as backend_env
    from test_pack_index import PACK_ENTRY, index_repo
    url = "https://git.example.com/team/dockitchen-seo.git"
    _, mirror = index_repo(tmp_path, [dict(PACK_ENTRY, repo=url)], name="mirror")
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    monkeypatch.delenv("DOCKITCHEN_LAPTOP", raising=False)
    monkeypatch.delenv(pull.ALLOW_URLS_ENV, raising=False)
    monkeypatch.chdir(tmp_path)

    def child(public):
        server._set_plugins_env(_load_cfg(tmp_path, {"packs": {"public_index": public}}))
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "SYSTEMROOT", "TMPDIR", "DOCKITCHEN_SERVER")}
        env.update(backend_env.tuning())
        p = subprocess.run([sys.executable, "-c", CHILD, url], capture_output=True, text=True, env=env, timeout=120)
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout.strip().splitlines()[-1])
    assert child(str(mirror)) == {"public": str(mirror), "trusted": True}
    assert child("off") == {"public": "", "trusted": False}


# -- MEDIUM-4: the pack_fetched spool is the instance's own ----------------------------------------------------------

def test_each_instance_audits_an_entry_once_in_its_own_state(ws, tmp_path, monkeypatch):
    from dockitchen.server import db
    monkeypatch.setattr(db, "_sessionmaker", None)                  # a worker: no database, the rows wait
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    monkeypatch.delenv("DOCKITCHEN_LAPTOP", raising=False)
    monkeypatch.setenv(pull.ALLOW_URLS_ENV, json.dumps([str(ws["repo"])]))
    a, b = tmp_path / "a-state" / "packs", tmp_path / "b-state" / "packs"

    def rows(d):
        return [json.loads(f.read_text()) for f in sorted((d / packs.AUDIT_DIR).glob("*.json"))]
    assert fetch.cached("seo", ws["entry"].commit) is not None        # already in the shared cache (pack add)
    monkeypatch.setenv(packs.STATE_ENV, str(a))
    assert packs.root("seo") is not None
    assert [r["commit"] for r in rows(a)] == [ws["entry"].commit]   # cached, but this instance's first use
    assert packs.root("seo") is not None and len(rows(a)) == 1      # once per instance
    assert not list(fetch.cache_root().glob("**/*.json"))           # nothing in the shared cache
    monkeypatch.setenv(packs.STATE_ENV, str(b))
    _fresh()                                                          # instance b fetches it itself
    assert packs.root("seo") is not None and packs.root("seo") is not None
    assert len(rows(b)) == 1 and len(rows(a)) == 1                   # neither writes into the other's spool
    from dockitchen.server import audit
    seen = []
    monkeypatch.setattr(audit, "record", lambda s, action, account, **f: seen.append(f["commit"]))
    assert packs.audit_fetches(object()) == 1 and rows(b) == [] and len(rows(a)) == 1
    monkeypatch.setenv(packs.STATE_ENV, str(a))
    assert packs.audit_fetches(object()) == 1 and rows(a) == []
    assert packs.root("seo") is not None and rows(a) == []           # audited already: no second row


# -- MEDIUM-5: a persona added to an existing snapshot comes from the snapshot's commit -------------------------------

SECOND = "You review the second time round.\n"


def test_a_later_persona_comes_from_the_snapshots_commit(template_ws, tmp_path, gitcfg, monkeypatch, capsys):  # noqa: F811
    from dockitchen import workspace
    from dockitchen.engine.config import doc_paths
    from dockitchen.engine.steps import list_steps
    from dockitchen.packs import snapshot
    from dockitchen.packs.cli import main as pack_main
    from test_pack_pull import release
    from test_packs import MANIFEST
    workspace._load.cache_clear()
    man = {**MANIFEST, "contents": {**MANIFEST["contents"], "reviewers": ["seo-editor", "second"]}}
    repo = bare_repo(tmp_path, pack_files(**{"dockitchen.pack.yaml": yaml.safe_dump(man, sort_keys=False),
                                             "personas/reviewers/second.md": SECOND}))
    v1 = packs.install(str(repo), "v1", "seo", approved_by="Test Person").commit
    monkeypatch.chdir(template_ws["root"])
    monkeypatch.setenv(pull.CI_ENV, "1")
    code, out = _call(capsys, template_ws, "new", "demo", "--template", "seo:seo-post", "--input", "title=A title")
    assert code == 0, out
    base = doc_paths("demo").recipe / "packs" / "seo"
    assert snapshot.locked("demo", "seo")["commit"] == v1 and not (base / "personas" / "reviewers" / "second.md").exists()
    v2 = release(repo, "v2", **{"personas/reviewers/second.md": "A newer second reviewer.\n"})
    capsys.readouterr()
    assert pack_main(["update", "--yes"]) == 0 and packs.installed()["seo"].commit == v2
    with packs.reading("demo"):
        snapshot.take("demo", ["seo:reviewers/second"])
    assert (base / "personas" / "reviewers" / "second.md").read_text() == SECOND     # v1's, as locked.yaml says
    assert snapshot.locked("demo", "seo")["commit"] == v1

    # the snapshot's commit can't be had (not cached, the repo gone): refused, nothing mixed in
    (base / "personas" / "reviewers" / "second.md").unlink()
    fetch.rmtree(fetch.cache_dir("seo", v1))
    packs._FAILED.clear()
    repo.rename(repo.with_name("moved.git"))
    with packs.reading("demo"), pytest.raises(packs.PackError, match=f"{v1[:12]}.*pack use demo seo"):
        snapshot.take("demo", ["seo:reviewers/second"])
    assert not (base / "personas" / "reviewers" / "second.md").exists()
    code, out = _call(capsys, template_ws, "add", "demo", "review", "--reviewers", "seo:second")
    assert code == 0, out
    review = [s for s in list_steps("demo") if s.action == "review"][-1].id
    code, out = _call(capsys, template_ws, "run", "demo", review, responses=["<text>1. [low] \"x\" y</text>"])
    assert code != 0 and "pack use demo seo" in out and "Traceback" not in out
