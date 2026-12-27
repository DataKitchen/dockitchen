"""0.5.2: Unpublish inside `serve`. The Documents table offers it only for a document published to a destination that
can unpublish; asking runs an `unpublish` job for the signed-in account with an `unpublish` audit row (from the app and
from MCP); afterwards the document shows as not published and offers no Unpublish. The `unpublished` notification
goes only to a `notify:` rule that lists it."""
from __future__ import annotations

import dataclasses
import time

import pytest
import yaml
from sqlalchemy import select

from app.http import get, post
from dockitchen import mcp_tools, notify, portable
from dockitchen.server.models import AuditRecord
from server.mcp_helpers import Raw, token_for

from .test_publish_in_serve import DOC, signed_in, version_of, wait_done

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")


def with_website(s) -> None:
    """A `web` destination (the bundled website publisher) in the served workspace, and its site folder."""
    ws = s["cfg"].workspace
    (ws / "site").mkdir(exist_ok=True)
    (ws / "org" / "destinations" / "web.yaml").write_text(yaml.safe_dump(
        {"name": "web", "label": "Web", "runs": "local", "how": "website",
         "settings": {"page_url": "https://example.com/pages/{slug}/"}}))


def row(app, doc=DOC) -> dict:
    r = get(app, "/api/documents")
    assert r.status == 200, r.text
    return next(d for d in r.json()["documents"] if d["doc"] == doc)


def published_to_web(s, app) -> None:
    with_website(s)
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "web", "version": version_of(app), "notes": "slug: gone-soon"})
    assert r.status == 200, r.text
    assert wait_done(s).status == "done"


def test_unpublish_from_the_documents_table(served):
    s = served()
    app = signed_in(s)
    assert row(app, "published")["unpublish"] == []          # published to `page` (a file): it cannot unpublish
    assert row(app)["unpublish"] == []                       # not published at all
    published_to_web(s, app)
    choice, = row(app)["unpublish"]
    assert (choice["target"], choice["label"]) == ("web", "Web")
    r = post(app, f"/api/docs/{DOC}/unpublish", {"target": "page"})
    assert r.status == 409 and "cannot be unpublished from page" in r.text
    r = post(app, f"/api/docs/{DOC}/unpublish", {"target": "web"})
    assert r.status == 200, r.text
    job = r.json()["job"]
    done = wait_done(s)
    assert (done.id, done.tool, done.status, done.requester_id, done.via) == (job, "unpublish", "done", "owner", "app")
    page = s["cfg"].workspace / "site" / "pages" / "gone-soon.md"
    assert "\ndraft: true\n---\n" in page.read_text()        # the file is kept, as a draft
    after = row(app)
    assert after["published"] is None and after["unpublish"] == [] and after["deletable"] is True
    with s["app"].state.sessionmaker() as d:
        audits = list(d.scalars(select(AuditRecord).where(AuditRecord.action == "unpublish")))
    assert len(audits) == 1 and audits[0].user_id == "owner"
    f = audits[0].fields
    assert (f["doc"], f["target"], f["via"], f["job"]) == (DOC, "web", "app", job)
    hist = get(app, f"/api/docs/{DOC}/publish").json()["history"]
    assert [h.get("unpublished", False) for h in hist[:2]] == [True, False]    # the unpublish, then the publish
    assert hist[0]["by"]


def test_unpublish_from_mcp(served):
    """0.6.5: MCP takes down the live post it published, audited as the agent's (test_agent_live_publish.py; with
    `publish: agents_live: false` only a draft)."""
    s = served()
    app = signed_in(s)
    with_website(s)
    raw = Raw(s["url"], token_for(s))
    try:
        raw.initialize()
        pub = {"doc": DOC, "target": "web", "settings": {"slug": "a-post"}}
        if "version" in mcp_tools.TOOLS["request_publish"].input_schema["properties"]:
            pub["version"] = version_of(app)
        assert not raw.tool("request_publish", **pub).get("isError")
        assert wait_done(s).status == "done"
        args = {"doc": DOC, "target": "web"}
        if "version" in mcp_tools.TOOLS["unpublish"].input_schema["properties"]:
            args["version"] = version_of(app)
        res = raw.tool("unpublish", **args)
        assert not res.get("isError"), res["structuredContent"]
        assert res["structuredContent"]["job"]
    finally:
        raw.close()
    done = wait_done(s)
    assert (done.tool, done.status, done.via) == ("unpublish", "done", "mcp")
    with s["app"].state.sessionmaker() as d:
        audits = list(d.scalars(select(AuditRecord).where(AuditRecord.action == "unpublish_live_by_agent")))
    assert [(a.fields["doc"], a.fields["target"], a.fields["via"]) for a in audits] == [(DOC, "web", "mcp")]


def _posted(monkeypatch) -> list:
    got = []
    monkeypatch.setenv("OPS_HOOK", "https://hooks.example.com/services/T0SECRET")
    monkeypatch.setattr(notify, "_post", lambda url, body: got.append(body))
    return got


def _wait(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end and not cond():
        time.sleep(0.05)
    return cond()


@pytest.mark.parametrize("listed", [True, False])
def test_unpublished_is_sent_only_to_a_rule_that_lists_it(served, monkeypatch, listed):
    got = _posted(monkeypatch)
    s = served()
    ex = s["app"].state.executor
    events = ["unpublished"] if listed else ["job_failed", "publish"]
    ex.cfg = dataclasses.replace(ex.cfg, notify=({"on": events, "kind": "slack", "secret": "OPS_HOOK"},))
    app = signed_in(s)
    published_to_web(s, app)
    assert post(app, f"/api/docs/{DOC}/unpublish", {"target": "web"}).status == 200
    assert wait_done(s).status == "done"
    if listed:
        assert _wait(lambda: got)
        (body,) = got
        text = body["text"]
        assert DOC in text and "Web" in text and "https://example.com/pages/gone-soon/" in text
        assert "unpublished" in text and "the file is kept" in text and "T0SECRET" not in text
    else:
        time.sleep(1.0)
        assert got == []


def test_api_409_when_head_ambiguous(served):
    """Two live publishes to one destination, different files, and no `head` in the request: the caller must pick."""
    import json
    s = served()
    app = signed_in(s)
    published_to_web(s, app)
    p = s["cfg"].workspace / "docs" / DOC / "published.json"
    data = json.loads(p.read_text())
    first = next(k for k in data if k.startswith("website"))
    data[first + "@v2"] = {**data[first], "head": "v2", "path": "pages/other.md", "at": "2026-12-21T09:00:00+00:00"}
    p.write_text(json.dumps(data))
    r = post(app, f"/api/docs/{DOC}/unpublish", {"target": "web"})
    assert r.status == 409, r.text
    assert "was published to web more than once. Pick which one to unpublish." in r.text
