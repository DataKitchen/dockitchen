"""Step 2.6 M2, Task 40: the M2 Done-when, each clause a test here or a cited test.

- Google and password users sign in over HTTPS and load a document: `test_google_and_password_users_sign_in_over_https`.
- Session fixation, account enumeration and CSRF are cited, not repeated (`CITED`, checked by `test_cited_tests_exist`).
- Team users run the four actions (start, review, pick, publish) over MCP: `test_team_users_four_actions_over_mcp`.
- An anonymous MCP client is refused and a user's token is refused an admin tool: cited.
- An admin runs a join request from request to deletion: `test_admin_join_lifecycle` (a revoked PAT is cited).
- Two people on one document, both ways round: `test_two_people_both_directions`.

Deferred out of M2 by Chris's ruling of 2026-12-19, so not required here: the outbound-request guard (netguard), email
notifications, the load test (Task 39) and the branch ruleset. Every publish goes to a `file` destination inside the
test's own workspace; nothing here touches the network beyond 127.0.0.1."""
from __future__ import annotations

import asyncio
import importlib
import re
from urllib.parse import urlsplit

import pytest

from app.browser import _skip_if_no_browser  # noqa: F401  imported first: it pins Playwright's browser cache
from dockitchen import portable
from server.mcp_helpers import sdk_session, token_for

from .harness import OWNER_EMAIL
from .test_admin import account, add, mcp, op, owner_client, password_sign_in, session_set
from .test_google import sign_in_with_google
from .test_join import GOOD, ask
from .test_m1_done import _flow_over_mcp
from .test_two_people import (DOC, REVISED, Two, browser, canvas, press_rebuild, rebuild_label,  # noqa: F401 - fixture
                              settled, shows, type_edit)

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

# The Done-when clauses an earlier task's test already holds: (module under tests/server, test name). Each must exist
# under this name; renaming or deleting one fails `test_cited_tests_exist`.
CITED = [
    ("test_sessions", "test_signin_sets_flags_and_rotates_id"),         # session fixation (Task 15)
    ("test_join", "test_join_answer_same_for_existing_email"),          # enumeration (Task 28)
    ("test_join", "test_pending_cannot_sign_in"),                       # enumeration (Task 28)
    ("test_sessions", "test_post_without_csrf_header_403"),             # CSRF (Task 15)
    ("test_m1_done", "test_anonymous_mcp_401"),                         # anonymous MCP (Task 26)
    ("test_mcp_admin", "test_user_token_denied_admin_tool"),            # role on admin tools (Task 31)
    ("test_pat", "test_revoked_pat_refused"),                           # a revoked PAT (Task 20)
    ("test_pat", "test_revoked_pat_refused_on_next_mcp_call"),          # ... over MCP (Task 20)
]

FINISHED = r"^{who}'s \w[\w ]* finished: the document has a new draft$"     # the pages' notice when a job ends


@pytest.mark.parametrize(("module", "name"), CITED, ids=[n for _, n in CITED])
def test_cited_tests_exist(module, name):
    mod = importlib.import_module(f"server.{module}")
    fn = getattr(mod, name, None)
    assert callable(fn), f"cited test {module}::{name} is gone or renamed"


def _signed_in_page(context, srv):
    """Load the test document in `context`'s session: the canvas shows its paragraphs."""
    page = context.new_page()
    page.goto(f"{srv['url']}/docs/{DOC}")
    page.wait_for_selector("html[data-dk-ready]")
    canvas(page)
    assert page.url.startswith("https://"), page.url
    return page


def test_google_and_password_users_sign_in_over_https(served_team, browser):  # noqa: F811
    srv = served_team()
    assert srv["url"].startswith("https://")
    srv["google"].next_identity("gail@example.com", name="Gail Example")
    pat_user = add(srv, "pia@example.org", password=GOOD)                 # an approved password user
    errors: list[str] = []

    google = browser.new_context(ignore_https_errors=True)
    page = google.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(srv["url"] + "/signin")
    page.click("text=Sign in with Google")
    page.wait_for_url(lambda u: urlsplit(u).path == "/" and u.startswith(srv["url"]))
    cookie = {c["name"]: c for c in google.cookies()}[srv["cfg"].session_cookie]
    assert cookie["secure"] and cookie["httpOnly"]
    _signed_in_page(google, srv)
    google.close()
    assert account(srv, "gail@example.com").method == "google"

    pw = browser.new_context(ignore_https_errors=True)
    page = pw.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(srv["url"] + "/signin")
    page.fill("#dk-signin input[name=email]", pat_user.email)
    page.fill("#dk-signin input[name=password]", GOOD)
    page.click("#dk-signin button[type=submit]")
    page.wait_for_url(lambda u: urlsplit(u).path != "/signin" and u.startswith(srv["url"]))
    cookie = {c["name"]: c for c in pw.cookies()}[srv["cfg"].session_cookie]
    assert cookie["secure"] and cookie["httpOnly"]
    _signed_in_page(pw, srv)
    pw.close()
    assert not errors, errors


async def _tool_names(srv, token) -> list[str]:
    async with sdk_session(srv["url"], token, verify=False) as (session, _):
        return [t.name for t in (await session.list_tools()).tools]


def test_team_users_four_actions_over_mcp(served_team):
    """Start (new document and draft), review, pick (review points applied) and publish, on a team server over TLS:
    a Google user with an OAuth token got as Claude Code gets one, and a password user with a personal token."""
    srv = served_team()
    srv["google"].next_identity("gus@example.com", name="Gus Example")
    with srv["client"]() as c:
        r = sign_in_with_google(c, srv)
        assert r.status_code == 303 and session_set(r, srv), r.text
    gus = account(srv, "gus@example.com")
    assert (gus.method, gus.role, gus.state) == ("google", "user", "active")
    oauth = token_for(srv, gus.id)
    assert len(asyncio.run(_tool_names(srv, oauth))) == 37
    _flow_over_mcp(srv, oauth, "google-doc", "via-google")

    pia = add(srv, "pia@example.org", password=GOOD)
    pat = srv["pat"](pia)
    assert pat.startswith("dkp_team_")
    assert len(asyncio.run(_tool_names(srv, pat))) == 37
    _flow_over_mcp(srv, pat, "password-doc", "via-password")


async def _call(srv, token, name, **arguments):
    async with sdk_session(srv["url"], token, verify=False) as (session, _):
        return await session.call_tool(name, arguments)


def test_admin_join_lifecycle(served_team):
    srv = served_team()
    jo = "jo@example.org"
    with srv["client"]() as c:                                             # 1. a join request
        assert ask(c, srv, email=jo, username="jowriter").status_code == 200
    pending = account(srv, jo)
    assert pending.state == "pending"
    with owner_client(srv) as c:                                           # 2. approved over the web
        r = op(c, pending.id, "approve")
        assert r.status_code == 200, r.text
    assert account(srv, jo).state == "active"

    person = srv["client"]()                                               # 3. Jo signs in, makes a PAT and OAuth
    r = password_sign_in(person, srv, jo, GOOD)
    assert r.status_code == 200 and session_set(r, srv), r.text
    csrf = next(v for k, v in person.cookies.items() if k.endswith("_csrf"))
    person.headers.update({"Origin": srv["url"], "X-DocKitchen-CSRF": csrf})
    made = person.post("/api/tokens.create", json={"name": "laptop", "days": 30})
    assert made.status_code == 201, made.text
    pat = made.json()["token"]
    oauth = token_for(srv, pending.id)
    assert person.get("/api/account").status_code == 200
    assert mcp(srv, pat).status_code == 200 and mcp(srv, oauth).status_code == 200

    admin = srv["pat"]()                                                   # 4. the admin disables Jo over MCP
    res = asyncio.run(_call(srv, admin, "admin_disable_account", account=jo))
    assert not res.isError, res.content
    assert person.get("/api/account").status_code == 401                   # all three refused at once
    for token in (pat, oauth):
        r = mcp(srv, token)
        assert r.status_code == 403 and r.json() == {"error": "account not active"}, r.text

    first = asyncio.run(_call(srv, admin, "admin_delete_account", account=jo))   # 5. and deletes the account
    assert first.isError and "Nothing was deleted" in first.structuredContent["error"]
    confirm = re.search(r"`confirm_token` set to `([^`]+)`", first.structuredContent["error"]).group(1)
    res = asyncio.run(_call(srv, admin, "admin_delete_account", account=jo, confirm_token=confirm))
    assert not res.isError, res.content
    assert account(srv, jo) is None
    assert person.get("/api/account").status_code == 401
    for token in (pat, oauth):
        assert mcp(srv, token).status_code in (401, 403)
    person.close()
    assert account(srv, OWNER_EMAIL).state == "active"


# ---- two people, both directions

@pytest.fixture
def two(served, tmp_path, browser):  # noqa: F811
    t = Two(served(), tmp_path, browser)
    yield t
    t.close()
    assert not t.errors, t.errors


def _conflict_box(t, page, choice: str):
    """Press Rebuild on `page`: the edit is held (409) and the box offers keep, take and comment; pick `choice`."""
    f = canvas(page)
    steps = t.steps()
    page.click("#c-rb")
    f.wait_for_selector("#c-confirm")
    with page.expect_response(lambda r: r.url.endswith("/rebuild")) as held:
        f.click("#c-cfgo")
    assert held.value.status == 409, held.value.text()
    f.wait_for_selector("#c-conflict")
    choices = f.eval_on_selector_all("#c-conflict button", "(bs) => bs.map((b) => b.id)")
    assert {"c-conflict-keep", "c-conflict-take", "c-conflict-comment"} <= set(choices), choices
    assert t.steps() == steps                                              # held: nothing ran
    with page.expect_response(lambda r: r.url.endswith("/rebuild") and r.status == 200) as chosen:
        f.click(f"#c-conflict-{choice}")
    return chosen.value.json()


def _mcp_take(t, raw, old: str) -> None:
    """An MCP edit on `old` to a paragraph changed since: held with the three choices; `take` keeps theirs."""
    steps = t.steps()
    held = t.tool(raw, "edit", doc=DOC, version=old, paragraph="p1", text="Too late.")
    assert held["conflict"] is True and "job" not in held, held
    taken = t.tool(raw, "edit", doc=DOC, version=old, paragraph="p1", text="Too late.", on_conflict="take")
    assert taken["taken"] is True, taken
    assert t.steps() == steps


def _edit_step(t) -> dict:
    """The text of the edit step the last Rebuild made (the rebuild step's parent)."""
    files = t.step_files()
    parent = files[t.main()].after
    assert files[parent].action == "edit", (parent, files[parent].action)
    return t.text_at(parent)


def _round(t, web_page, web_name: str, mcp_raw, mcp_name: str, web_choice: str) -> None:
    """The Task 34 sequence with `web_name` in the web app and the other person over MCP (`mcp_raw`)."""
    # busy: the web person's Rebuild holds the document; the MCP write gets the busy answer, a comment does not
    shows(web_page, "p1", t.text_at()["p1"][:12])
    with t.hold():
        type_edit(web_page, "p1", " Web edit.")
        r = press_rebuild(web_page)
        assert r.status == 200, r.text()
        job = r.json()["job"]
        steps = t.steps()
        busy = t.tool(mcp_raw, "edit", doc=DOC, version=t.main(), paragraph="p2", text="Not now.")
        assert busy["busy"] is True and busy["job"] == job, busy
        assert (busy["by"], busy["via"], busy["action"]) == (web_name, "in the web app", "Rebuild"), busy
        assert busy["line"].startswith(f"Busy: {web_name} (in the web app) is running Rebuild"), busy
        assert t.steps() == steps
        out = mcp_raw.tool("comment_add", doc=DOC, body="Name the reader.", target="p2")
        assert out["isError"] is False and "busy" not in out["structuredContent"], out
        cid = out["structuredContent"]["comment"]["id"]
        t.answers(REVISED)                                                 # for a comment open before this round
    assert t.finish(job) == "done"
    assert cid in [c["id"] for c in t.comments()]                          # the comment carried over the job

    # the finished notice, with the web person's unsent edit kept
    settled(web_page)
    shows(web_page, "p2", t.text_at()["p2"][:8])
    type_edit(web_page, "p2", " Unsent.")
    web_page.wait_for_function("() => /^Rebuild \\(\\d+ changes?\\)$/.test(document.querySelector('#c-rb').textContent)")
    label = rebuild_label(web_page)
    before_p2 = t.text_at()["p2"]
    t.done(t.tool(mcp_raw, "edit", doc=DOC, version=t.main(), paragraph="p1", text=f"{mcp_name} moved p1."))
    line = FINISHED.replace("{who}", re.escape(mcp_name))
    web_page.wait_for_function("(re) => { const n = document.querySelector('#c-done');"
                               " return n && !n.hidden && new RegExp(re).test(n.textContent); }", arg=line,
                               timeout=15000)
    shows(web_page, "p1", f"{mcp_name} moved p1.")
    assert rebuild_label(web_page) == label                               # the unsent edit is still there

    # the untouched edit applies on the current draft; the open comment goes with the Rebuild and is resolved
    t.answers(REVISED)
    r = press_rebuild(web_page)
    assert r.status == 200, r.text()
    t.done(r.json())
    applied = _edit_step(t)
    assert applied["p2"] == before_p2 + " Unsent." and applied["p1"] == f"{mcp_name} moved p1.", applied
    assert t.comments() == [] and t.text_at()["p1"] == "Revised from the comments."

    # the three choices: the web person's edit to a paragraph the other just changed is held
    settled(web_page)
    shows(web_page, "p1", "Revised from the comments.")
    type_edit(web_page, "p1", " Mine.")
    old = t.main()
    t.done(t.tool(mcp_raw, "edit", doc=DOC, version=old, paragraph="p1", text="Theirs."))
    settled(web_page)
    chosen = _conflict_box(t, web_page, web_choice)
    if web_choice == "comment":
        assert not chosen.get("job"), chosen
        (c,) = t.comments()
        assert c["target"] == "p1" and "Mine." in c["body"], c
        assert t.text_at()["p1"] == "Theirs."
    else:
        t.done(chosen)
        assert t.text_at()["p1"] == "Revised from the comments. Mine.", t.text_at()
    _mcp_take(t, mcp_raw, old)                                             # and the MCP person's own held edit
    assert len(t.leaves()) == 1, t.leaves()


def test_two_people_both_directions(two):
    t = two
    # A (Owner) in the web app, B (Bea) over MCP
    _round(t, t.page("a"), "Owner", t.b, "Bea", "comment")
    # then A over MCP and B in the web app; A's comment from the first round is still open and goes with B's Rebuild
    _round(t, t.page("b"), "Bea", t.a, "Owner", "keep")
    assert t.comments() == []
    with t.app.state.sessionmaker() as db:
        from dockitchen.server.models import Job
        who = {r.requester_id for r in db.query(Job).filter(Job.doc == DOC, Job.status == "done")}
    assert who == {t.s["owner"].user_id, t.bea.user_id}, who
