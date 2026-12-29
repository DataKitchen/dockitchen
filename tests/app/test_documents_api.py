"""The Documents table's API (Step 2.5, Task 3): the listing with each document's state, delete, a published document
refused, a broken document listed with its problem, and that listing writes nothing."""
from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from .http import get, post, running
from .workspace import build_app_ws

NAMES = {"brief-only", "draft-ready", "waiting-picks", "two-versions", "published", "alpha"}


@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    return build_app_ws(tmp_path_factory.mktemp("docsapi"))


@pytest.fixture(autouse=True)
def _env(ws, monkeypatch):
    """The suite's autouse fixtures clear the environment for every test: put the workspace's back."""
    for k, v in ws.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(ws.root))
    from dockitchen import workspace
    workspace._load.cache_clear()


@pytest.fixture(scope="module")
def app(ws):
    with running(ws.root) as a:
        yield a


def listing(app) -> dict:
    r = get(app, "/api/documents")
    assert r.status == 200, r.text
    assert r.header("Cache-Control") == "no-store"
    return r.json()


def by_doc(app) -> dict:
    return {d["doc"]: d for d in listing(app)["documents"]}


def snapshot(root) -> dict:
    out = {}
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".dockitchen", ".git")]
        for f in files:
            p = os.path.join(dirpath, f)
            out[p] = os.stat(p).st_mtime_ns
    return out


def porcelain(root) -> str:
    return subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, check=True).stdout


def test_listing_writes_nothing(app, ws):
    before, status = snapshot(ws.root), porcelain(ws.root)
    for _ in range(3):
        assert listing(app)["documents"]
    assert snapshot(ws.root) == before
    assert porcelain(ws.root) == status == ""


def test_lists_every_document_with_state(app, ws):
    out = listing(app)
    docs = {d["doc"]: d for d in out["documents"]}
    assert set(docs) == NAMES
    want = {"brief-only": ("brief", "Brief only"), "draft-ready": ("draft", "Draft ready"),
            "waiting-picks": ("picks", "Waiting for your picks"), "two-versions": ("versions", "2 versions"),
            "published": ("published", "Published")}
    for doc, (key, word) in want.items():
        d = docs[doc]
        assert (d["key"], d["word"]) == (key, word), doc
        assert d["title"] and d["guide"] and d["problem"] is None
        assert d["template"] == "post" and d["template_label"]
    assert docs["brief-only"]["title"] == "Brief only"           # not the brief's `<!-- template -->` first line
    assert docs["brief-only"]["last_step"] is None and docs["brief-only"]["words"] is None
    ready = docs["draft-ready"]
    assert ready["last_step"]["id"] == "s001" and ready["words"] > 0 and ready["changed_at"]
    assert docs["published"]["published"]["label"] and docs["published"]["deletable"] is False
    assert ready["deletable"] is True
    assert {"name": "post", "label": docs["draft-ready"]["template_label"]} in out["templates"]
    assert {t["name"] for t in out["templates"]} >= {"post", "notes"}
    assert "site_url" in out


def test_newest_change_first(app):
    rows = listing(app)["documents"]
    stamps = [d["changed_at"] for d in rows if d["changed_at"]]
    from datetime import datetime
    times = [datetime.fromisoformat(s) for s in stamps]
    assert times == sorted(times, reverse=True)
    assert [d["changed_at"] for d in rows][:len(stamps)] == stamps      # documents without a change time sort last


def test_delete_unpublished(app, ws):
    shutil.copytree(ws.root / "docs" / "brief-only", ws.root / "docs" / "scratch")
    assert "scratch" in by_doc(app)
    r = post(app, "/api/docs/scratch/delete")
    assert r.status == 200, r.text
    assert r.json()["deleted"] == "scratch"
    assert not (ws.root / "docs" / "scratch").exists()
    assert "scratch" not in by_doc(app)


def test_delete_published_refused_409(app, ws):
    r = post(app, "/api/docs/published/delete")
    assert r.status == 409
    assert r.json()["error"] == "Published documents cannot be deleted"
    assert (ws.root / "docs" / "published").is_dir()


def test_delete_needs_the_csrf_header(app, ws):
    from .http import cookie, request
    r = request(app.port, "POST", "/api/docs/draft-ready/delete",
                {**cookie(app), "Origin": f"http://127.0.0.1:{app.port}", "Content-Type": "application/json"}, "{}")
    assert r.status == 403
    assert (ws.root / "docs" / "draft-ready").is_dir()


def test_delete_bad_name_400(app):
    assert post(app, "/api/docs/--yes/delete").status == 400


def test_broken_document_listed_with_problem(app, ws):
    shutil.copytree(ws.root / "docs" / "draft-ready", ws.root / "docs" / "broken-one")
    (ws.root / "docs" / "broken-one" / "state.yaml").write_text("a: [unclosed\n")
    try:
        docs = by_doc(app)
        b = docs["broken-one"]
        assert b["key"] == "broken" and b["word"] == "Can't read"
        assert "state.yaml" in b["problem"]
        assert b["guide"].startswith("Can't read this document: ")
        assert {"draft-ready", "published", "brief-only"} <= set(docs)      # the others still list
        assert docs["draft-ready"]["problem"] is None
    finally:
        shutil.rmtree(ws.root / "docs" / "broken-one")


def _claim(ws, doc: str, who: str):
    import datetime as dt
    f = ws.root / ".claims" / f"{doc}.yaml"
    f.parent.mkdir(exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    f.write_text(f"who: {who}\nsince: {now.isoformat()}\nexpires: {(now + dt.timedelta(hours=2)).isoformat()}\n")
    return f


def test_delete_refused_while_a_job_runs(app, ws, monkeypatch):
    shutil.copytree(ws.root / "docs" / "brief-only", ws.root / "docs" / "busy")
    try:
        from dockitchen import jobs
        real = jobs.list_jobs
        monkeypatch.setattr(jobs, "list_jobs", lambda root, *a, **k: [*real(root, *a, **k),
                                                                       {"id": "j1", "doc": "busy", "tool": "draft", "status": "running"}])
        d = by_doc(app)["busy"]
        assert d["deletable"] is False and d["delete_block"] == "A job is still running on busy."
        r = post(app, "/api/docs/busy/delete")
        assert (r.status, r.json()["error"]) == (409, "A job is still running on busy.")
        assert (ws.root / "docs" / "busy").is_dir()
    finally:
        shutil.rmtree(ws.root / "docs" / "busy")


def test_delete_refused_when_someone_else_claimed_it(app, ws):
    shutil.copytree(ws.root / "docs" / "brief-only", ws.root / "docs" / "claimed")
    claim = _claim(ws, "claimed", "sam")
    try:
        assert by_doc(app)["claimed"]["delete_block"] == "sam is working on claimed."
        r = post(app, "/api/docs/claimed/delete")
        assert (r.status, r.json()["error"]) == (409, "sam is working on claimed.")
        assert (ws.root / "docs" / "claimed").is_dir()
        claim.write_text(claim.read_text().replace("who: sam", "who: pat"))        # a claim by you does not block
        assert by_doc(app)["claimed"]["delete_block"] is None
        r = post(app, "/api/docs/claimed/delete")
        assert r.status == 200 and isinstance(r.json()["warnings"], list)
        assert not (ws.root / "docs" / "claimed").exists()
    finally:
        claim.unlink(missing_ok=True)
        shutil.rmtree(ws.root / "docs" / "claimed", ignore_errors=True)


# ---------- paging (0.5.4) ----------

def page_of(app, query: str) -> dict:
    r = get(app, "/api/documents?" + query)
    assert r.status == 200, r.text
    return r.json()


def test_paging_slices_newest_first_and_counts(app):
    every = [d["doc"] for d in listing(app)["documents"]]
    assert len(every) == 6
    p1 = page_of(app, "per=10&page=1")
    assert [d["doc"] for d in p1["documents"]] == every
    assert (p1["total"], p1["all"], p1["page"], p1["per"], p1["pages"]) == (6, 6, 1, 10, 1)
    # the same order, split: a page of 10 is the API's smallest, so ask the slicer directly for pages of 4
    from dockitchen.app.api import documents
    rows = documents.listing({"per": 4, "page": 2, "q": "", "template": "", "published": ""})
    assert [d["doc"] for d in rows["documents"]] == every[4:] and rows["pages"] == 2 and rows["page"] == 2
    late = documents.listing({"per": 4, "page": 9, "q": "", "template": "", "published": ""})
    assert late["page"] == 2 and [d["doc"] for d in late["documents"]] == every[4:]   # past the end: the last page


def test_paging_filters_on_the_server(app, ws):
    names = ws.docs_by_state
    hit = page_of(app, "per=10&q=BRIEF%20only")
    assert [d["doc"] for d in hit["documents"]] == [names["brief-only"]] and (hit["total"], hit["all"]) == (1, 6)
    pub = page_of(app, "per=10&published=yes")
    assert [d["doc"] for d in pub["documents"]] == [names["published"]]
    assert page_of(app, "per=10&published=no")["total"] == 5
    assert page_of(app, "per=10&template=notes")["total"] == 0
    assert page_of(app, "per=10&template=post")["total"] == 6
    empty = page_of(app, "per=10&q=zzz-nothing")
    assert empty["documents"] == [] and empty["pages"] == 1 and empty["page"] == 1


def test_only_the_page_gets_the_slow_fields(app, monkeypatch):
    from dockitchen.app.api import documents
    asked = []
    monkeypatch.setattr(documents, "_unpublish_choices", lambda doc: asked.append(doc) or [])
    documents.listing({"per": 10, "page": 1, "q": "zzz-nothing", "template": "", "published": ""})
    assert asked == []                                  # nothing on the page: no unpublish lookups at all


@pytest.mark.parametrize("query", ["per=7", "per=x", "per=10&page=x", "per=10&published=maybe"])
def test_paging_refuses_bad_arguments(app, query):
    assert get(app, "/api/documents?" + query).status == 400


# ---------- 0.7.1: the page sorts and filters on list keys, builds states for its rows only ----------

QUERIES = [{"per": per, "page": at, "q": "", "template": tpl, "published": pub}
           for per in (1, 2, 4, 10) for at in (1, 2, 3, 9) for tpl in ("", "post", "notes") for pub in ("", "yes", "no")]


def _expected(every: dict, query: dict) -> dict:
    """What the page must answer: the whole listing (every row's full state), filtered and sliced as before 0.7.1."""
    from dockitchen.app.api import documents
    rows = [r for r in every["documents"]
            if documents._matches(r, "", query["template"], query["published"])]
    per = query["per"]
    pages = max(1, -(-len(rows) // per))
    at = min(max(1, query["page"]), pages)
    return {"templates": every["templates"], "total": len(rows), "all": len(every["documents"]), "page": at,
            "per": per, "pages": pages, "documents": rows[(at - 1) * per: at * per]}


@pytest.fixture
def unpublished(ws):
    """A copy of `published` whose every publish is marked unpublished (a published row and an unpublished one)."""
    import json
    src, to = ws.root / "docs" / "published", ws.root / "docs" / "was-published"
    shutil.copytree(src, to)
    f = to / "published.json"
    recs = json.loads(f.read_text())
    f.write_text(json.dumps({k: {**v, "unpublished": {"by": "pat", "at": "2026-12-01T00:00:00+00:00"}}
                             for k, v in recs.items()}))
    yield "was-published"
    shutil.rmtree(to)


def test_pages_answer_what_the_whole_listing_says(app, unpublished):
    from dockitchen.app.api import documents
    every = documents.listing(None)
    rows = {d["doc"]: d for d in every["documents"]}
    assert rows[unpublished]["published"] is None and rows["published"]["published"] is not None
    for query in QUERIES:
        assert documents.listing(query) == _expected(every, query), query
    for query in ("per=10&page=1", "per=25&page=1&published=yes", "per=10&page=2&published=no", "per=50&template=post"):
        got = page_of(app, query)
        got.pop("site_url")
        args = documents._page_args(dict(p.split("=") for p in query.split("&")))
        assert got == _expected(listing(app), args), query


def test_page_builds_full_states_for_its_rows_only(app, monkeypatch):
    from dockitchen.app import docstate
    from dockitchen.app.api import documents
    built = []
    real = docstate.state
    monkeypatch.setattr(docstate, "state", lambda doc, **k: built.append(doc) or real(doc, **k))
    out = documents.listing({"per": 2, "page": 2, "q": "", "template": "", "published": ""})
    assert sorted(built) == sorted(d["doc"] for d in out["documents"]) and len(built) == 2
    built.clear()
    documents.listing({"per": 2, "page": 1, "q": "brief", "template": "", "published": ""})
    assert len(built) == out["all"]                     # a title search reads every title: the full states


def test_a_row_the_keys_misread_falls_back_to_the_full_listing(app, monkeypatch):
    from dockitchen.app import docstate
    from dockitchen.app.api import documents
    every = documents.listing(None)
    real = docstate.list_keys
    monkeypatch.setattr(docstate, "list_keys", lambda doc: {**real(doc), "changed_at": "1999-01-01T00:00+00:00"})
    query = {"per": 2, "page": 1, "q": "", "template": "", "published": ""}
    assert documents.listing(query) == _expected(every, query)


def test_list_keys_match_the_state(app, ws, unpublished):
    from dockitchen.app import docstate
    shutil.copytree(ws.root / "docs" / "draft-ready", ws.root / "docs" / "broken-two")
    (ws.root / "docs" / "broken-two" / "published.json").write_text("{not json")
    try:
        from dockitchen.engine.template_cli import _docs
        for doc in _docs():
            s, k = docstate.state(doc), docstate.list_keys(doc)
            assert k == {"changed_at": s.changed_at, "template": s.template, "published": s.published is not None,
                         "broken": s.key == "broken"}, doc
        assert docstate.list_keys("broken-two")["broken"] is True
    finally:
        shutil.rmtree(ws.root / "docs" / "broken-two")


def test_a_change_by_another_process_shows_on_the_next_request(app, ws, monkeypatch):
    """The quick cache check (docstate: the change stamp and the watcher's generation) must not hide a write by a
    `dockitchen` command in another process (the CLI, a job's worker): it shows on the very next request."""
    import sys
    from dockitchen.app import docstate
    monkeypatch.setattr(docstate, "RACY_NS", 0)        # keep states of files written a moment ago: the quick path runs
    monkeypatch.setattr(docstate, "changed", lambda: None)     # the watcher sees nothing: only the stamp can tell
    shutil.copytree(ws.root / "docs" / "draft-ready", ws.root / "docs" / "outside")
    try:
        assert by_doc(app)["outside"]["key"] == "draft"
        before = docstate._cache_stats["quick"]
        assert by_doc(app)["outside"]["key"] == "draft"
        assert docstate._cache_stats["quick"] > before      # served by the quick check: nothing was signed
        env = {**os.environ, **ws.env, "DOCKITCHEN_WORKSPACE": str(ws.root)}
        p = subprocess.run([sys.executable, "-m", "dockitchen", "publish", "outside", "--to", "page"], cwd=ws.root,
                           env=env, capture_output=True, text=True)
        assert p.returncode == 0, p.stdout + p.stderr
        row = by_doc(app)["outside"]                    # at once, and not thanks to the watcher (it is muted)
        assert row["key"] == "published" and row["published"] is not None
        assert page_of(app, "per=10&published=yes")["total"] == 2
    finally:
        shutil.rmtree(ws.root / "docs" / "outside")


def test_a_hand_edit_shows_once_the_watcher_sees_it(app, ws, monkeypatch):
    """A file changed by no `dockitchen` command (an editor, a `git pull`): the watcher moves the generation before it
    tells the page to refetch, so the refetch shows it."""
    import json
    from dockitchen.app import docstate
    monkeypatch.setattr(docstate, "RACY_NS", 0)
    shutil.copytree(ws.root / "docs" / "published", ws.root / "docs" / "hand-edit")
    try:
        assert by_doc(app)["hand-edit"]["key"] == "published"
        f = ws.root / "docs" / "hand-edit" / "published.json"
        f.write_text(json.dumps({k: {**v, "unpublished": {"by": "pat"}} for k, v in json.loads(f.read_text()).items()}))
        docstate.changed()                              # what the watcher does when its scan sees the file change
        row = by_doc(app)["hand-edit"]
        assert row["published"] is None and row["unpublish"] == []
    finally:
        shutil.rmtree(ws.root / "docs" / "hand-edit")


def test_unpublish_choices_are_kept_until_the_document_changes(app, ws, unpublished, monkeypatch):
    """0.7.2: a row's Unpublish choices are kept like its state (they were most of a warm whole listing), and a change
    to the document's published.json (an unpublish, a publish) is seen on the next call."""
    import json
    from dockitchen import unpublish
    from dockitchen.app import docstate
    monkeypatch.setattr(docstate, "RACY_NS", 0)        # keep values of files written a moment ago
    asked = []
    real = unpublish.choices
    monkeypatch.setattr(unpublish, "choices", lambda doc: asked.append(doc) or real(doc))
    docstate.clear_cache()
    first = docstate.unpublish_choices(unpublished)
    assert docstate.unpublish_choices(unpublished) == first and asked == [unpublished]
    f = ws.root / "docs" / unpublished / "published.json"
    recs = json.loads(f.read_text())
    f.write_text(json.dumps({k: {kk: vv for kk, vv in v.items() if kk != "unpublished"} for k, v in recs.items()}))
    docstate.changed()                                 # what serve's watcher does on a hand edit
    docstate.unpublish_choices(unpublished)
    assert asked == [unpublished, unpublished]


def test_unpublish_choices_never_raise(app, monkeypatch):
    from dockitchen import unpublish
    from dockitchen.app import docstate
    docstate.clear_cache()
    monkeypatch.setattr(unpublish, "choices", lambda doc: 1 / 0)
    assert docstate.unpublish_choices("published") == []
