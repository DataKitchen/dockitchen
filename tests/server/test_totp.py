"""Step 2.6 M2, Task 29: authenticator-app codes (TOTP, RFC 6238) for admins who sign in with a password on a team
server (B16 ruling 4: `password` admins and the host-made `local` owner).

The right password alone sets no session: it answers a ticket, and `POST /signin/totp` with the ticket and a code
signs the browser in. An admin with no secret yet enrols at that sign-in. A code is accepted once, the code step backs
off on its own, a ticket grants nothing and expires after 5 minutes, and the secret is stored encrypted. Google
sign-in and single-user mode skip the code."""
from __future__ import annotations

import base64
import re
import time

import pytest
from sqlalchemy import select

from app.browser import _skip_if_no_browser  # noqa: F401  imported first: it pins Playwright's browser cache
from dockitchen import portable
from dockitchen.server import accounts, totp
from dockitchen.server.models import Account, AuditRecord, WebSession

from .harness import OWNER_EMAIL, OWNER_PASSWORD

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

CSRF = "X-DocKitchen-CSRF"
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
BOSS = "boss@example.com"
BOSS_PW = "a long boss passphrase"
KEY = b"k" * 32


# ---- RFC 6238 on its own

def test_totp_rfc6238_vectors():
    assert RFC_SECRET == "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert totp.code(RFC_SECRET, 59) == "287082"
    assert totp.code(RFC_SECRET, 1111111109) == "081804"
    assert totp.code(RFC_SECRET, 1234567890) == "005924"
    assert (totp.STEP_S, totp.DIGITS, totp.WINDOW, totp.TICKET_S) == (30, 6, 1, 300)


def test_totp_window():
    s = totp.new_secret()
    at = 1_700_000_000
    step = at // totp.STEP_S
    for d in (-1, 0, 1):
        assert totp.verify(s, totp.code(s, at + d * totp.STEP_S), at, None) == step + d
    for d in (-2, 2):
        assert totp.verify(s, totp.code(s, at + d * totp.STEP_S), at, None) is None
    assert totp.verify(s, "12345", at, None) is None and totp.verify(s, "abcdef", at, None) is None
    assert totp.verify(s, " " + totp.code(s, at)[:3] + " " + totp.code(s, at)[3:], at, None) == step


def test_totp_code_not_reused():
    s = totp.new_secret()
    at = 1_700_000_000
    c = totp.code(s, at)
    step = totp.verify(s, c, at, None)
    assert step is not None
    assert totp.verify(s, c, at, step) is None                     # the same code in its own window
    assert totp.verify(s, totp.code(s, at - 30), at, step) is None  # an older one too
    assert totp.verify(s, totp.code(s, at + 30), at, step) == step + 1


def test_new_secret_and_uri():
    s = totp.new_secret()
    assert re.fullmatch(r"[A-Z2-7]{32}", s)          # 160 bits, base32, no padding
    assert s != totp.new_secret()
    assert totp.uri(s, "a@example.com", "team") == (
        f"otpauth://totp/DocKitchen%20(team):a@example.com?secret={s}&issuer=DocKitchen%20(team)")


def test_totp_ticket_expires():
    t = totp.ticket(KEY, "acct-1", "signin", now=1000)
    assert totp.read_ticket(KEY, t, "signin", now=1299)["account"] == "acct-1"
    assert totp.read_ticket(KEY, t, "signin", now=1301) is None
    assert totp.read_ticket(KEY, t, "enroll", now=1100) is None           # bound to its purpose
    assert totp.read_ticket(b"x" * 32, t, "signin", now=1100) is None     # and to the key
    e = totp.ticket(KEY, "acct-1", "enroll", "SECRET", now=1000)
    assert totp.read_ticket(KEY, e, "enroll", now=1100)["secret"] == "SECRET"
    assert totp.read_ticket(KEY, e[:-2] + ("AA" if not e.endswith("AA") else "BB"), "enroll", now=1100) is None


def test_secret_sealed_at_rest():
    s = totp.new_secret()
    sealed = totp.seal(KEY, "acct-1", s)
    assert s not in sealed and totp.unseal(KEY, "acct-1", sealed) == s
    assert totp.unseal(KEY, "acct-2", sealed) is None                     # bound to its account
    assert totp.unseal(b"x" * 32, "acct-1", sealed) is None


def test_required_only_for_password_admins_on_a_team_server():
    class Cfg:
        single_user = False

    class Acct:
        role, method = "admin", "password"

    a = Acct()
    assert totp.required(a, Cfg)
    a.method = "local"
    assert totp.required(a, Cfg)
    a.method = "google"
    assert not totp.required(a, Cfg)
    a.method, a.role = "password", "user"
    assert not totp.required(a, Cfg)
    a.role = "admin"
    Cfg.single_user = True
    assert not totp.required(a, Cfg)


# ---- over HTTP

def page_token(c) -> str:
    r = c.get("/signin")
    assert r.status_code == 200, r.text
    return re.search(r'<meta name="dk-csrf" content="([^"]+)">', r.text).group(1)


def sign_in(c, srv, email=BOSS, password=BOSS_PW):
    return c.post("/signin", json={"email": email, "password": password, "next": "/documents"},
                  headers={"Origin": srv["url"], CSRF: page_token(c)})


def send_code(c, srv, ticket, code):
    return c.post("/signin/totp", json={"ticket": ticket, "code": code, "next": "/documents"},
                  headers={"Origin": srv["url"], CSRF: c.cookies[srv["cfg"].csrf_cookie]})


def write_headers(c, srv) -> dict:
    return {"Origin": srv["url"], "Content-Type": "application/json", CSRF: c.cookies[srv["cfg"].csrf_cookie]}


def session_set(r, srv) -> bool:
    name = srv["cfg"].session_cookie + "="
    return any(h.startswith(name) and not h.startswith(name + ";") for h in r.headers.get_list("set-cookie"))


def db(srv):
    return srv["app"].state.sessionmaker()


def account(srv, email) -> Account:
    with db(srv) as d:
        return d.scalar(select(Account).where(Account.email == email))


def make_boss(srv, *, enrolled: bool = False) -> str | None:
    """A `password` admin as `serve admin add --password-stdin` makes it; with `enrolled`, its secret (sealed)."""
    secret = totp.new_secret() if enrolled else None
    with db(srv) as d:
        a = accounts.create(d, BOSS, "Boss", "password", "admin", password=BOSS_PW, approved_by="cli")
        if secret:
            a.totp_secret = totp.seal(srv["app"].state.keys.token, str(a.id), secret)
            d.commit()
    return secret


def now_code(secret: str, shift: int = 0) -> str:
    return totp.code(secret, int(time.time()) + shift)


def actions(srv, action):
    with db(srv) as d:
        return list(d.scalars(select(AuditRecord).where(AuditRecord.action == action)))


def test_password_admin_requires_totp(served_team):
    srv = served_team()
    secret = make_boss(srv, enrolled=True)
    with srv["client"]() as c:
        r = sign_in(c, srv)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["totp"] is True and body["ticket"] and "secret" not in body
        assert not session_set(r, srv)
        assert c.get("/api/workspace").status_code == 401          # the ticket grants nothing
        ok = send_code(c, srv, body["ticket"], now_code(secret))
        assert ok.status_code == 200, ok.text
        assert ok.json() == {"ok": True, "next": "/documents"} and session_set(ok, srv)
        assert c.get("/api/workspace").status_code == 200
    with srv["client"]() as c:
        ticket = sign_in(c, srv).json()["ticket"]
        bad = send_code(c, srv, ticket, now_code(secret, 3600))
        assert bad.status_code == 401 and not session_set(bad, srv)
        assert c.get("/api/workspace").status_code == 401
    assert any(row.fields.get("reason") == "totp" for row in actions(srv, "signin_failed"))


def test_wrong_password_or_pending_admin_never_reaches_the_code_step(served_team):
    srv = served_team()
    make_boss(srv, enrolled=True)
    with db(srv) as d:
        accounts.create(d, "wait@example.org", "Wait", "password", "admin", password="a long waiting phrase")
    with srv["client"]() as c:
        wrong = sign_in(c, srv, password="not the password at all")
        srv["app"].state.backoff.reset()
        pending = sign_in(c, srv, email="wait@example.org", password="a long waiting phrase")
    assert wrong.status_code == pending.status_code == 401
    assert wrong.json() == pending.json() == {"error": "the email or password is wrong"}


def test_unenrolled_password_admin_enrolls_at_signin(served_team):
    """The live owner: a `password` admin made by `serve admin add`, no secret yet. Its next password sign-in enrols."""
    srv = served_team()
    make_boss(srv)
    with srv["client"]() as c:
        r = sign_in(c, srv)
        assert r.status_code == 200 and not session_set(r, srv)
        body = r.json()
        assert body["totp_enroll"] is True and re.fullmatch(r"[A-Z2-7]{32}", body["secret"])
        assert body["uri"] == totp.uri(body["secret"], BOSS, "team")
        assert account(srv, BOSS).totp_secret is None             # nothing stored before a code proves the app has it
        ok = send_code(c, srv, body["ticket"], now_code(body["secret"]))
        assert ok.status_code == 200 and session_set(ok, srv), ok.text
        assert c.get("/api/workspace").status_code == 200
        again = send_code(c, srv, body["ticket"], now_code(body["secret"], 30))
        assert again.status_code == 401                            # an enrol ticket is spent once the secret is set
    stored = account(srv, BOSS)
    assert stored.totp_secret and body["secret"] not in stored.totp_secret     # sealed, never the base32 text
    assert totp.unseal(srv["app"].state.keys.token, str(stored.id), stored.totp_secret) == body["secret"]
    assert stored.totp_last_step is not None
    assert len(actions(srv, "totp_enrolled")) == 1
    with srv["client"]() as c:
        nxt = sign_in(c, srv).json()
        assert nxt.get("totp") is True and "secret" not in nxt


def test_host_local_owner_enrolls_on_a_team_server(served_team):
    srv = served_team()
    with srv["client"]() as c:
        body = sign_in(c, srv, OWNER_EMAIL, OWNER_PASSWORD).json()
        assert body.get("totp_enroll") is True
        assert send_code(c, srv, body["ticket"], now_code(body["secret"])).status_code == 200


def test_code_replay_refused_over_http(served_team):
    srv = served_team()
    secret = make_boss(srv, enrolled=True)
    code = now_code(secret)
    with srv["client"]() as c:
        assert send_code(c, srv, sign_in(c, srv).json()["ticket"], code).status_code == 200
    with srv["client"]() as c:
        r = send_code(c, srv, sign_in(c, srv).json()["ticket"], code)
        assert r.status_code == 401 and not session_set(r, srv)
    with db(srv) as d:
        assert d.query(WebSession).count() == 1


def test_forged_or_foreign_ticket_refused(served_team):
    srv = served_team()
    secret = make_boss(srv, enrolled=True)
    with srv["client"]() as c:
        page_token(c)
        forged = totp.ticket(b"z" * 32, str(account(srv, BOSS).id), "signin")
        assert send_code(c, srv, forged, now_code(secret)).status_code == 401
        enroll = totp.ticket(srv["app"].state.keys.session, str(account(srv, BOSS).id), "enroll", totp.new_secret())
        r = send_code(c, srv, enroll, now_code(secret))      # an enrol ticket for an enrolled account
        assert r.status_code == 401 and not session_set(r, srv)
    assert account(srv, BOSS).totp_secret is not None


def test_single_user_owner_needs_no_totp(served):
    srv = served()
    import httpx
    with httpx.Client(base_url=srv["url"]) as c:
        r = sign_in(c, srv, OWNER_EMAIL, OWNER_PASSWORD)
        assert r.status_code == 200 and r.json().get("ok") is True and session_set(r, srv)
        assert "totp" not in r.json() and "totp_enroll" not in r.json()


def test_google_signin_skips_totp(served_team):
    from .test_google import sign_in_with_google
    srv = served_team()
    make_boss(srv, enrolled=True)
    srv["google"].next_identity(BOSS, name="Boss")
    with srv["client"]() as c:
        r = sign_in_with_google(c, srv)
        assert session_set(r, srv)
        assert c.get("/api/workspace").status_code == 200


def test_totp_failures_back_off(served_team):
    srv = served_team()
    secret = make_boss(srv, enrolled=True)
    with srv["client"]() as c:
        ticket = sign_in(c, srv).json()["ticket"]
        first = send_code(c, srv, ticket, now_code(secret, 3600))
        second = send_code(c, srv, ticket, now_code(secret, 3600))
        third = send_code(c, srv, ticket, now_code(secret))         # even the right code waits its turn
    assert first.status_code == 401
    assert second.status_code == 429 and int(second.headers["retry-after"]) >= 1
    assert third.status_code == 429 and not session_set(third, srv)
    with srv["client"]() as c:                                       # a fresh ticket does not reset the code backoff
        ticket = sign_in(c, srv).json()["ticket"]
        assert send_code(c, srv, ticket, now_code(secret)).status_code == 429


def test_totp_ticket_expires_over_http(served_team, monkeypatch):
    srv = served_team()
    secret = make_boss(srv, enrolled=True)
    with srv["client"]() as c:
        ticket = sign_in(c, srv).json()["ticket"]
        real = time.time
        monkeypatch.setattr(totp.time, "time", lambda: real() + 301)
        r = send_code(c, srv, ticket, totp.code(secret, int(real() + 301)))
        assert r.status_code == 401 and not session_set(r, srv)


# ---- enrolment from Settings

def test_account_totp_enrol_from_settings(served_team):
    srv = served_team()
    with db(srv) as d:
        accounts.create(d, "pat@example.org", "Pat", "password", "user", password="a long user phrase",
                        approved_by="cli")
    with srv["client"]() as c:
        r = sign_in(c, srv, "pat@example.org", "a long user phrase")
        assert r.json().get("ok") is True                           # a user needs no code
        info = c.get("/api/account").json()
        assert info == {"method": "password", "totp": False, "totp_required": False, "can_enrol": True,
                        "needs_password": True}
        bare = c.post("/api/account/totp.start", json={}, headers=write_headers(c, srv))
        assert bare.status_code == 400                              # a first enrolment asks the password again
        start = c.post("/api/account/totp.start", json={"password": "a long user phrase"},
                       headers=write_headers(c, srv))
        assert start.status_code == 200, start.text
        s = start.json()
        assert set(s) == {"secret", "uri", "ticket"}
        bad = c.post("/api/account/totp.confirm", json={"ticket": s["ticket"], "code": now_code(s["secret"], 3600)},
                     headers=write_headers(c, srv))
        assert bad.status_code == 400
        srv["app"].state.backoff.reset()
        ok = c.post("/api/account/totp.confirm", json={"ticket": s["ticket"], "code": now_code(s["secret"])},
                    headers=write_headers(c, srv))
        assert ok.status_code == 200, ok.text
        assert c.get("/api/account").json()["totp"] is True
        # replacing an enrolled secret needs a code from the current one
        again = c.post("/api/account/totp.start", json={}, headers=write_headers(c, srv))
        assert again.status_code == 400
    stored = account(srv, "pat@example.org")
    assert totp.unseal(srv["app"].state.keys.token, str(stored.id), stored.totp_secret) == s["secret"]
    assert len(actions(srv, "totp_enrolled")) == 1


def test_account_totp_not_for_google_accounts(served_team):
    from .test_google import sign_in_with_google
    srv = served_team()
    srv["google"].next_identity("gee@example.com", name="Gee")
    with srv["client"]() as c:
        assert session_set(sign_in_with_google(c, srv), srv)
        assert c.get("/api/account").json()["can_enrol"] is False
        r = c.post("/api/account/totp.start", json={}, headers=write_headers(c, srv))
        assert r.status_code == 403


# ---- fix round 1: the ticket is bound to its browser and spent on success; any enrolled account is asked

def test_ticket_spent_after_success(served_team):
    srv = served_team()
    secret = make_boss(srv, enrolled=True)
    with srv["client"]() as c:
        ticket = sign_in(c, srv).json()["ticket"]
        assert send_code(c, srv, ticket, now_code(secret)).status_code == 200
        again = send_code(c, srv, ticket, now_code(secret, 30))         # the same ticket, the next code
        assert again.status_code == 401 and not session_set(again, srv)
    with db(srv) as d:
        assert d.query(WebSession).count() == 1


def test_ticket_bound_to_its_browser(served_team):
    srv = served_team()
    secret = make_boss(srv, enrolled=True)
    with srv["client"]() as a, srv["client"]() as b:
        r = sign_in(a, srv)
        assert any(h.startswith(srv["cfg"].totp_cookie + "=") and "HttpOnly" in h and "Secure" in h
                   for h in r.headers.get_list("set-cookie"))
        ticket = r.json()["ticket"]
        page_token(b)
        stolen = send_code(b, srv, ticket, now_code(secret))            # no cookie: refused
        assert stolen.status_code == 401 and not session_set(stolen, srv)
        assert send_code(a, srv, ticket, now_code(secret)).status_code == 200    # the owner's browser still can


def test_enrolled_user_asked_for_code_at_next_signin(served_team):
    srv = served_team()
    with db(srv) as d:
        accounts.create(d, "pat@example.org", "Pat", "password", "user", password="a long user phrase",
                        approved_by="cli")
    with srv["client"]() as c:
        assert sign_in(c, srv, "pat@example.org", "a long user phrase").json().get("ok") is True
        s = c.post("/api/account/totp.start", json={"password": "a long user phrase"},
                   headers=write_headers(c, srv)).json()
        assert c.post("/api/account/totp.confirm", json={"ticket": s["ticket"], "code": now_code(s["secret"])},
                      headers=write_headers(c, srv)).status_code == 200
    with srv["client"]() as c:
        r = sign_in(c, srv, "pat@example.org", "a long user phrase")
        assert r.json().get("totp") is True and not session_set(r, srv)
        ok = send_code(c, srv, r.json()["ticket"], now_code(s["secret"], 30))
        assert ok.status_code == 200 and session_set(ok, srv)


def test_replacing_secret_revokes_other_sessions(served_team):
    srv = served_team()
    secret = make_boss(srv, enrolled=True)

    def clear_step():
        with db(srv) as d:
            d.get(Account, account(srv, BOSS).id).totp_last_step = None
            d.commit()

    with srv["client"]() as other, srv["client"]() as mine:
        assert send_code(other, srv, sign_in(other, srv).json()["ticket"], now_code(secret)).status_code == 200
        clear_step()
        assert send_code(mine, srv, sign_in(mine, srv).json()["ticket"], now_code(secret)).status_code == 200
        clear_step()
        s = mine.post("/api/account/totp.start", json={"code": now_code(secret)}, headers=write_headers(mine, srv))
        assert s.status_code == 200, s.text
        s = s.json()
        ok = mine.post("/api/account/totp.confirm", json={"ticket": s["ticket"], "code": now_code(s["secret"])},
                       headers=write_headers(mine, srv))
        assert ok.status_code == 200, ok.text
        assert mine.get("/api/workspace").status_code == 200
        assert other.get("/api/workspace").status_code == 401


def test_totp_address_backoff_spans_accounts(served_team):
    srv = served_team()
    secret = make_boss(srv, enrolled=True)
    with db(srv) as d:
        a = accounts.create(d, "lead@example.com", "Lead", "password", "admin", password="a long lead phrase",
                            approved_by="cli")
        lead = totp.new_secret()
        a.totp_secret = totp.seal(srv["app"].state.keys.token, str(a.id), lead)
        d.commit()
    with srv["client"]() as c:
        assert send_code(c, srv, sign_in(c, srv).json()["ticket"], now_code(secret, 3600)).status_code == 401
        ticket = sign_in(c, srv, "lead@example.com", "a long lead phrase").json()["ticket"]
        r = send_code(c, srv, ticket, now_code(lead))                # another account, the same address: waits
        assert r.status_code == 429


def test_single_user_offers_no_authenticator_app(served):
    """A single-user server never asks for a code, so Settings offers no authenticator app there (the local app's
    Settings page keeps its four panels)."""
    import httpx
    srv = served()
    with httpx.Client(base_url=srv["url"]) as c:
        assert sign_in(c, srv, OWNER_EMAIL, OWNER_PASSWORD).json().get("ok") is True
        assert c.get("/api/account").json()["can_enrol"] is False
        r = c.post("/api/account/totp.start", json={"password": OWNER_PASSWORD}, headers=write_headers(c, srv))
        assert r.status_code == 403
