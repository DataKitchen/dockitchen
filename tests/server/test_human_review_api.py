"""Human review before publishing (0.7) on a served instance with two signed-in people: Owner asks, Bea reviews.

The web app's routes (app/api/review.py) and MCP's tools (request_review, reviews_waiting, review_cancel,
review_move; no accept) over server/human_review.py: an open request holds every live publish, from the app and from
MCP (with a `publish_refused` audit row); the one who asked cannot answer; a yes is tied to the version read; Accept and
publish publishes at once; Ask for changes sends the note back as a comment; Slack tags the reviewer by member ID."""
from __future__ import annotations

import time

import pytest
from sqlalchemy import select

from app.browser import _skip_if_no_browser  # noqa: F401  imported first: it pins Playwright's browser cache
from app.http import Live, get, post, sign_in_raw
from dockitchen import identity, notify, portable
from dockitchen.server import accounts
from dockitchen.server.models import Account, AuditRecord, Job
from server.mcp_helpers import VersionedRaw as Raw, token_for

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

DOC = "draft-ready"
BEA_EMAIL, BEA_PASSWORD = "bea@example.org", "bea has a long password"


class Two:
    def __init__(self, s):
        self.s = s
        with s["app"].state.sessionmaker() as d:
            bea = accounts.create(d, BEA_EMAIL, "Bea", "password", "user", password=BEA_PASSWORD, approved_by="owner")
            bea.slack_id = "U0BEA1234"
            d.commit()
            self.bea_account = d.get(Account, bea.id)
        self.bea_id = identity.normalize(self.bea_account.user_id)
        cookies, csrf = sign_in_raw(s["port"])
        self.owner = Live(s["port"], cookies, csrf, s["cfg"].workspace, None, s)
        cookies, csrf = sign_in_raw(s["port"], BEA_EMAIL, BEA_PASSWORD)
        self.bea = Live(s["port"], cookies, csrf, s["cfg"].workspace, None, s)

    def review(self, who=None) -> dict:
        r = get(who or self.owner, f"/api/docs/{DOC}/human-review")
        assert r.status == 200, r.text
        return r.json()

    def ask(self, **extra):
        return post(self.owner, f"/api/docs/{DOC}/human-review", {"reviewer": self.bea_id, "to": "page",
                                                                  "due": "2026-12-31", **extra})

    def publish(self, who=None, notes: str = ""):
        who = who or self.owner
        version = get(who, f"/api/docs/{DOC}/publish").json()["version"]
        return post(who, f"/api/docs/{DOC}/publish", {"target": "page", "version": version, "notes": notes})

    def audit(self, action: str) -> list[AuditRecord]:
        with self.s["app"].state.sessionmaker() as d:
            return list(d.scalars(select(AuditRecord).where(AuditRecord.action == action)))


def as_team(s, monkeypatch):
    """Human review needs a team server (0.7: a single-user one has nobody to ask), and the harness serves team mode
    over https only (test_team_server_two_people drives that one). These plain-http tests stand a single-user server in
    for one: the review routes and MCP tools are let through, and the single-user mark is taken off the environment
    the server and its children read (human_review.on_team_server)."""
    from dockitchen import human_review
    from dockitchen.server import human_review as srv_hr
    monkeypatch.setattr(srv_hr, "team", lambda cfg: True)
    monkeypatch.delenv(human_review.SINGLE_USER_ENV, raising=False)
    return s


@pytest.fixture
def two(served, monkeypatch):
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(notify, "send_to", lambda rules, event, payload: sent.append((event, payload)) or [])
    t = Two(as_team(served(), monkeypatch))

    t.sent = sent
    return t


def wait_jobs(s, timeout: float = 90) -> list[Job]:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with s["app"].state.sessionmaker() as d:
            rows = list(d.scalars(select(Job).order_by(Job.created)))
        if rows and all(r.status not in ("queued", "running") for r in rows):
            return rows
        time.sleep(0.1)
    raise AssertionError("jobs did not finish")


def test_ask_hold_accept_publish(two):
    people = get(two.owner, "/api/reviewers").json()["people"]
    assert two.bea_id in [p["id"] for p in people] and "owner" not in [p["id"] for p in people]
    r = post(two.owner, f"/api/docs/{DOC}/human-review", {"reviewer": "owner", "to": "page"})
    assert r.status == 400 and "ask someone else" in r.json()["error"]
    r = post(two.owner, f"/api/docs/{DOC}/human-review", {"reviewer": "nobody", "to": "page"})
    assert r.status == 400 and "no account" in r.json()["error"]

    r = two.ask(notes="slug: reviewed-page")
    assert r.status == 201, r.text
    cid = r.json()["request"]["id"]
    st = two.review()
    assert st["request"]["reviewer"] == "Bea" and st["mine"] and not st["can_answer"]
    assert st["state"]["kind"] == "waiting" and st["request"]["settings"] == {"slug": "reviewed-page"}
    (row,) = two.audit("review_requested")
    assert row.fields["doc"] == DOC and row.fields["to"] == "page"
    (event, payload), = [x for x in two.sent if x[0] == "review_requested"]
    assert "<@U0BEA1234>" in payload["slack_text"] and "Bea" in payload["text"]

    # held: from the app and from MCP, with a refusal row naming who it waits for
    r = two.publish(notes="slug: reviewed-page")
    assert r.status == 409 and "Waiting for Bea's review" in r.json()["error"]
    raw = Raw(two.s["url"], token_for(two.s))
    raw.initialize()
    try:
        out = raw.tool("request_publish", doc=DOC, target="page")["structuredContent"]
        assert "Waiting for Bea's review" in out["error"]
        listed = [t["name"] for t in raw.request("tools/list")["result"]["tools"]]
        assert {"request_review", "reviews_waiting", "review_cancel", "review_move"} <= set(listed)
        assert not [n for n in listed if "accept" in n]          # no yes over MCP (rule 3)
    finally:
        raw.close()
    refused = two.audit("publish_refused")
    assert sorted(r.fields["via"] for r in refused) == ["app", "mcp"]
    assert all(r.fields["waits_for"] == two.bea_id for r in refused)

    # the one who asked cannot answer; a stale version is refused
    version = two.review()["version"]
    r = post(two.owner, f"/api/docs/{DOC}/human-review/{cid}.accept", {"version": version})
    assert r.status == 403
    (row,) = two.audit("review_refused")
    assert row.fields["request"] == cid and row.fields["status"] == 403
    w = get(two.bea, "/api/reviews/waiting").json()
    assert w["count"] == 1 and w["for_you"][0]["id"] == cid and w["for_you"][0]["asked_by"]
    assert two.review(two.bea)["can_answer"]
    r = post(two.bea, f"/api/docs/{DOC}/human-review/{cid}.accept", {"version": "s999"})
    assert r.status == 400 and "changed since you read it" in r.json()["error"]
    r = post(two.bea, f"/api/docs/{DOC}/human-review/{cid}.accept", {"version": version})
    assert r.status == 200, r.text
    step = r.json()["step"]
    (row,) = two.audit("review_accepted")
    assert row.fields["step"] == step
    assert any(e == "review_accepted" for e, _ in two.sent)
    assert two.review()["state"]["kind"] == "accepted"
    assert get(two.bea, "/api/reviews/waiting").json()["count"] == 0

    # a plain Accept: anyone who can publish publishes it, with the settings the yes covered; other settings are held
    r = two.publish(notes="slug: another-page")
    assert r.status == 409 and "changed after Bea accepted it" in r.json()["error"]
    r = two.publish(notes="draft: false")      # D4: the yes's settings go underneath (slug: reviewed-page)
    assert r.status == 200, r.text
    jobs = wait_jobs(two.s)
    assert jobs[-1].status == "done"
    assert (two.s["cfg"].workspace / "out" / "reviewed-page.md").is_file()


def test_accept_and_publish(two):
    cid = two.ask(notes="slug: at-once").json()["request"]["id"]
    version = two.review(two.bea)["version"]
    r = post(two.bea, f"/api/docs/{DOC}/human-review/{cid}.accept", {"version": version, "publish": True})
    assert r.status == 200, r.text
    assert r.json()["publish"]["job"]
    jobs = wait_jobs(two.s)
    assert jobs[-1].tool == "publish" and jobs[-1].status == "done", [(j.tool, j.status) for j in jobs]
    assert (two.s["cfg"].workspace / "out" / "at-once.md").is_file()


def test_ask_for_changes_then_cancel_and_mcp(two):
    cid = two.ask().json()["request"]["id"]
    version = two.review(two.bea)["version"]
    r = post(two.bea, f"/api/docs/{DOC}/human-review/{cid}.changes", {"version": version, "note": ""})
    assert r.status == 400
    r = post(two.bea, f"/api/docs/{DOC}/human-review/{cid}.changes", {"version": version, "note": "Cut p2."})
    assert r.status == 200, r.text
    assert r.json()["change_comment"]["body"] == "Cut p2."
    assert two.review()["state"]["kind"] == "changes"
    assert two.publish().status == 409
    assert two.audit("review_changes_asked")
    listed = post(two.owner, f"/api/docs/{DOC}/comment.list", {}).json()["comments"]
    assert [c["body"] for c in listed if c["body"] == "Cut p2."] and not [c for c in listed if c.get("review")]

    # MCP: ask again (Bea), list, move is refused for someone else's request, cancel by the asker
    raw = Raw(two.s["url"], token_for(two.s))
    raw.initialize()
    braw = Raw(two.s["url"], two.s["pat"](account=two.bea_account))
    braw.initialize()
    try:
        # settings sent as a number or true/false are taken as their text, as 0.7.2 took them
        out = raw.tool("request_review", doc=DOC, reviewer=two.bea_id, to="page", note="Again, please.",
                       settings={"title": 1984, "topic": True})
        out = out["structuredContent"]
        assert out.get("held") is True, out
        new = out["comment"]["id"]
        assert two.review()["request"]["settings"] == {"title": "1984", "topic": "true"}
        waiting = braw.tool("reviews_waiting")["structuredContent"]
        assert [r["id"] for r in waiting["for_you"]] == [new]
        assert "only" in braw.tool("review_cancel", doc=DOC, id=new)["structuredContent"]["error"]
        assert raw.tool("review_cancel", doc=DOC, id=new)["structuredContent"]["answer"] == "cancelled"
    finally:
        raw.close()
        braw.close()
    assert two.audit("review_cancelled")[0].fields["via"] == "mcp"
    # cancelled after changes were asked for: that destination still needs a new yes
    assert two.publish().status == 409


def test_slack_member_id(two):
    r = post(two.bea, "/api/me/slack", {"slack_id": "not an id"})
    assert r.status == 400
    r = post(two.bea, "/api/me/slack", {"slack_id": "u0bea9999"})
    assert r.status == 200 and r.json()["slack_id"] == "U0BEA9999"
    assert get(two.bea, "/api/me/slack").json() == {"slack_id": "U0BEA9999", "account": True, "team": False}
    r = post(two.bea, f"/api/admin/accounts/{two.bea_account.id}.slack", {"slack_id": None})
    assert r.status == 403
    r = post(two.owner, f"/api/admin/accounts/{two.bea_account.id}.slack", {"slack_id": None})
    assert r.status == 200 and get(two.bea, "/api/me/slack").json()["slack_id"] is None
    two.ask()
    (_, payload), = [x for x in two.sent if x[0] == "review_requested"]
    assert "slack_text" not in payload and "Bea" in payload["text"] and "<@" not in payload["text"]


# ---- the web app, in a real browser (Playwright): Owner asks in the Publish box, Bea accepts from "Waiting for you"

@pytest.fixture
def browser():
    pw_mod = pytest.importorskip("playwright.sync_api")
    pw = pw_mod.sync_playwright().start()
    try:
        b = pw.chromium.launch()
    except Exception as e:
        pw.stop()
        _skip_if_no_browser(e)
        raise
    yield b
    b.close()
    pw.stop()


def _page(two, browser, email, password, path, errors):
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
    cookies, _ = sign_in_raw(two.s["port"], email, password)
    ctx.add_cookies([{"name": k, "value": v, "url": two.s["url"]} for k, v in (c.split("=", 1) for c in cookies.split("; "))])
    page = ctx.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(two.s["url"] + path)
    page.wait_for_selector("html[data-dk-ready]")
    return page


def test_browser_ask_and_accept(two, browser):
    from server.harness import OWNER_EMAIL, OWNER_PASSWORD
    errors: list[str] = []
    a = _page(two, browser, OWNER_EMAIL, OWNER_PASSWORD, f"/docs/{DOC}", errors)
    a.wait_for_selector("#c-status")
    a.get_by_role("button", name="Publish…").click()
    a.locator('[data-f="hr-open"]').click()
    a.wait_for_selector(f'[data-f="hr-reviewer"] option[value="{two.bea_id}"]', state="attached")
    a.locator('[data-f="hr-reviewer"]').select_option(two.bea_id)
    a.locator('[data-f="hr-to"]').select_option("page")
    a.locator('[data-f="hr-note"]').fill("Check the numbers, please.")
    a.locator('[data-f="hr-send"]').click()
    a.get_by_text("Waiting for Bea\u2019s review").wait_for()
    assert two.review()["request"]["note"] == "Check the numbers, please."

    b = _page(two, browser, BEA_EMAIL, BEA_PASSWORD, "/documents", errors)
    b.locator(".hr-waitlist .hr-count").wait_for()
    assert b.locator(".hr-waitlist .hr-count").inner_text() == "1"
    b.locator(".hr-waitlist a", has_text="Review").click()
    b.locator('[data-f="hr-accept"]').wait_for()
    b.locator('[data-f="hr-accept"]').click()
    b.locator("#c-status", has_text="Accepted by Bea").wait_for()      # 0.7.1: the box closes on the yes
    b.locator(".pubpanel").wait_for(state="detached")
    assert two.review()["state"]["kind"] == "accepted"
    assert not errors, errors


# ---- a team server (TLS, not single-user): two password accounts, each signed in

def test_team_server_two_people(served_team, monkeypatch):
    from server.mcp_helpers import CSRF
    from server.test_admin import password_sign_in
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(notify, "send_to", lambda rules, event, payload: sent.append((event, payload)) or [])
    srv = served_team(google=False)
    people = {}
    with srv["app"].state.sessionmaker() as d:
        for email, name in (("ann@example.org", "Ann"), (BEA_EMAIL, "Bea")):
            a = accounts.create(d, email, name, "password", "user", password=BEA_PASSWORD, approved_by="owner")
            people[name] = identity.normalize(a.user_id)
        d.commit()

    def client(email):
        c = srv["client"]()
        r = password_sign_in(c, srv, email, BEA_PASSWORD)
        assert r.status_code == 200, r.text
        csrf = next(v for k, v in c.cookies.items() if k.endswith("_csrf"))
        c.headers.update({CSRF: csrf, "Origin": srv["url"]})
        return c

    ann, bea = client("ann@example.org"), client(BEA_EMAIL)
    try:
        assert ann.get("/api/me/slack").json()["team"] is True
        assert bea.post("/api/me/slack", json={"slack_id": "U0BEA1234"}).json()["slack_id"] == "U0BEA1234"
        r = ann.post(f"/api/docs/{DOC}/human-review", json={"reviewer": people["Bea"], "to": "page"})
        assert r.status_code == 201, r.text
        cid = r.json()["request"]["id"]
        (_, payload), = [x for x in sent if x[0] == "review_requested"]
        assert "<@U0BEA1234>" in payload["slack_text"]
        version = ann.get(f"/api/docs/{DOC}/publish").json()["version"]
        r = ann.post(f"/api/docs/{DOC}/publish", json={"target": "page", "version": version})
        assert r.status_code == 409 and "Waiting for Bea" in r.json()["error"]
        assert ann.post(f"/api/docs/{DOC}/human-review/{cid}.accept", json={"version": version}).status_code == 403
        assert bea.get("/api/reviews/waiting").json()["count"] == 1
        r = bea.post(f"/api/docs/{DOC}/human-review/{cid}.accept", json={"version": version})
        assert r.status_code == 200, r.text
        version = ann.get(f"/api/docs/{DOC}/publish").json()["version"]
        r = ann.post(f"/api/docs/{DOC}/publish", json={"target": "page", "version": version})
        assert r.status_code == 200, r.text
    finally:
        ann.close()
        bea.close()


def test_browser_accept_covers_the_version_read(two, browser):
    """0.7 review: the panel keeps the version from when it opened. The author edits while it is open: the box says
    so, and an Accept sends the old version, which the server refuses; after reading again the yes goes through."""
    cid = two.ask().json()["request"]["id"]
    assert two.review()["request"]["note"].endswith("published to Page.")      # the label, not the name
    errors: list[str] = []
    b = _page(two, browser, BEA_EMAIL, BEA_PASSWORD, f"/docs/{DOC}?review=1", errors)
    b.locator('[data-f="hr-accept"]').wait_for()
    assert "asked you to review" in b.locator(".hr-answer").inner_text()
    assert b.locator(".hr-only").count() == 1 and b.locator(".pubopts").count() == 0
    version = two.review(two.bea)["version"]
    r = post(two.owner, f"/api/docs/{DOC}/rebuild",
             {"edits": [{"step": version, "target": "p1", "text": "The author's late edit."}]})
    assert r.status == 200, r.text
    wait_jobs(two.s)
    assert two.review()["version"] != version
    b.locator('[data-f="hr-moved"]').wait_for(timeout=20000)
    b.locator('[data-f="hr-accept"]').click()
    b.locator(".hr > p.err").wait_for()
    assert "changed since you read it" in b.locator(".hr > p.err").inner_text()
    assert two.review()["state"]["kind"] == "waiting" and not two.audit("review_accepted")
    b.locator('[data-f="hr-reread"]').click()
    b.locator('[data-f="hr-accept"]').click()
    b.locator("#c-status", has_text="Accepted by Bea").wait_for()      # 0.7.1: the box closes on the yes
    b.locator(".pubpanel").wait_for(state="detached")
    (row,) = two.audit("review_accepted")
    assert row.fields["request"] == cid
    assert not errors, errors


def test_a_single_user_server_has_no_human_review(served):
    s = served()
    cookies, csrf = sign_in_raw(s["port"])
    owner = Live(s["port"], cookies, csrf, s["cfg"].workspace, None, s)
    st = get(owner, f"/api/docs/{DOC}/human-review").json()
    assert st["team"] is False and st["state"] is None
    r = post(owner, f"/api/docs/{DOC}/human-review", {"reviewer": "someone", "to": "page"})
    assert r.status == 409 and "team server" in r.json()["error"]
    assert get(owner, "/api/reviews/waiting").json()["count"] == 0
