"""A job the server has accepted and not yet started is `queued`, and it is live: everything that asks "is a job
running on this document?" counts it (one set, `jobs.LIVE`), so the document shows as running, a second change is
refused and the Jobs panel lists it. The job is held in `queued` by enqueuing it with no executor to start it."""
from __future__ import annotations

import pytest

from dockitchen import jobs
from dockitchen.app import docstate
from dockitchen.app.api import jobs as api
from dockitchen.identity import Requester

from .http import get, post, running
from .workspace import build_app_ws


@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    return build_app_ws(tmp_path_factory.mktemp("queuedws"))


@pytest.fixture(autouse=True)
def _env(ws, monkeypatch):
    for k, v in ws.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(ws.root))
    from dockitchen import workspace
    workspace._load.cache_clear()


@pytest.fixture
def queued(ws):
    """A queued draft job on a document, for the duration of a test."""
    doc = ws.docs_by_state["brief-only"]
    req = jobs.JobRequest(tool="draft", doc=doc, calls=[["status", doc]], files={},
                          requester=Requester("pat", "Pat", "pat@example.com", "app", "acct"), backend="fake",
                          estimate_calls=1, stop_on=1)
    job = jobs.enqueue(ws.root, req)
    yield doc, job
    import shutil
    shutil.rmtree(ws.root / jobs.DIR / job)


def test_the_live_set_is_queued_and_running():
    assert set(jobs.LIVE) == {"queued", "running"}


def test_a_queued_job_is_live_on_its_document(ws, queued):
    doc, job = queued
    assert jobs.status(job, ws.root)["status"] == "queued"
    assert jobs._live_on(ws.root / jobs.DIR, doc) == job


def test_docstate_shows_a_queued_job_as_running(ws, queued):
    doc, job = queued
    s = docstate.as_json(docstate.state(doc))
    assert s["key"] == "running" and s["job"]["job"] == job


def test_the_jobs_listing_has_the_queued_job_first_and_live(ws, queued):
    doc, job = queued
    rows = api.listing(ws.root)
    assert rows[0]["job"] == job and rows[0]["status"] == "queued" and rows[0]["live"] is True
    assert api.detail(rows[0], ws.root) == "Waiting to start"


def test_delete_is_refused_while_a_job_is_queued_as_while_it_runs(ws, queued):
    doc, job = queued
    with running(ws.root) as app:
        r = post(app, f"/api/docs/{doc}/delete")
        assert (r.status, r.json()["error"]) == (409, f"A job is still running on {doc}.")


def test_a_second_change_is_refused_with_the_first_jobs_409(ws, queued):
    doc, job = queued
    with running(ws.root) as app:
        r = post(app, f"/api/docs/{doc}/draft")
        assert r.status == 409 and r.json() == {"error": f"job {job} is still running on {doc}", "job": job}
        assert get(app, f"/api/docs/{doc}/state").json()["key"] == "running"
