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
