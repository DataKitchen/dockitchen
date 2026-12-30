"""Step 2.6 M1, Task 15: web sessions (signed, per instance, 12 h idle and 7 days absolute, revoked server side), the
sign-in page (a `fetch` JSON post with the CSRF header), CSRF, the machine paths, the role check, the sign-in backoff
and the rate limiter."""
from __future__ import annotations

import datetime as dt
import re
import time
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import Depends
from fastapi.responses import HTMLResponse
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from dockitchen import portable
from dockitchen.server import accounts, db, dbupgrade, gate, passwords, ratelimit, sessions
from dockitchen.server.models import Account, WebSession

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

GOOD = "correct horse battery"
CSRF = "X-DocKitchen-CSRF"
KEY = b"k" * 32


# ---- helpers

def add_test_routes(app) -> None:
    """Routes standing in for the web app (Task 16): a page, an API read, an API write and an admin read."""
    @app.get("/test/page", dependencies=[Depends(gate.require_session)])
    def page():
        return HTMLResponse("<p>page</p>")

    @app.get("/api/test/me")
    def me(ws=Depends(gate.require_session)):
        return {"user_id": ws.account.user_id, "role": ws.account.role}

    @app.post("/api/test/change", dependencies=[Depends(gate.require_session), Depends(gate.require_csrf)])
    def change():
        return {"ok": True}

    @app.get("/api/test/admin", dependencies=[Depends(gate.require_role("admin"))])
    def admin():
        return {"ok": True}

    @app.get("/mcp/test-cookie", dependencies=[Depends(gate.require_session)])
    def mcp_cookie():
        return {"ok": True}


def client(srv) -> httpx.Client:
    return httpx.Client(base_url=srv["url"], follow_redirects=False, timeout=30)


def page_token(c: httpx.Client) -> str:
    r = c.get("/signin")
    assert r.status_code == 200, r.text
    m = re.search(r'<meta name="dk-csrf" content="([^"]+)">', r.text)
    assert m, r.text
    return m.group(1)


def sign_in(c: httpx.Client, srv, email="owner@example.com", pw=GOOD, token=None, **kw) -> httpx.Response:
    token = page_token(c) if token is None else token
    headers = {"Origin": srv["url"], CSRF: token, **kw.pop("headers", {})}
    return c.post("/signin", json={"email": email, "password": pw, **kw}, headers=headers)


def write_headers(c: httpx.Client, srv) -> dict:
    """What the web app's fetch sends on a change: Origin, JSON, and the session's CSRF token."""
    return {"Origin": srv["url"], "Content-Type": "application/json", CSRF: c.cookies[srv["cfg"].csrf_cookie]}


def set_cookies(r: httpx.Response) -> dict[str, str]:
    """Set-Cookie headers by cookie name."""
    return {h.split("=", 1)[0]: h for h in r.headers.get_list("set-cookie")}


def flags(header: str) -> set[str]:
    return {p.strip().split("=")[0].lower() for p in header.split(";")[1:]}


@pytest.fixture
def srv(served):
    return served(routes=add_test_routes)


@pytest.fixture
def sess(pg):
    eng = db.init_engine(pg)
    dbupgrade.upgrade(eng)
    with Session(eng) as s:
        yield s
    eng.dispose()


def _owner(sess) -> Account:
    return accounts.create(sess, "owner@example.com", "Owner", "local", "admin", password=GOOD, approved_by="owner")


# ---- sign-in, cookies, rotation

def test_signin_sets_flags_and_rotates_id(srv):
    cfg = srv["cfg"]
    with client(srv) as c:
        r = c.get("/signin")
        pre = set_cookies(r)[cfg.csrf_cookie]
        assert flags(pre) >= {"samesite", "path", "max-age"} and "httponly" not in flags(pre)
        assert "secure" not in flags(pre)                          # loopback http (C3)
        assert "SameSite=Lax" in pre and "Path=/" in pre and f"Max-Age={sessions.ABSOLUTE_S}" in pre

        r = sign_in(c, srv)
        assert r.status_code == 200, r.text
        assert r.json()["next"] == "/"
        got = set_cookies(r)
        s1 = got[cfg.session_cookie]
        assert {"httponly", "samesite", "path", "max-age"} <= flags(s1) and "secure" not in flags(s1)
        assert "SameSite=Lax" in s1 and "Path=/" in s1 and f"Max-Age={sessions.ABSOLUTE_S}" in s1
        assert "httponly" not in flags(got[cfg.csrf_cookie])     # the page reads it; the session cookie it cannot
        first = c.cookies[cfg.session_cookie]
        assert c.get("/api/test/me").json()["user_id"] == "owner"

        r = sign_in(c, srv, token=c.cookies[cfg.csrf_cookie])    # signed in already: the session's token
        assert r.status_code == 200, r.text
        second = c.cookies[cfg.session_cookie]
        assert second != first                                    # the id is rotated at sign-in
        assert c.get("/api/test/me").status_code == 200
    with httpx.Client(base_url=srv["url"], cookies={cfg.session_cookie: first}) as old:
        assert old.get("/api/test/me").status_code == 401         # ... and the old one is revoked


@pytest.mark.filterwarnings("ignore:Using `httpx` with `starlette.testclient` is deprecated")
def test_secure_flag_over_https(pg, tmp_path):
    """Behind https (here a public URL, not loopback) both cookies carry Secure."""
    from fastapi.testclient import TestClient

    from dockitchen import server as server_mod
    from dockitchen.server.config import ServerConfig
    from dockitchen.server.statedir import Keys
    eng = db.init_engine(pg)
    dbupgrade.upgrade(eng)
    with Session(eng) as s:
        _owner(s)
    cfg = ServerConfig(state_dir=tmp_path / "state", workspace=tmp_path, instance="team", single_user=False,
                       public_url="https://dk.example.com")
    app = server_mod.create_app(cfg, executor=MagicMock(engine=eng), keys=Keys(token=b"t" * 32, session=KEY))
    c = TestClient(app, base_url="https://dk.example.com")
    r = c.get("/signin")
    assert "secure" in flags(set_cookies(r)[cfg.csrf_cookie])
    token = re.search(r'name="dk-csrf" content="([^"]+)"', r.text).group(1)
    r = c.post("/signin", json={"email": "owner@example.com", "password": GOOD},
               headers={"Origin": "https://dk.example.com", CSRF: token})
    assert r.status_code == 200, r.text
    assert all("secure" in flags(h) for h in set_cookies(r).values())
    eng.dispose()


def test_cookie_names_carry_instance(served):
    srv = served("team", routes=add_test_routes)
    with client(srv) as c:
        assert "dk_team_csrf" in set_cookies(c.get("/signin"))
        r = sign_in(c, srv)
        assert r.status_code == 200, r.text
        assert {"dk_team_session", "dk_team_csrf"} <= set(set_cookies(r))
        assert not [n for n in set_cookies(r) if n.startswith("dk_default")]


def test_other_instance_cookie_ignored(served):
    a = served("alpha", routes=add_test_routes)
    b = served("beta", routes=add_test_routes)
    with client(a) as ca, client(b) as cb:
        assert sign_in(ca, a).status_code == 200
        jar = dict(ca.cookies)
        with httpx.Client(base_url=b["url"], cookies=jar, follow_redirects=False) as stolen:
            r = stolen.get("/test/page")
            assert r.status_code == 303 and r.headers["location"].startswith("/signin")
            assert stolen.get("/api/test/me").status_code == 401
        # A's value under B's name: B's key and table do not know it.
        forged = {b["cfg"].session_cookie: jar[a["cfg"].session_cookie]}
        with httpx.Client(base_url=b["url"], cookies=forged) as f:
            assert f.get("/api/test/me").status_code == 401
        assert sign_in(cb, b).status_code == 200
        r = cb.post("/signout", headers=write_headers(cb, b))
        assert r.status_code == 200, r.text
        assert cb.get("/api/test/me").status_code == 401
        assert ca.get("/api/test/me").status_code == 200           # signing out of B leaves A signed in
        assert ca.get("/test/page").status_code == 200


def test_signout_revokes_server_side(srv):
    cfg = srv["cfg"]
    with client(srv) as c:
        assert sign_in(c, srv).status_code == 200
        value = c.cookies[cfg.session_cookie]
        r = c.post("/signout", headers=write_headers(c, srv))
        assert r.status_code == 200, r.text
        cleared = set_cookies(r)[cfg.session_cookie]
        assert "Max-Age=0" in cleared
    # The browser dropped the cookie; a copy kept elsewhere is dead too.
    with httpx.Client(base_url=srv["url"], cookies={cfg.session_cookie: value}) as copy:
        assert copy.get("/api/test/me").status_code == 401
    with db.session() as s:
        row = s.scalars(select(WebSession)).one()
        assert row.revoked is not None


def test_no_session_page_redirects_api_401(srv):
    with client(srv) as c:
        r = c.get("/test/page?x=1")
        assert r.status_code == 303 and r.headers["location"] == "/signin?next=%2Ftest%2Fpage%3Fx%3D1"
        assert c.get("/api/test/me").status_code == 401
    with httpx.Client(base_url=srv["url"], cookies={srv["cfg"].session_cookie: "garbage.sig"}) as c:
        assert c.get("/api/test/me").status_code == 401


def test_next_stays_on_this_server(srv):
    with client(srv) as c:
        for bad in ("//evil.example/x", "https://evil.example", "/\\evil.example", "javascript:alert(1)", "",
                    "/\t/evil.example", "/\n/evil.example", "\\\\evil.example", " /x", "evil.example", "http:/x",
                    "/x y", "/caf\u00e9"):
            r = sign_in(c, srv, next=bad)
            assert r.status_code == 200 and r.json()["next"] == "/", bad
        assert sign_in(c, srv, next="/documents/x?y=1").json()["next"] == "/documents/x?y=1"
        page = c.get("/signin", params={"next": '"><script>alert(1)</script>'}).text
        assert "<script>alert(1)" not in page
        # 0.7.3: the page is filled in one pass, so a `next` naming a placeholder stays text, never the join form
        page = c.get("/signin", params={"next": "/{{join}}{{google}}"}).text
        assert 'data-next="/{{join}}{{google}}"' in page and page.count('id="dk-join"') <= 1


def test_signin_page_uses_the_nonce_and_posts_json(srv):
    with client(srv) as c:
        r = c.get("/signin")
        csp = r.headers["content-security-policy"]
        nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
        scripts = re.findall(r"<script\b[^>]*>", r.text)
        assert scripts and all(f'nonce="{nonce}"' in s for s in scripts)
        assert "fetch(" in r.text and CSRF in r.text and "application/json" in r.text
        form = re.search(r"<form\b[^>]*>", r.text).group(0)
        assert 'method="post"' in form and "action=" not in form     # never a GET with the password in the URL
        assert r.headers["cache-control"] == "no-store"


# ---- expiry and revocation (the store)

def test_idle_expiry_12h(sess):
    owner = _owner(sess)
    cookie, _csrf = sessions.issue(sess, owner, KEY)
    t0 = sess.scalars(select(WebSession)).one().last_seen
    assert sessions.load(sess, cookie, KEY, t0 + dt.timedelta(hours=11, minutes=59)) is not None
    t1 = t0 + dt.timedelta(hours=11, minutes=59)                    # that load counted as activity
    assert sessions.load(sess, cookie, KEY, t1 + dt.timedelta(seconds=sessions.IDLE_S - 1)) is not None
    t2 = t1 + dt.timedelta(seconds=sessions.IDLE_S - 1)
    assert sessions.load(sess, cookie, KEY, t2 + dt.timedelta(seconds=sessions.IDLE_S + 1)) is None
    assert sessions.IDLE_S == 12 * 3600


def test_absolute_expiry_7d(sess):
    owner = _owner(sess)
    cookie, _ = sessions.issue(sess, owner, KEY)
    t = sess.scalars(select(WebSession)).one().created
    end = t + dt.timedelta(seconds=sessions.ABSOLUTE_S)
    while t + dt.timedelta(hours=11) < end:                          # active all week, never idle
        t += dt.timedelta(hours=11)
        assert sessions.load(sess, cookie, KEY, t) is not None
    assert sessions.load(sess, cookie, KEY, end) is None
    assert sessions.ABSOLUTE_S == 7 * 86400


def test_session_row_stores_only_a_hash(sess):
    owner = _owner(sess)
    cookie, csrf = sessions.issue(sess, owner, KEY)
    row = sess.scalars(select(WebSession)).one()
    sid = cookie.split(".")[0]
    import hashlib
    assert row.id_hash == hashlib.sha256(sid.encode()).hexdigest()
    assert sid not in str([getattr(row, c.key) for c in WebSession.__table__.columns])
    assert csrf != sid and csrf not in cookie
    assert sessions.load(sess, cookie, b"other key" * 4, row.created) is None        # signed by this key only
    assert sessions.load(sess, sid + ".AAAA", KEY, row.created) is None
    assert sessions.load(sess, "", KEY, row.created) is None
    assert sessions.load(sess, None, KEY, row.created) is None


def test_revoke_and_revoke_all(sess):
    owner = _owner(sess)
    other = accounts.create(sess, "u@example.com", "U", "password", "user", password=GOOD, approved_by="owner")
    c1, _ = sessions.issue(sess, owner, KEY)
    c2, _ = sessions.issue(sess, owner, KEY)
    c3, _ = sessions.issue(sess, other, KEY)
    now = dt.datetime.now(dt.UTC)
    assert sessions.revoke(sess, c1, KEY) is True
    assert sessions.load(sess, c1, KEY, now) is None and sessions.load(sess, c2, KEY, now) is not None
    assert sessions.revoke_all(sess, owner.id) == 1
    assert sessions.load(sess, c2, KEY, now) is None
    assert sessions.load(sess, c3, KEY, now) is not None


def test_disabled_account_session_refused(srv):
    with client(srv) as c:
        assert sign_in(c, srv).status_code == 200
        assert c.get("/api/test/me").status_code == 200
        with db.session() as s:
            s.execute(update(Account).where(Account.email == "owner@example.com").values(state="disabled"))
        assert c.get("/api/test/me").status_code == 401              # the live session ends at once
        r = sign_in(c, srv)
        assert r.status_code == 403 and "disabled" in r.json()["error"]
        assert srv["cfg"].session_cookie not in set_cookies(r)


# ---- CSRF and the 2.5 refusals (C4, C17)

def test_post_without_csrf_header_403(srv):
    with client(srv) as c:
        assert sign_in(c, srv).status_code == 200
        h = write_headers(c, srv)
        del h[CSRF]
        assert c.post("/api/test/change", headers=h, content="{}").status_code == 403
        assert c.post("/signout", headers=h).status_code == 403
        assert c.get("/api/test/me").status_code == 200               # not signed out by the refused post


def test_post_wrong_csrf_header_403(srv):
    with client(srv) as c:
        assert sign_in(c, srv).status_code == 200
        assert c.post("/api/test/change", headers={**write_headers(c, srv), CSRF: "nope"}, content="{}").status_code == 403
        assert c.post("/api/test/change", headers=write_headers(c, srv), content="{}").status_code == 200
        pre = page_token(httpx.Client(base_url=srv["url"]))           # a pre-session token is not a session's
        assert c.post("/api/test/change", headers={**write_headers(c, srv), CSRF: pre}, content="{}").status_code == 403


def test_signin_json_with_csrf_ok_and_form_post_403(srv):
    with client(srv) as c:
        token = page_token(c)
        form = c.post("/signin", data={"email": "owner@example.com", "password": GOOD},
                      headers={"Origin": srv["url"], CSRF: token})
        assert form.status_code == 403 and srv["cfg"].session_cookie not in set_cookies(form)
        bare = c.post("/signin", json={"email": "owner@example.com", "password": GOOD}, headers={"Origin": srv["url"]})
        assert bare.status_code == 403
        wrong = c.post("/signin", json={"email": "owner@example.com", "password": GOOD},
                       headers={"Origin": srv["url"], CSRF: token + "x"})
        assert wrong.status_code == 403
        r = c.post("/signin", json={"email": "owner@example.com", "password": GOOD},
                   headers={"Origin": srv["url"], CSRF: token})
        assert r.status_code == 200, r.text
    # The token must match this browser's cookie (double submit): another browser's token is refused.
    with client(srv) as c1, client(srv) as c2:
        t1, _ = page_token(c1), page_token(c2)
        r = c2.post("/signin", json={"email": "owner@example.com", "password": GOOD},
                    headers={"Origin": srv["url"], CSRF: t1})
        assert r.status_code == 403
    with client(srv) as c:                                           # a cookie the server did not sign is refused
        c.cookies.set(srv["cfg"].csrf_cookie, "forged")
        r = c.post("/signin", json={"email": "owner@example.com", "password": GOOD},
                   headers={"Origin": srv["url"], CSRF: "forged"})
        assert r.status_code == 403


def test_machine_paths_exact(srv):
    form = {"grant_type": "authorization_code", "code": "x"}
    with client(srv) as c:
        for path in ("/oauth/tokenx", "/api/oauth/token", "/oauth/token/", "/oauth/Token", "/oauth/token/x"):
            assert c.post(path, data=form).status_code == 403, path
        for path in gate.MACHINE_PATHS:      # no Origin, no CSRF, form-encoded: let through to the route (Task 18)
            r = c.post(path, data=form)
            assert r.status_code in (400, 401), (path, r.status_code, r.text)
            assert "error" in r.json() and "Origin" not in r.text and "CSRF" not in r.text, path
        assert c.request("OPTIONS", "/oauth/token").status_code == 403
    assert gate.MACHINE_PATHS == ("/oauth/register", "/oauth/token", "/oauth/revoke")


def test_origin_and_fetch_site_refused(srv):
    with client(srv) as c:
        assert sign_in(c, srv).status_code == 200
        h = write_headers(c, srv)
        for origin in ("http://evil.example", f"http://127.0.0.1:{srv['port'] + 1}", "null"):
            assert c.post("/api/test/change", headers={**h, "Origin": origin}, content="{}").status_code == 403
            assert c.get("/api/test/me", headers={"Origin": origin}).status_code == 403
        no_origin = {k: v for k, v in h.items() if k != "Origin"}
        r = c.post("/api/test/change", headers=no_origin, content="{}")
        assert r.status_code == 403 and "Origin" in r.json()["error"]
        assert c.get("/api/test/me", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert c.get("/api/test/me", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
        for ctype in ("application/x-www-form-urlencoded", "text/plain", "multipart/form-data; b=x"):
            assert c.post("/api/test/change", headers={**h, "Content-Type": ctype}, content="{}").status_code == 403


# ---- the role check

def test_admin_route_403_for_user(srv):
    with db.session() as s:
        accounts.create(s, "user@example.com", "User", "password", "user", password=GOOD, approved_by="owner")
    with client(srv) as u, client(srv) as o:
        assert sign_in(u, srv, email="user@example.com").status_code == 200
        assert u.get("/api/test/admin").status_code == 403
        assert sign_in(o, srv).status_code == 200
        assert o.get("/api/test/admin").status_code == 200
    with client(srv) as anon:
        assert anon.get("/api/test/admin").status_code == 401


# ---- no account-existence oracle

def test_signin_same_answer_and_work_for_unknown_no_password_and_wrong(srv, monkeypatch):
    with db.session() as s:
        accounts.create(s, "google@example.com", "G", "google", "user", approved_by="owner")    # no password set
    calls = []
    real = passwords.verify

    def spy(pw, hashed):
        calls.append(hashed)
        return real(pw, hashed)
    monkeypatch.setattr(passwords, "verify", spy)
    answers = []
    for email in ("nobody@example.com", "google@example.com", "owner@example.com"):
        with client(srv) as c:
            r = sign_in(c, srv, email=email, pw="wrong password here")
            answers.append((r.status_code, r.json()))
        srv["app"].state.backoff.reset()
    assert answers[0] == answers[1] == answers[2] and answers[0][0] == 401
    assert len(calls) == 3 and all(isinstance(h, str) and h.startswith("$2") for h in calls)   # one bcrypt each


# ---- backoff and the rate limiter

def test_backoff_doubles_to_5_minutes():
    now = [1000.0]
    b = ratelimit.Backoff(start=1.0, cap=300.0, clock=lambda: now[0])
    assert b.delay("k") == 0
    steps = []
    for _ in range(12):
        b.fail("k")
        steps.append(b.delay("k"))
        now[0] += b.delay("k")                                      # wait it out, then fail again
    assert steps == [1, 2, 4, 8, 16, 32, 64, 128, 256, 300, 300, 300]
    assert ratelimit.Backoff().start == 1.0 and ratelimit.Backoff().cap == 300.0


def test_backoff_per_account_not_lockout(srv, monkeypatch):
    now = [0.0]
    b = ratelimit.Backoff(clock=lambda: now[0])
    for _ in range(40):
        b.fail("acct:victim@example.com")
    assert 0 < b.delay("acct:victim@example.com") <= 300            # a delay, never a lockout
    assert b.delay("acct:someone-else@example.com") == 0            # per account
    now[0] += 300
    assert b.delay("acct:victim@example.com") == 0                  # after the wait the owner may try
    b.ok("acct:victim@example.com")
    b.fail("acct:victim@example.com")
    assert b.delay("acct:victim@example.com") == 1                  # a success starts it over

    # Through the server: a wrong password delays the next try, and the right one works after the wait. The server's
    # clock stands still in between: on the real one the 1 s wait (counted from before the slow password check) could
    # end before the next request arrived on a slow runner, and the server rightly let it in.
    backoff, at = srv["app"].state.backoff, [1000.0]
    backoff.reset()
    monkeypatch.setattr(backoff, "clock", lambda: at[0])
    with client(srv) as c:
        assert sign_in(c, srv, pw="wrong password here").status_code == 401
        r = sign_in(c, srv)
        assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
        at[0] += int(r.headers["retry-after"])
        assert sign_in(c, srv).status_code == 200


def test_backoff_keys_address_and_account():
    assert ratelimit.address_key("203.0.113.9") == "ip:203.0.113.9"
    assert ratelimit.address_key("2001:db8:1:2:3:4:5:6") == ratelimit.address_key("2001:db8:1:2:ffff::1")  # one /64
    assert ratelimit.address_key("2001:db8:1:2::1") != ratelimit.address_key("2001:db8:1:3::1")
    assert ratelimit.address_key(None) == ratelimit.UNKNOWN                # one strict bucket, never a free pass
    assert ratelimit.address_key("127.0.0.1") == "ip:127.0.0.1"          # loopback is an address like any other
    assert ratelimit.account_key(" Owner@Example.com ") == "acct:owner@example.com"


def test_rate_limiter_window_and_unknown_bucket():
    now = [0.0]
    rl = ratelimit.RateLimiter(3, 3600, clock=lambda: now[0])
    assert [rl.allow("ip:a") for _ in range(4)] == [True, True, True, False]
    assert rl.allow("ip:b")
    now[0] += 3601
    assert rl.allow("ip:a")
    # Every request with no known client shares one bucket.
    u = ratelimit.RateLimiter(2, 60, clock=lambda: now[0])
    keys = [ratelimit.address_key(None) for _ in range(3)]
    assert [u.allow(k) for k in keys] == [True, True, False]


def test_client_ip_none_when_unknown():
    req = MagicMock()
    req.client = None
    assert gate.client_ip(req, MagicMock()) is None
    req.client = MagicMock(host="198.51.100.7")
    assert gate.client_ip(req, MagicMock()) == "198.51.100.7"


def test_memory_bounded():
    now = [0.0]
    b = ratelimit.Backoff(clock=lambda: now[0], max_keys=100)
    for i in range(1000):
        b.fail(f"ip:{i}")
    assert len(b) <= 100
    rl = ratelimit.RateLimiter(5, 60, clock=lambda: now[0], max_keys=100)
    for i in range(1000):
        rl.allow(f"ip:{i}")
    assert len(rl) <= 100


def test_audit_stub_records_nothing():
    from dockitchen.server import audit
    assert audit.record(None, "signin", None, ip="x") is None


def test_mcp_skips_only_the_origin_required_and_json_rules(srv):
    """Claude Code posts to /mcp with a bearer token and no Origin: that reaches the app (404 until Task 19), while a
    foreign Origin, a cross-site fetch or OPTIONS is still refused."""
    with client(srv) as c:
        assert c.post("/mcp", content=b"{}", headers={"Content-Type": "application/json"}).status_code not in (403,)
        assert c.delete("/mcp").status_code != 403
        assert c.post("/mcp", content=b"{}", headers={"Origin": "http://evil.example"}).status_code == 403
        assert c.post("/mcp", content=b"{}", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert c.request("OPTIONS", "/mcp").status_code == 403
        assert c.post("/mcpx", data={"a": "b"}).status_code == 403       # not /mcp: every rule applies


def test_oversized_fields_refused_before_any_work(srv):
    with client(srv) as c:
        assert sign_in(c, srv, email="a" * 400 + "@example.com").status_code == 422
        assert sign_in(c, srv, pw="x" * 2000).status_code == 422
    assert len(srv["app"].state.backoff) == 0


def test_signin_page_in_a_browser(srv, monkeypatch):
    """The page itself, in Chromium: the nonce'd script runs under the CSP, the fetch signs in, and the browser lands
    on `next` holding an HttpOnly session cookie; a wrong password shows the message and sets nothing."""
    import os
    import pwd
    from pathlib import Path
    pw_mod = pytest.importorskip("playwright.sync_api")
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)     # tests run under a tmp HOME; the browsers are in the real one
    for cache in (real_home / "Library" / "Caches" / "ms-playwright", real_home / ".cache" / "ms-playwright"):
        if cache.is_dir() and "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
            monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(cache))
    pw = pw_mod.sync_playwright().start()
    try:
        try:
            browser = pw.chromium.launch()
        except Exception as e:       # noqa: BLE001 - skip only when the binary is missing
            if "Executable doesn't exist" not in str(e):
                raise
            pytest.skip(f"Playwright browsers not installed: {e}")
        page = browser.new_page()
        errors = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.goto(srv["url"] + "/signin?next=/test/page")
        page.fill("input[name=email]", "owner@example.com")
        page.fill("input[name=password]", "wrong password here")
        page.click("button[type=submit]")
        page.wait_for_selector("#dk-msg:not(:empty)")
        assert "wrong" in page.text_content("#dk-msg")
        assert not [c for c in page.context.cookies() if c["name"] == srv["cfg"].session_cookie]
        srv["app"].state.backoff.reset()
        page.fill("input[name=password]", GOOD)
        page.click("button[type=submit]")
        page.wait_for_url(srv["url"] + "/test/page")
        assert "page" in page.text_content("body")
        (cookie,) = [c for c in page.context.cookies() if c["name"] == srv["cfg"].session_cookie]
        assert cookie["httpOnly"] and cookie["sameSite"] == "Lax"
        assert not [e for e in errors if "Content Security Policy" in e]
        browser.close()
    finally:
        pw.stop()


# ---- fix round 1

def test_concurrent_wrong_guesses_reach_the_password_check_once(srv, monkeypatch):
    """N parallel wrong-password posts: the backoff slot is reserved before bcrypt runs, so at most one per window
    reaches the password check; the rest get the backoff answer."""
    import threading
    calls = []
    real = passwords.verify

    def spy(pw, hashed):
        calls.append(1)
        time.sleep(0.2)                                 # widen the window the race needs
        return real(pw, hashed)
    monkeypatch.setattr(passwords, "verify", spy)
    tokens = []
    clients = [client(srv) for _ in range(8)]
    for c in clients:
        tokens.append(page_token(c))
    barrier = threading.Barrier(len(clients))
    statuses = [None] * len(clients)

    def go(i):
        barrier.wait()
        statuses[i] = sign_in(clients[i], srv, pw="wrong password here", token=tokens[i]).status_code
    threads = [threading.Thread(target=go, args=(i,)) for i in range(len(clients))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    for c in clients:
        c.close()
    assert len(calls) == 1, statuses
    assert sorted(statuses) == [401] + [429] * (len(clients) - 1)


def test_backoff_attempt_is_atomic_for_the_unknown_bucket():
    import threading
    b = ratelimit.Backoff()
    barrier = threading.Barrier(16)
    got = []

    def go():
        barrier.wait()
        got.append(b.attempt(ratelimit.UNKNOWN).wait)
    threads = [threading.Thread(target=go) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert got.count(0) == 1 and all(w >= 1 for w in got if w)


def test_backoff_attempt_reserves_and_refund_gives_back():
    now = [0.0]
    b = ratelimit.Backoff(clock=lambda: now[0])
    r = b.attempt("ip:a", "acct:x")
    assert r.wait == 0 and b.delay("ip:a") == 1 and b.delay("acct:x") == 1     # reserved before any check
    assert b.attempt("ip:a", "acct:y").wait == 1 and b.delay("acct:y") == 0     # refused: nothing reserved
    b.refund(r, "ip:a")
    b.ok("acct:x")
    assert b.delay("ip:a") == 0 and b.delay("acct:x") == 0
    now[0] += 1
    for _ in range(3):
        assert b.attempt("ip:a").wait == 0
        now[0] += b.delay("ip:a")
    assert b.delay("ip:a") == 0 and b.attempt("ip:a").wait == 0 and b.delay("ip:a") == 8   # doubling as fail()


def test_successful_signins_do_not_slow_the_address(srv):
    for _ in range(4):
        with client(srv) as c:
            assert sign_in(c, srv).status_code == 200


def test_cross_site_top_level_navigation_allowed_and_the_rest_refused(srv):
    nav = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
    with client(srv) as c:
        assert sign_in(c, srv).status_code == 200
        assert c.get("/test/page", headers=nav).status_code == 200                  # a link from Slack or webmail
        assert c.head("/test/page", headers=nav).status_code != 403
        assert c.get("/signin", headers={**nav, "Sec-Fetch-Site": "same-site"}).status_code == 200
        for over in ({"Sec-Fetch-Mode": "cors"}, {"Sec-Fetch-Mode": "no-cors"}, {"Sec-Fetch-Dest": "iframe"},
                     {"Sec-Fetch-Dest": "image"}, {"Sec-Fetch-Dest": "empty"}, {"Sec-Fetch-Mode": "nested-navigate"}):
            assert c.get("/api/test/me", headers={**nav, **over}).status_code == 403, over
        no_dest = {k: v for k, v in nav.items() if k != "Sec-Fetch-Dest"}
        assert c.get("/test/page", headers=no_dest).status_code == 403
        assert c.get("/test/page", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert c.post("/api/test/change", headers={**write_headers(c, srv), **nav}, content="{}").status_code == 403


def test_mcp_never_authenticates_by_cookie(srv):
    with client(srv) as c:
        assert sign_in(c, srv).status_code == 200
        assert c.get("/test/page").status_code == 200
        assert c.get("/mcp/test-cookie").status_code == 401


def test_signin_with_live_session_accepts_a_presession_token(srv):
    """A second tab opened before signing in elsewhere: its pre-session token still signs in (and rotates)."""
    with client(srv) as c:
        tab2 = page_token(c)
        assert sign_in(c, srv).status_code == 200
        first = c.cookies[srv["cfg"].session_cookie]
        c.cookies.set(srv["cfg"].csrf_cookie, tab2)           # the other tab's double-submit cookie value
        assert sign_in(c, srv, token=tab2).status_code == 200
        assert c.cookies[srv["cfg"].session_cookie] != first


def test_inline_style_carries_the_nonce(srv):
    with client(srv) as c:
        r = c.get("/signin")
        nonce = re.search(r"'nonce-([^']+)'", r.headers["content-security-policy"]).group(1)
        styles = re.findall(r"<style\b[^>]*>", r.text)
        assert styles and all(f'nonce="{nonce}"' in t for t in styles)


def test_evict_address_keys_before_account_keys():
    now = [0.0]
    b = ratelimit.Backoff(clock=lambda: now[0], max_keys=10)
    for _ in range(3):
        b.fail("acct:victim@example.com")
    for i in range(50):
        for _ in range(9):
            b.fail(f"ip:{i}")                   # waits longer than the victim's: still evicted first
    assert b.delay("acct:victim@example.com") == 4
