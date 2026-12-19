"""Step 2.6 M2, Task 32: the OAuth authorize page, which an MCP client opens to connect, offers both sign-in methods.

`GET /oauth/authorize` with no session sends the browser to `/signin?next=<the authorize URL>`. Whichever way the
person signs in there (Google, or a password with the code step or the forced change where they apply), they land
back on that exact authorize URL, see the consent page, and only their click there gives the client a code. A `next`
that is not a path on this server ends at `/`, never off-site."""
from __future__ import annotations

import asyncio
import html
import json
import re
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from sqlalchemy import select

from dockitchen import portable
from dockitchen.server import accounts, totp
from dockitchen.server.models import Account

from .mcp_helpers import REDIRECT, s256, sdk_session

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

CSRF = "X-DocKitchen-CSRF"
VERIFIER = "w" * 64
USER = "pat@example.com"
USER_PW = "a long user passphrase"


# ---- helpers

def db(srv):
    return srv["app"].state.sessionmaker()


def register(c) -> str:
    r = c.post("/oauth/register", json={"client_name": "Claude Code (both methods)", "redirect_uris": [REDIRECT],
                                        "token_endpoint_auth_method": "none"})
    assert r.status_code == 201, r.text
    return r.json()["client_id"]


def authorize_params(srv, cid: str, *, resource: bool = True) -> dict:
    params = {"response_type": "code", "client_id": cid, "redirect_uri": REDIRECT, "state": "st-" + "q" * 20,
              "code_challenge": s256(VERIFIER), "code_challenge_method": "S256", "scope": "mcp"}
    if resource:
        params["resource"] = srv["url"] + "/mcp"
    return params


def authorize_url(params: dict) -> str:
    return "/oauth/authorize?" + urlencode(params)


def to_signin(c, target: str) -> tuple[str, str]:
    """`GET` the authorize URL with no session: (the sign-in page's `next`, the page's HTML)."""
    r = c.get(target)
    assert r.status_code == 303, r.text
    loc = urlsplit(r.headers["location"])
    assert loc.path == "/signin"
    r = c.get(loc.path + "?" + loc.query)
    assert r.status_code == 200, r.text
    m = re.search(r'data-next="([^"]*)"', r.text)
    assert m, r.text
    return html.unescape(m.group(1)), r.text


def google_link(page: str) -> str:
    m = re.search(r'<a class="dk-google" href="([^"]+)"', page)
    assert m, page
    return html.unescape(m.group(1))


def through_google(c, srv, link: str):
    """Follow the page's Google link through the fake Google: the callback's response."""
    r = c.get(link)
    assert r.status_code == 303, r.text
    r2 = srv["google"].http.get(r.headers["location"])
    assert r2.status_code == 303, r2.text
    back = urlsplit(r2.headers["location"])
    return c.get(back.path + "?" + back.query)


def page_token(page: str) -> str:
    return re.search(r'<meta name="dk-csrf" content="([^"]+)">', page).group(1)


def consent(c, srv, target: str, name: str):
    """The consent page at `target` names the client and the person; Allow gives a code for REDIRECT."""
    r = c.get(target)
    assert r.status_code == 200, r.text
    assert "Claude Code (both methods)" in r.text and name in r.text
    params = json.loads(html.unescape(re.search(r'data-params="([^"]*)"', r.text).group(1)))
    r = c.post("/oauth/authorize", json={**params, "decision": "allow"},
               headers={"Origin": srv["url"], CSRF: page_token(r.text)})
    assert r.status_code == 200, r.text
    redirect = urlsplit(r.json()["redirect"])
    assert f"{redirect.scheme}://{redirect.netloc}{redirect.path}" == REDIRECT
    sent = parse_qs(redirect.query)
    assert sent["state"] == ["st-" + "q" * 20]
    return sent["code"][0], params


def token_lists_documents(c, srv, cid: str, code: str, params: dict) -> None:
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "code_verifier": VERIFIER,
            "client_id": cid}
    if "resource" in params:
        form["resource"] = params["resource"]
    r = c.post("/oauth/token", data=form)
    assert r.status_code == 200, r.text
    token = r.json()["access_token"]

    async def call():
        async with sdk_session(srv["url"], token, verify=False) as (session, _):
            return await session.call_tool("list_documents", {})
    result = asyncio.run(call())
    assert not result.isError, result


def password_post(c, srv, path: str, page: str, body: dict):
    token = c.cookies.get(srv["cfg"].csrf_cookie) or page_token(page)
    return c.post(path, json=body, headers={"Origin": srv["url"], CSRF: token})


def signed_in(c) -> bool:
    return c.get("/api/workspace").status_code == 200


def make_user(srv, email=USER, password=USER_PW, *, role="user") -> Account:
    with db(srv) as d:
        a = accounts.create(d, email, "Pat Example", "password", role, password=password, approved_by="test")
        d.commit()
        d.refresh(a)
        return a


# ---- the tests

def test_oauth_signin_google_and_password(served_team):
    srv = served_team()
    srv["google"].next_identity("ann@example.com", name="Ann Example")
    make_user(srv)

    # Path A: Google.
    with srv["client"]() as c:
        cid = register(c)
        params = authorize_params(srv, cid)
        target = authorize_url(params)
        nxt, page = to_signin(c, target)
        assert nxt == target
        r = through_google(c, srv, google_link(page))
        assert r.status_code == 303 and r.headers["location"] == target
        code, consented = consent(c, srv, r.headers["location"], "Ann Example (ann@example.com)")
        assert {k: consented.get(k) for k in params} == params
        token_lists_documents(c, srv, cid, code, consented)

    # Path B: the password form (a user with no authenticator app), and no `resource` (B11).
    with srv["client"]() as c:
        cid = register(c)
        params = authorize_params(srv, cid, resource=False)
        target = authorize_url(params)
        nxt, page = to_signin(c, target)
        assert nxt == target
        r = password_post(c, srv, "/signin", page, {"email": USER, "password": USER_PW, "next": nxt})
        assert r.status_code == 200, r.text
        assert r.json()["next"] == target
        code, consented = consent(c, srv, r.json()["next"], "Pat Example (pat@example.com)")
        token_lists_documents(c, srv, cid, code, consented)


def test_signin_next_survives_google_roundtrip(served_team):
    srv = served_team()
    srv["google"].next_identity("ann@example.com")
    with srv["client"]() as c:
        target = authorize_url(authorize_params(srv, register(c)))
        nxt, page = to_signin(c, target)
        link = google_link(page)
        assert urlsplit(link).path == "/signin/google" and parse_qs(urlsplit(link).query)["next"] == [target]
        r = through_google(c, srv, link)
        assert r.status_code == 303
        assert r.headers["location"] == target


@pytest.mark.parametrize("evil", ["https://evil.example/", "//evil.example/", "/\\evil.example/"])
def test_google_next_not_open_redirect(served_team, evil):
    srv = served_team()
    srv["google"].next_identity("ann@example.com")
    with srv["client"]() as c:
        page = c.get("/signin", params={"next": evil}).text
        assert "evil.example" not in page
        r = through_google(c, srv, google_link(page))
        assert r.status_code == 303 and r.headers["location"] == "/"
        # Straight at the Google route, past the page: still `/`.
        r = through_google(c, srv, "/signin/google?" + urlencode({"next": evil}))
        assert r.status_code == 303 and r.headers["location"] == "/"


def test_totp_step_keeps_next_and_grants_nothing_before_the_code(served_team):
    """A password admin on a team server enrols an authenticator app at sign-in: the password answers a ticket, no
    session, so the consent page is not reachable until the code is in; then the code's answer is the authorize URL."""
    srv = served_team()
    make_user(srv, "boss@example.com", "a long boss passphrase", role="admin")
    with srv["client"]() as c:
        cid = register(c)
        target = authorize_url(authorize_params(srv, cid))
        nxt, page = to_signin(c, target)
        r = password_post(c, srv, "/signin", page, {"email": "boss@example.com",
                                                     "password": "a long boss passphrase", "next": nxt})
        assert r.status_code == 200, r.text
        step = r.json()
        assert step.get("totp_enroll") and "next" not in step
        assert not signed_in(c)
        assert c.get(target).status_code == 303                     # still sent to sign in: no consent, no code
        r = password_post(c, srv, "/signin/totp", page, {"ticket": step["ticket"],
                                                          "code": totp.code(step["secret"], int(time.time())),
                                                          "next": nxt})
        assert r.status_code == 200, r.text
        assert r.json()["next"] == target
        code, consented = consent(c, srv, target, "boss@example.com")
        token_lists_documents(c, srv, cid, code, consented)


def test_forced_password_change_keeps_next_and_grants_nothing_before_it(served_team):
    srv = served_team()
    user = make_user(srv)
    with db(srv) as d:
        d.get(Account, user.id).must_change_password = True
        d.commit()
    with srv["client"]() as c:
        cid = register(c)
        target = authorize_url(authorize_params(srv, cid))
        nxt, page = to_signin(c, target)
        r = password_post(c, srv, "/signin", page, {"email": USER, "password": USER_PW, "next": nxt})
        assert r.status_code == 200, r.text
        step = r.json()
        assert step.get("change_password") and "next" not in step
        assert not signed_in(c)
        assert c.get(target).status_code == 303
        r = password_post(c, srv, "/signin/password", page, {"ticket": step["ticket"],
                                                              "password": "another long passphrase", "next": nxt})
        assert r.status_code == 200, r.text
        assert r.json()["next"] == target
        code, consented = consent(c, srv, target, "Pat Example (pat@example.com)")
        token_lists_documents(c, srv, cid, code, consented)
    with db(srv) as d:
        assert not d.scalar(select(Account).where(Account.email == USER)).must_change_password


def test_wrong_or_pending_password_on_the_oauth_path_same_answer(served_team):
    """The authorize URL as `next` changes nothing about the refusals: a wrong password and a pending account's right
    password get the same 401 and body, and neither sets a session."""
    srv = served_team()
    make_user(srv)
    with db(srv) as d:
        accounts.create(d, "wait@example.com", "Wai Ting", "password", "user", password=USER_PW)
        d.commit()
    answers = []
    for email, password in ((USER, "not the password at all"), ("wait@example.com", USER_PW)):
        srv["app"].state.backoff.reset()
        with srv["client"]() as c:
            target = authorize_url(authorize_params(srv, register(c)))
            nxt, page = to_signin(c, target)
            r = password_post(c, srv, "/signin", page, {"email": email, "password": password, "next": nxt})
            answers.append((r.status_code, r.json()))
            assert not signed_in(c)
    assert answers[0] == answers[1] and answers[0][0] == 401


def test_google_refusal_keeps_next_then_password_reaches_consent(served_team):
    """A refused Google sign-in sends the browser back to `/signin?error=…&next=<the authorize URL>`; a password
    sign-in from that page still ends on the consent page."""
    srv = served_team()
    make_user(srv)
    srv["google"].next_identity("eve@other.example", hd="other.example")      # refused: not this server's domain
    with srv["client"]() as c:
        cid = register(c)
        target = authorize_url(authorize_params(srv, cid))
        _, page = to_signin(c, target)
        r = through_google(c, srv, google_link(page))
        assert r.status_code == 303
        loc = urlsplit(r.headers["location"])
        assert loc.path == "/signin" and parse_qs(loc.query) == {"error": ["domain"], "next": [target]}
        assert not signed_in(c)
        page = c.get(loc.path + "?" + loc.query).text
        nxt = html.unescape(re.search(r'data-next="([^"]*)"', page).group(1))
        assert nxt == target and parse_qs(urlsplit(google_link(page)).query)["next"] == [target]
        srv["app"].state.backoff.reset()        # the refusal backs this address off (Task 27); not what is tested here
        r = password_post(c, srv, "/signin", page, {"email": USER, "password": USER_PW, "next": nxt})
        assert r.status_code == 200 and r.json()["next"] == target
        code, consented = consent(c, srv, target, "Pat Example (pat@example.com)")
        token_lists_documents(c, srv, cid, code, consented)


@pytest.mark.parametrize("evil", ["//evil.example", "https://evil.example", "/\\evil.example"])
def test_google_refusal_drops_hostile_next(served_team, evil):
    srv = served_team()
    srv["google"].next_identity("eve@other.example", hd="other.example")
    with srv["client"]() as c:
        r = through_google(c, srv, "/signin/google?" + urlencode({"next": evil}))
        assert r.status_code == 303
        assert r.headers["location"] == "/signin?error=domain"
        assert "evil" not in r.headers["location"]


def test_google_refusal_without_valid_state_carries_no_next(served_team):
    """A callback whose state cookie is missing names no `next`: only a verified cookie's `next` is trusted."""
    srv = served_team()
    with srv["client"]() as c:
        r = c.get("/signin/google/callback", params={"code": "x", "state": "y"})
        assert r.status_code == 303 and r.headers["location"] == "/signin?error=state"
