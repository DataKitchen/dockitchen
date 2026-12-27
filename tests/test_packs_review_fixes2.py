"""0.7 packs: the second, full code review's fixes. A document made from a pack template records the qualified name
(`seo:seo-post`); a lock entry's pinned commit is fetched only when the tag moved or was deleted, and only when an
advertised tag or branch reaches it; the public index is a server config key; the `pack_fetched` spool is the
instance's own; a snapshot's later persona comes from the commit its locked.yaml records; and the small ones."""
from __future__ import annotations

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
