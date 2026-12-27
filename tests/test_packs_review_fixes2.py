"""0.7 packs: the second, full code review's fixes. A document made from a pack template records the qualified name
(`seo:seo-post`); a lock entry's pinned commit is fetched only when the tag moved or was deleted, and only when an
advertised tag or branch reaches it; the public index is a server config key; the `pack_fetched` spool is the
instance's own; a snapshot's later persona comes from the commit its locked.yaml records; and the small ones."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from dockitchen import packs
from dockitchen.packs import fetch, lock, pull
from test_packs import _call, git, gitcfg  # noqa: F401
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
