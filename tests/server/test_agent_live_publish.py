"""Agents and live publishing on a server.

0.6.5 (the default): MCP's `request_publish` publishes live, `unpublish` takes a live post down, and each records the
agent (`mcp`) and the signed-in person: in published.json, in the Publish box history ("by Owner via agent") and in
the audit log (`publish_live_by_agent`, `unpublish_live_by_agent`). An explicit `draft: true` still makes a draft.

With `publish: agents_live: false` (the server config or the workspace file), 0.6.2's gate, unchanged: MCP's
`request_publish` makes a draft only; asking it for a live one (`draft: false`), for a destination that cannot hold a
draft, or for a change to a post that is live is refused with a message that a person must publish it from the app,
and written to the audit log (`publish_refused`). MCP's `unpublish` of a live post is refused the same way
(`unpublish_refused`). The app's Publish box (a person) still publishes live, and a personal access token (what a
plugin that cannot sign in uses) cannot reach the app's routes."""
from __future__ import annotations

import pytest
import yaml
from sqlalchemy import select

import json

from app.http import get, post, request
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
        if "version" in mcp_tools.TOOLS[name].input_schema["properties"] and "version" not in args:
            args["version"] = version_of(signed_in(s))      # an app read: it clears the workspace cache
        return raw.tool(name, **args)
    finally:
        raw.close()


def text_of(res: dict) -> str:
    return " ".join(c.get("text", "") for c in res.get("content") or []) + str(res.get("structuredContent") or "")


# ---- `publish: agents_live: false` in the server config: 0.6.2's gate, exactly as it was

def test_mcp_request_publish_makes_a_draft(served):
    s = served(agents_live=False)
    with_website(s)
    res = mcp(s, "request_publish", doc=DOC, target="web", settings={"slug": "from-chat"})
    assert not res.get("isError"), res
    row = wait_done(s)
    assert (row.tool, row.status, row.via) == ("publish", "done", "mcp"), row.error
    assert front(s, "from-chat")["draft"] is True
    a, = audits(s, "publish")
    assert a.fields["via"] == "mcp" and a.fields["draft"] is True


def test_mcp_request_publish_live_is_refused_and_audited(served):
    s = served(agents_live=False)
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
    s = served(agents_live=False)
    res = mcp(s, "request_publish", doc=DOC, target="page", settings={"slug": "a-file"})
    assert res.get("isError") and "cannot hold a draft" in text_of(res), res
    assert job_rows(s) == []
    assert not (s["cfg"].workspace / "out" / "a-file.md").exists()
    assert [a.fields["target"] for a in audits(s, "publish_refused")] == ["page"]


def test_mcp_request_publish_never_changes_a_live_post(served):
    s = served(agents_live=False)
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
    s = served(agents_live=False)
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
    s = served(agents_live=False)
    with_website(s)
    assert not mcp(s, "request_publish", doc=DOC, target="web", settings={"slug": "mine"}).get("isError")
    assert wait_done(s).status == "done"
    res = mcp(s, "unpublish", doc=DOC, target="web")
    assert not res.get("isError"), res
    row = wait_done(s)
    assert (row.tool, row.status) == ("unpublish", "done"), row.error


def test_the_app_publish_box_still_publishes_live(served):
    s = served(agents_live=False)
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
    s = served(agents_live=False)
    with_website(s)
    for token in (s["pat"](), token_for(s)):
        r = request(s["port"], "POST", f"/api/docs/{DOC}/publish",
                    {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                     "Origin": f"http://127.0.0.1:{s['port']}"}, '{"target": "web"}')
        assert r.status in (401, 403), r.text
    assert job_rows(s) == [] and not list(s["cfg"].workspace.glob("site/pages/*.md"))


# ---- 0.6.5, the default: agents publish live, and the record says who

def published(s) -> dict:
    p = s["cfg"].workspace / "docs" / DOC / "published.json"
    return json.loads(p.read_text()) if p.is_file() else {}


def history(s) -> list[dict]:
    return get(signed_in(s), f"/api/docs/{DOC}/publish").json()["history"]


def test_mcp_request_publish_goes_live_and_records_the_agent(served):
    s = served()
    with_website(s)
    res = mcp(s, "request_publish", doc=DOC, target="web", settings={"slug": "from-chat"})
    assert not res.get("isError"), res
    assert res["structuredContent"]["draft"] is False
    row = wait_done(s)
    assert (row.tool, row.status, row.via) == ("publish", "done", "mcp"), row.error
    assert "draft" not in front(s, "from-chat")                    # live: on the site
    rec = published(s)["website"]
    assert "draft" not in rec
    assert rec["agent"] == {"name": "mcp", "for": "Owner", "step": rec["step"]}
    a, = audits(s, "publish_live_by_agent")
    assert (a.fields["doc"], a.fields["target"], a.fields["via"]) == (DOC, "web", "mcp")
    assert (a.fields["agent"], a.fields["for"], a.fields["draft"]) == ("mcp", "Owner", False)
    assert a.fields["step"] and a.user_id == "owner"          # the step published (rec's step: the publish step)
    assert audits(s, "publish") == [] and audits(s, "publish_refused") == []
    top, = [h for h in history(s) if not h.get("pending")]
    assert top["who"] == "by Owner via agent"


def test_mcp_may_ask_for_draft_false(served):
    s = served()
    with_website(s)
    res = mcp(s, "request_publish", doc=DOC, target="web", settings={"slug": "live-please", "draft": "false"})
    assert not res.get("isError"), res
    assert wait_done(s).status == "done"
    assert "draft" not in front(s, "live-please")
    assert len(audits(s, "publish_live_by_agent")) == 1


def test_mcp_draft_true_still_makes_a_draft(served):
    s = served()
    with_website(s)
    res = mcp(s, "request_publish", doc=DOC, target="web", settings={"slug": "a-draft", "draft": "true"})
    assert not res.get("isError"), res
    assert res["structuredContent"]["draft"] is True
    assert wait_done(s).status == "done"
    assert front(s, "a-draft")["draft"] is True
    a, = audits(s, "publish")
    assert a.fields["draft"] is True
    assert audits(s, "publish_live_by_agent") == []
    assert published(s)["website"]["agent"]["name"] == "mcp"     # an agent's draft names it too


def test_mcp_publishes_to_a_destination_without_drafts(served):
    s = served()
    res = mcp(s, "request_publish", doc=DOC, target="page", settings={"slug": "a-file"})
    assert not res.get("isError"), res
    assert wait_done(s).status == "done"
    assert (s["cfg"].workspace / "out" / "a-file.md").is_file()
    assert [a.fields["target"] for a in audits(s, "publish_live_by_agent")] == ["page"]


def test_mcp_changes_and_takes_down_a_live_post(served):
    s = served()
    with_website(s)
    app = signed_in(s)
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "web", "version": version_of(app), "notes": "slug: kept"})
    assert r.status == 200 and wait_done(s).status == "done", r.text
    assert "agent" not in published(s)["website"]               # the person's publish from the app
    assert all("who" not in h for h in history(s))
    res = mcp(s, "request_publish", doc=DOC, target="web", settings={"slug": "kept"})
    assert not res.get("isError"), res                          # over the live post
    assert wait_done(s).status == "done"
    assert "draft" not in front(s, "kept")
    res = mcp(s, "unpublish", doc=DOC, target="web")
    assert not res.get("isError"), res
    row = wait_done(s)
    assert (row.tool, row.status) == ("unpublish", "done"), row.error
    assert front(s, "kept")["draft"] is True                    # off the site
    off = published(s)["website"]["unpublished"]
    assert off["agent"]["name"] == "mcp" and off["agent"]["for"] == "Owner"
    a, = audits(s, "unpublish_live_by_agent")
    assert (a.fields["doc"], a.fields["target"], a.fields["agent"], a.fields["for"]) == (DOC, "web", "mcp", "Owner")
    assert audits(s, "unpublish_refused") == [] and audits(s, "unpublish") == []
    rows = [h for h in history(s) if h.get("unpublished")]
    assert rows and rows[0]["who"] == "by Owner via agent"


def test_the_workspace_switch_turns_it_off_on_a_server(served):
    """The server config says yes (the default), the workspace file says no: the stricter wins."""
    s = served()
    with_website(s)
    wf = s["cfg"].workspace / "dockitchen.workspace.yaml"
    data = yaml.safe_load(wf.read_text()) or {}
    wf.write_text(yaml.safe_dump({**data, "publish": {"agents_live": False}}))
    from dockitchen import workspace
    workspace._load.cache_clear()
    res = mcp(s, "request_publish", doc=DOC, target="web", settings={"slug": "live-please", "draft": "false"})
    assert res.get("isError") and live_gate.LIVE_REFUSED in text_of(res), res
    assert len(audits(s, "publish_refused")) == 1
    res = mcp(s, "request_publish", doc=DOC, target="web", settings={"slug": "only-a-draft"})
    assert not res.get("isError"), res
    assert wait_done(s).status == "done"
    assert front(s, "only-a-draft")["draft"] is True            # the job's worker reads the workspace file too


# ---- 0.6.5 review fixes

def test_the_switch_is_read_fresh_after_the_workspace_file_changes(served):
    """The long-running server read the switch through workspace._load's cache, so its audit rows and refusals kept
    the old value after the workspace file changed. Nothing clears the cache here: the check reads the file."""
    s = served()
    with_website(s)
    assert not mcp(s, "request_publish", doc=DOC, target="web", settings={"slug": "first"}).get("isError")
    assert wait_done(s).status == "done"
    assert len(audits(s, "publish_live_by_agent")) == 1
    version = version_of(signed_in(s))          # an app read clears the cache: read it before the cache is warmed
    from dockitchen import workspace
    assert workspace.settings(s["cfg"].workspace).publish == {}  # the server's cache holds the switch on
    wf = s["cfg"].workspace / "dockitchen.workspace.yaml"
    data = yaml.safe_load(wf.read_text()) or {}
    wf.write_text(yaml.safe_dump({**data, "publish": {"agents_live": False}}))
    res = mcp(s, "request_publish", doc=DOC, target="web", version=version,
              settings={"slug": "second", "draft": "false"})
    assert res.get("isError") and live_gate.LIVE_REFUSED in text_of(res), res
    assert len(audits(s, "publish_refused")) == 1 and len(audits(s, "publish_live_by_agent")) == 1


def test_a_broken_workspace_switch_fails_closed_on_a_server(served):
    s = served()
    with_website(s)
    wf = s["cfg"].workspace / "dockitchen.workspace.yaml"
    data = yaml.safe_load(wf.read_text()) or {}
    version = version_of(signed_in(s))          # the app cannot read a broken workspace file
    wf.write_text(yaml.safe_dump({**data, "publish": {"agents_live": "false"}}))     # quoted: not a boolean
    res = mcp(s, "request_publish", doc=DOC, target="web", version=version,
              settings={"slug": "nope", "draft": "false"})
    assert res.get("isError"), res
    assert audits(s, "publish_live_by_agent") == []


def test_mcp_draft_over_a_live_post_is_refused_and_audited(served):
    """A draft over a live post takes it off the site: an agent uses unpublish for that, which is audited as a
    takedown. The request is refused (publish_refused) and the live post stays."""
    s = served()
    with_website(s)
    app = signed_in(s)
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "web", "version": version_of(app), "notes": "slug: kept"})
    assert r.status == 200 and wait_done(s).status == "done", r.text
    before = len(job_rows(s))
    res = mcp(s, "request_publish", doc=DOC, target="web", settings={"slug": "kept", "draft": "true"})
    assert res.get("isError") and "use unpublish" in text_of(res), res
    assert len(job_rows(s)) == before
    assert "draft" not in front(s, "kept")
    a, = audits(s, "publish_refused")
    assert (a.fields["doc"], a.fields["target"]) == (DOC, "web")
    assert [a.fields.get("agent") for a in audits(s, "publish")] == [None]    # only the person's, from the app
    assert audits(s, "publish_live_by_agent") == []


def test_mcp_draft_rows_name_the_agent(served):
    """An agent's draft publish, and its unpublish of a draft, carry `agent` and `for` in the audit too."""
    s = served()
    with_website(s)
    res = mcp(s, "request_publish", doc=DOC, target="web", settings={"slug": "a-draft", "draft": "true"})
    assert not res.get("isError"), res
    assert wait_done(s).status == "done"
    a, = audits(s, "publish")
    assert (a.fields["agent"], a.fields["for"], a.fields["draft"]) == ("mcp", "Owner", True)
    res = mcp(s, "unpublish", doc=DOC, target="web")
    assert not res.get("isError"), res
    assert wait_done(s).status == "done"
    u, = audits(s, "unpublish")
    assert (u.fields["agent"], u.fields["for"]) == ("mcp", "Owner")
    assert audits(s, "unpublish_live_by_agent") == []
