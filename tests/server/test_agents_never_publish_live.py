"""0.6.2: agents never publish live, on a server. MCP's `request_publish` makes a draft only; asking it for a live one
(`draft: false`), for a destination that cannot hold a draft, or for a change to a post that is live is refused with a
message that a person must publish it from the app, and written to the audit log (`publish_refused`). MCP's
`unpublish` of a live post is refused the same way (`unpublish_refused`). The app's Publish box (a person) still
publishes live, and a personal access token (what a plugin that cannot sign in uses) cannot reach the app's routes."""
from __future__ import annotations

import pytest
import yaml
from sqlalchemy import select

from app.http import post, request
from dockitchen import live_gate, mcp_tools, portable
from dockitchen.server.models import AuditRecord
from server.mcp_helpers import Raw, token_for

from .test_publish_in_serve import DOC, job_rows, signed_in, version_of, wait_done

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")


def with_website(s) -> None:
    ws = s["cfg"].workspace
    (ws / "site").mkdir(exist_ok=True)
    (ws / "org" / "destinations" / "web.yaml").write_text(yaml.safe_dump(
        {"name": "web", "label": "Web", "runs": "local", "how": "website",
         "settings": {"draft": "false", "page_url": "https://example.com/pages/{slug}/"}}))


def front(s, slug: str) -> dict:
    text = (s["cfg"].workspace / "site" / "pages" / f"{slug}.md").read_text()
    return yaml.safe_load(text.split("---\n", 2)[1])


def audits(s, action: str) -> list:
    with s["app"].state.sessionmaker() as d:
        return list(d.scalars(select(AuditRecord).where(AuditRecord.action == action)))


def mcp(s, name: str, **args) -> dict:
    raw = Raw(s["url"], token_for(s))
    try:
        raw.initialize()
        if "version" in mcp_tools.TOOLS[name].input_schema["properties"]:
            args.setdefault("version", version_of(signed_in(s)))
        return raw.tool(name, **args)
    finally:
        raw.close()


def text_of(res: dict) -> str:
    return " ".join(c.get("text", "") for c in res.get("content") or []) + str(res.get("structuredContent") or "")


def test_mcp_request_publish_makes_a_draft(served):
    s = served()
    with_website(s)
    res = mcp(s, "request_publish", doc=DOC, target="web", settings={"slug": "from-chat"})
    assert not res.get("isError"), res
    row = wait_done(s)
    assert (row.tool, row.status, row.via) == ("publish", "done", "mcp"), row.error
    assert front(s, "from-chat")["draft"] is True
    a, = audits(s, "publish")
    assert a.fields["via"] == "mcp" and a.fields["draft"] is True


def test_mcp_request_publish_live_is_refused_and_audited(served):
    s = served()
    with_website(s)
    res = mcp(s, "request_publish", doc=DOC, target="web", settings={"slug": "live-please", "draft": "false"})
    assert res.get("isError"), res
    assert live_gate.LIVE_REFUSED in text_of(res)
    assert job_rows(s) == []
    assert not (s["cfg"].workspace / "site" / "pages" / "live-please.md").exists()
    a, = audits(s, "publish_refused")
    assert (a.fields["doc"], a.fields["target"], a.fields["via"]) == (DOC, "web", "mcp")
    assert a.user_id == "owner" and a.fields["reason"]


def test_mcp_request_publish_to_a_destination_without_drafts_is_refused(served):
    s = served()
    res = mcp(s, "request_publish", doc=DOC, target="page", settings={"slug": "a-file"})
    assert res.get("isError") and "cannot hold a draft" in text_of(res), res
    assert job_rows(s) == []
    assert not (s["cfg"].workspace / "out" / "a-file.md").exists()
    assert [a.fields["target"] for a in audits(s, "publish_refused")] == ["page"]


def test_mcp_request_publish_never_changes_a_live_post(served):
    s = served()
    with_website(s)
    app = signed_in(s)
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "web", "version": version_of(app), "notes": "slug: kept"})
    assert r.status == 200, r.text
    assert wait_done(s).status == "done"
    assert "draft" not in front(s, "kept")                   # the person's publish from the app is live
    res = mcp(s, "request_publish", doc=DOC, target="web", settings={"slug": "kept"})
    assert res.get("isError") and "is live" in text_of(res), res
    assert "draft" not in front(s, "kept")
    assert len(audits(s, "publish_refused")) == 1


def test_mcp_unpublish_of_a_live_post_is_refused_and_audited(served):
    s = served()
    with_website(s)
    app = signed_in(s)
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "web", "version": version_of(app), "notes": "slug: stays"})
    assert r.status == 200 and wait_done(s).status == "done", r.text
    before = len(job_rows(s))
    res = mcp(s, "unpublish", doc=DOC, target="web")
    assert res.get("isError") and live_gate.UNPUBLISH_REFUSED in text_of(res), res
    assert len(job_rows(s)) == before
    assert "draft" not in front(s, "stays")
    a, = audits(s, "unpublish_refused")
    assert (a.fields["doc"], a.fields["target"], a.fields["via"]) == (DOC, "web", "mcp")


def test_mcp_unpublish_of_its_own_draft_works(served):
    s = served()
    with_website(s)
    assert not mcp(s, "request_publish", doc=DOC, target="web", settings={"slug": "mine"}).get("isError")
    assert wait_done(s).status == "done"
    res = mcp(s, "unpublish", doc=DOC, target="web")
    assert not res.get("isError"), res
    row = wait_done(s)
    assert (row.tool, row.status) == ("unpublish", "done"), row.error


def test_the_app_publish_box_still_publishes_live(served):
    s = served()
    with_website(s)
    app = signed_in(s)
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "web", "version": version_of(app), "notes": "slug: by-hand"})
    assert r.status == 200, r.text
    row = wait_done(s)
    assert (row.status, row.via) == ("done", "app"), row.error
    assert "draft" not in front(s, "by-hand")
    r = post(app, f"/api/docs/{DOC}/unpublish", {"target": "web"})
    assert r.status == 200, r.text
    assert wait_done(s).status == "done"
    assert front(s, "by-hand")["draft"] is True


def test_a_token_cannot_reach_the_app_publish_route(served):
    """The plugin's server API is /mcp; a bearer token (OAuth or personal) is not a session, so the person's routes
    refuse it."""
    s = served()
    with_website(s)
    for token in (s["pat"](), token_for(s)):
        r = request(s["port"], "POST", f"/api/docs/{DOC}/publish",
                    {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                     "Origin": f"http://127.0.0.1:{s['port']}"}, '{"target": "web"}')
        assert r.status in (401, 403), r.text
    assert job_rows(s) == [] and not list(s["cfg"].workspace.glob("site/pages/*.md"))
