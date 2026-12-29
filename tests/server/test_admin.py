"""Step 2.6 M2, Task 30: the admin pages' account operations on a team server (`server/admin_ops.py`,
`app/api/admin.py`).

Every `/api/admin/*` route takes its role check from one dependency (B16 ruling 13), so a user's call is refused, and
audited as `denied`, before any handler runs. Each operation writes one audit row naming the actor and the target. The
last active admin cannot be demoted, disabled or deleted, also when two admins act at once (M2 Review Focus 5). A role
change ends the target's sessions (B6); disabling ends its sessions and tokens (B3). An admin's password reset hands out
a temporary password that signs in only to a forced change (B16 ruling 5). Carried from earlier tasks: a returning
Google user is matched on its `sub`; an admin can clear a lost authenticator; replacing one's own authenticator ends
one's tokens too."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import threading
import time
import uuid
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import select

from app.browser import _skip_if_no_browser  # noqa: F401  imported first: it pins Playwright's browser cache
from dockitchen import portable
from dockitchen.server import accounts, admin_ops, audit, sessions, totp
from dockitchen.server.models import Account, AuditRecord, Job
from dockitchen.server.oauth.models import OAuth2Token

from .harness import OWNER_EMAIL

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

CSRF = "X-DocKitchen-CSRF"
USER = "user@example.org"
USER_PW = "a long user passphrase"
BOSS = "boss@example.org"
BOSS_PW = "a long boss passphrase"
ACCEPT = "application/json, text/event-stream"
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
REDIRECT = "http://127.0.0.1:53682/callback"
VERIFIER = "v" * 64


# ---- helpers

def db(srv):
    return srv["app"].state.sessionmaker()


def account(srv, email) -> Account | None:
    with db(srv) as d:
        return d.scalar(select(Account).where(Account.email == email))


def add(srv, email=USER, *, role="user", password=USER_PW, approved=True, enrolled=False,
        method="password") -> Account:
    with db(srv) as d:
        a = accounts.create(d, email, email.split("@")[0].title(), method, role,
                            password=password if method != "google" else None,
                            approved_by="owner" if approved else None)
        if enrolled:
            a.totp_secret = totp.seal(srv["app"].state.keys.token, str(a.id), totp.new_secret())
            d.commit()
        d.refresh(a)
        d.expunge(a)
        return a


def signed_in_client(srv, account_id) -> httpx.Client:
    """A client holding a fresh session of `account_id` (made in the database: no password or code step)."""
    with db(srv) as d:
        cookie, csrf = sessions.issue(d, d.get(Account, account_id), srv["app"].state.keys.session)
    c = srv["client"]()
    c.cookies.set(srv["cfg"].session_cookie, cookie)
    c.headers.update({"Origin": srv["url"], CSRF: csrf})
    return c


def owner_client(srv) -> httpx.Client:
    return signed_in_client(srv, srv["owner"].id)


def op(c, acct_id, name, body=None) -> httpx.Response:
    return c.post(f"/api/admin/accounts/{acct_id}.{name}", json=body or {})


def actions(srv, action) -> list[AuditRecord]:
    with db(srv) as d:
        return list(d.scalars(select(AuditRecord).where(AuditRecord.action == action).order_by(AuditRecord.id)))


def page_token(c) -> str:
    import re
    r = c.get("/signin")
    return re.search(r'<meta name="dk-csrf" content="([^"]+)">', r.text).group(1)


def password_sign_in(c, srv, email, password) -> httpx.Response:
    return c.post("/signin", json={"email": email, "password": password, "next": "/documents"},
                  headers={"Origin": srv["url"], CSRF: page_token(c)})


def session_set(r, srv) -> bool:
    name = srv["cfg"].session_cookie + "="
    return any(h.startswith(name) and not h.startswith(name + ";") for h in r.headers.get_list("set-cookie"))


def s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def oauth_pair(srv, account_id) -> dict:
    """An OAuth access and refresh token for `account_id`, through the instance's own endpoints (as Claude Code)."""
    url = srv["url"]
    with signed_in_client(srv, account_id) as c:
        csrf = c.headers[CSRF]
        r = c.post("/oauth/register", json={"client_name": "Claude Code (test)", "redirect_uris": [REDIRECT],
                                            "token_endpoint_auth_method": "none"})
        assert r.status_code == 201, r.text
        cid = r.json()["client_id"]
        params = {"response_type": "code", "client_id": cid, "redirect_uri": REDIRECT, "state": "st",
                  "code_challenge": s256(VERIFIER), "code_challenge_method": "S256", "resource": url + "/mcp"}
        r = c.post("/oauth/authorize", json={**params, "decision": "allow"}, headers={CSRF: csrf})
        assert r.status_code == 200, r.text
        code = parse_qs(urlparse(r.json()["redirect"]).query)["code"][0]
    with srv["client"]() as c:
        r = c.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
                                         "code_verifier": VERIFIER, "client_id": cid, "resource": url + "/mcp"})
        assert r.status_code == 200, r.text
        return {**r.json(), "client_id": cid}


def refresh(srv, pair) -> httpx.Response:
    with srv["client"]() as c:
        return c.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": pair["refresh_token"],
                                            "client_id": pair["client_id"]})


def mcp(srv, token) -> httpx.Response:
    return httpx.post(srv["url"] + "/mcp", content=json.dumps(INIT), verify=False, timeout=30,
                      headers={"Accept": ACCEPT, "Content-Type": "application/json", "Authorization": f"Bearer {token}"})


def active_admins(srv) -> list[str]:
    with db(srv) as d:
        return sorted(d.scalars(select(Account.user_id).where(Account.role == "admin", Account.state == "active")))


# ---- the last admin

def test_last_admin_cannot_be_demoted(served_team):
    srv = served_team()
    owner = srv["owner"]
    with owner_client(srv) as c:
        for name, body in (("role", {"role": "user"}), ("disable", {}), ("delete", {})):
            r = op(c, owner.id, name, body)
            assert r.status_code == 409, (name, r.text)
            assert r.json()["error"] == admin_ops.LAST_ADMIN
        assert c.get("/api/admin/accounts").status_code == 200        # nothing changed, the session still works
    acct = account(srv, OWNER_EMAIL)
    assert (acct.role, acct.state) == ("admin", "active")


def test_last_admin_race_two_demotions(served_team, monkeypatch):
    """Two admins each demote the other at the same moment: one wins, one gets LAST_ADMIN, one admin is left. The
    window is widened (a pause after the admin rows are read) so a check without the row lock would lose both."""
    srv = served_team()
    boss = add(srv, BOSS, role="admin", password=BOSS_PW, enrolled=True)
    owner = srv["owner"]
    real = admin_ops._lock_admins

    def slow(session):
        out = real(session)
        time.sleep(0.3)
        return out
    monkeypatch.setattr(admin_ops, "_lock_admins", slow)

    for _ in range(3):
        with db(srv) as d:
            for who in (owner.id, boss.id):
                d.get(Account, who).role = "admin"
            d.commit()
        barrier = threading.Barrier(2)
        results: list[object] = []

        def demote(actor_id, target_id):
            barrier.wait()  # noqa: B023 (threads joined in this iteration)
            with db(srv) as d:
                actor = d.get(Account, actor_id)
                try:
                    admin_ops.set_role(d, actor, target_id, role="user")
                    results.append("ok")  # noqa: B023 (threads joined in this iteration)
                except admin_ops.AdminError as e:
                    results.append(str(e))  # noqa: B023 (threads joined in this iteration)

        threads = [threading.Thread(target=demote, args=(owner.id, boss.id)),
                   threading.Thread(target=demote, args=(boss.id, owner.id))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert sorted(results) == sorted(["ok", admin_ops.LAST_ADMIN]), results
        assert len(active_admins(srv)) == 1


# ---- disable, role change, approve, decline, delete

def test_disable_ends_sessions_and_tokens(served_team):
    srv = served_team()
    user = add(srv)
    pat_token = srv["pat"](user)
    pair = oauth_pair(srv, user.id)
    with signed_in_client(srv, user.id) as uc:
        assert uc.get("/api/account").status_code == 200
        assert mcp(srv, pat_token).status_code == 200
        assert mcp(srv, pair["access_token"]).status_code == 200
        with owner_client(srv) as c:
            r = op(c, user.id, "disable")
            assert r.status_code == 200, r.text
        assert uc.get("/api/account").status_code == 401
    for token in (pat_token, pair["access_token"]):
        r = mcp(srv, token)
        assert r.status_code == 403 and r.json() == {"error": "account not active"}, r.text
        assert "www-authenticate" not in r.headers
    assert refresh(srv, pair).status_code == 400
    with db(srv) as d:
        rows = list(d.scalars(select(OAuth2Token).where(OAuth2Token.account_id == user.id)))
    assert rows and all(row.access_revoked_at for row in rows)
    assert all(row.refresh_revoked_at for row in rows if row.kind == "oauth")
    assert account(srv, USER).state == "disabled"
    with owner_client(srv) as c:
        assert op(c, user.id, "enable").status_code == 200
    assert account(srv, USER).state == "active"


def test_session_rotated_on_role_change(served_team):
    srv = served_team()
    user = add(srv, enrolled=True)
    with signed_in_client(srv, user.id) as uc, owner_client(srv) as c:
        assert uc.get("/api/account").status_code == 200
        r = op(c, user.id, "role", {"role": "admin"})
        assert r.status_code == 200, r.text
        assert r.json()["account"]["role"] == "admin"
        assert uc.get("/api/account").status_code == 401
        assert c.get("/api/admin/accounts").status_code == 200


def test_approve_makes_active_user(served_team):
    srv = served_team()
    pending = add(srv, approved=False)
    assert pending.state == "pending"
    with owner_client(srv) as c:
        r = op(c, pending.id, "approve")
        assert r.status_code == 200, r.text
    acct = account(srv, USER)
    assert (acct.state, acct.role, acct.approved_by) == ("active", "user", srv["owner"].user_id)
    with srv["client"]() as c:
        r = password_sign_in(c, srv, USER, USER_PW)
        assert r.status_code == 200 and session_set(r, srv), r.text


def test_approve_only_pending(served_team):
    srv = served_team()
    user = add(srv)
    with owner_client(srv) as c:
        assert op(c, user.id, "approve").status_code == 409
        assert op(c, user.id, "decline").status_code == 409
        assert op(c, uuid.uuid4(), "disable").status_code == 404


def test_decline_deletes_request(served_team):
    srv = served_team()
    pending = add(srv, approved=False)
    with owner_client(srv) as c:
        r = op(c, pending.id, "decline")
        assert r.status_code == 200, r.text
    assert account(srv, USER) is None
    (row,) = actions(srv, "account_declined")
    assert row.user_id == srv["owner"].user_id and row.fields["target"] == pending.user_id


def test_delete_keeps_audit_and_job_rows(served_team):
    srv = served_team()
    user = add(srv)
    with db(srv) as d:
        audit.record(d, "signin", user, ip="127.0.0.1")
        d.add(Job(id="j-deleted-1", tool="draft", requester_id=user.user_id))
        d.commit()
    srv["pat"](user)
    with owner_client(srv) as c:
        r = op(c, user.id, "delete")
        assert r.status_code == 200, r.text
    assert account(srv, USER) is None
    with db(srv) as d:
        assert d.scalars(select(AuditRecord).where(AuditRecord.account_id == user.id,
                                                   AuditRecord.action == "signin")).first() is not None
        assert d.get(Job, "j-deleted-1").requester_id == user.user_id
        assert not list(d.scalars(select(OAuth2Token).where(OAuth2Token.account_id == user.id)))
    (row,) = actions(srv, "account_deleted")
    assert row.user_id == srv["owner"].user_id
    assert row.fields["target"] == user.user_id and row.fields["email"] == USER


def test_admin_cannot_disable_or_delete_self(served_team):
    srv = served_team()
    add(srv, BOSS, role="admin", password=BOSS_PW, enrolled=True)       # not the last admin
    with owner_client(srv) as c:
        for name in ("disable", "delete"):
            r = op(c, srv["owner"].id, name)
            assert r.status_code == 409 and "another admin" in r.json()["error"]
    assert account(srv, OWNER_EMAIL).state == "active"


# ---- password reset

def test_reset_password_forces_change(served_team, caplog):
    caplog.set_level(logging.DEBUG)
    srv = served_team()
    user = add(srv)
    with signed_in_client(srv, user.id) as uc, owner_client(srv) as c:
        r = op(c, user.id, "reset-password")
        assert r.status_code == 200, r.text
        temp = r.json()["password"]
        assert len(temp) >= 12
        assert uc.get("/api/account").status_code == 401           # the reset ended the account's sessions
    with srv["client"]() as c:
        assert password_sign_in(c, srv, USER, USER_PW).status_code == 401
        srv["app"].state.backoff.reset()                            # that failure would make the next one wait
        r = password_sign_in(c, srv, USER, temp)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["change_password"] is True and body["ticket"] and not session_set(r, srv)
        assert c.get("/api/account").status_code == 401
        headers = {"Origin": srv["url"], CSRF: c.cookies[srv["cfg"].csrf_cookie]}
        weak = c.post("/signin/password", json={"ticket": body["ticket"], "password": "short"}, headers=headers)
        assert weak.status_code == 400
        same = c.post("/signin/password", json={"ticket": body["ticket"], "password": temp}, headers=headers)
        assert same.status_code == 400
        ok = c.post("/signin/password", json={"ticket": body["ticket"], "password": "a brand new passphrase",
                                              "next": "/documents"}, headers=headers)
        assert ok.status_code == 200 and session_set(ok, srv), ok.text
        assert c.get("/api/account").status_code == 200
        headers[CSRF] = c.cookies[srv["cfg"].csrf_cookie]            # the session's token now
        again = c.post("/signin/password", json={"ticket": body["ticket"], "password": "another new passphrase"},
                       headers=headers)
        assert again.status_code == 401                             # the ticket is spent
    with srv["client"]() as c:
        r = password_sign_in(c, srv, USER, "a brand new passphrase")
        assert r.status_code == 200 and session_set(r, srv), r.text
        assert password_sign_in(c, srv, USER, temp).status_code == 401
    assert not account(srv, USER).must_change_password
    with db(srv) as d:
        every = json.dumps([[r.action, r.fields] for r in d.scalars(select(AuditRecord))])
    assert temp not in every and temp not in caplog.text
    assert len(actions(srv, "password_reset")) == 1 and len(actions(srv, "password_changed")) == 1


def test_forced_change_then_totp_for_enrolled_admin(served_team):
    srv = served_team()
    boss = add(srv, BOSS, role="admin", password=BOSS_PW, enrolled=True)
    with owner_client(srv) as c:
        temp = op(c, boss.id, "reset-password").json()["password"]
    with srv["client"]() as c:
        ticket = password_sign_in(c, srv, BOSS, temp).json()["ticket"]
        r = c.post("/signin/password", json={"ticket": ticket, "password": "the boss new passphrase"},
                   headers={"Origin": srv["url"], CSRF: c.cookies[srv["cfg"].csrf_cookie]})
        assert r.status_code == 200 and r.json().get("totp") is True and not session_set(r, srv), r.text


def test_password_account_admin_only_after_totp(served_team):
    srv = served_team()
    user = add(srv)
    with owner_client(srv) as c:
        r = op(c, user.id, "role", {"role": "admin"})
        assert r.status_code == 409 and "authenticator" in r.json()["error"]
    assert account(srv, USER).role == "user"


def test_admin_create_refuses_company_email(served_team):
    srv = served_team()           # google_domain is example.com
    with owner_client(srv) as c:
        r = c.post("/api/admin/accounts.create", json={"email": "ann@example.com", "name": "Ann",
                                                       "password": USER_PW})
        assert r.status_code == 400 and "Google" in r.json()["error"]
        r = c.post("/api/admin/accounts.create", json={"email": USER, "name": "Una", "password": USER_PW})
        assert r.status_code == 201, r.text
        assert r.json()["account"]["state"] == "active"
    acct = account(srv, USER)
    assert (acct.method, acct.role, acct.approved_by) == ("password", "user", srv["owner"].user_id)


# ---- the one role dependency

ROUTES = [("GET", "/api/admin/accounts"), ("POST", "/api/admin/accounts.create"), ("GET", "/api/admin/audit")] + [
    ("POST", f"/api/admin/accounts/{{id}}.{name}") for name in
    ("approve", "decline", "disable", "enable", "delete", "reset-password", "reset-totp", "role", "revoke-tokens")]


def test_admin_routes_need_admin(served_team, monkeypatch):
    srv = served_team()
    user = add(srv)
    calls = []
    for name in ("list_accounts", "approve", "decline", "disable", "enable", "delete", "reset_password", "reset_totp",
                 "set_role", "revoke_tokens", "add_password_account", "audit_rows"):
        monkeypatch.setattr(admin_ops, name, lambda *a, _n=name, **k: calls.append(_n))
    with signed_in_client(srv, user.id) as uc:
        for method, path in ROUTES:
            r = uc.request(method, path.replace("{id}", str(srv["owner"].id)), json={} if method == "POST" else None)
            assert r.status_code == 403, (path, r.text)
    assert calls == []
    denied = [r for r in actions(srv, "denied") if r.fields.get("reason") == "needs the admin role"]
    assert len(denied) == len(ROUTES) and all(r.user_id == user.user_id for r in denied)
    with srv["client"]() as anon:
        assert anon.get("/api/admin/accounts").status_code == 401


def test_admin_ops_audited(served_team):
    srv = served_team()
    owner = srv["owner"]
    with owner_client(srv) as c:
        made = c.post("/api/admin/accounts.create", json={"email": USER, "name": "Una", "password": USER_PW})
        uid = made.json()["account"]["id"]
        pending = add(srv, "wait@example.org", approved=False)
        declined = add(srv, "no@example.org", approved=False)
        steps = [(pending.id, "approve", {}), (declined.id, "decline", {}), (uid, "disable", {}), (uid, "enable", {}),
                 (uid, "reset-password", {}), (uid, "revoke-tokens", {})]
        for target, name, body in steps:
            assert op(c, target, name, body).status_code == 200, name
        with db(srv) as d:
            a = d.get(Account, uuid.UUID(uid))
            a.totp_secret = totp.seal(srv["app"].state.keys.token, uid, totp.new_secret())
            d.commit()
        for target, name, body in [(uid, "role", {"role": "admin"}), (uid, "role", {"role": "user"}),
                                   (uid, "reset-totp", {}), (uid, "delete", {})]:
            assert op(c, target, name, body).status_code == 200, name
        listing = c.get("/api/admin/audit", params={"limit": 500}).json()["rows"]
    for action in ("account_created", "account_approved", "account_declined", "account_disabled", "account_enabled",
                   "password_reset", "tokens_revoked", "totp_reset", "admin_granted", "admin_revoked",
                   "account_deleted"):
        rows = actions(srv, action)
        assert len(rows) == 1, action
        assert rows[0].user_id == owner.user_id and rows[0].fields.get("target"), action
    assert len(listing) <= 200 and [r["id"] for r in listing] == sorted((r["id"] for r in listing), reverse=True)


def test_audit_filters(served_team):
    srv = served_team()
    user = add(srv)
    with owner_client(srv) as c:
        op(c, user.id, "disable")
        op(c, user.id, "enable")
        rows = c.get("/api/admin/audit", params={"action": "account_disabled"}).json()["rows"]
        assert [r["action"] for r in rows] == ["account_disabled"]
        mine = c.get("/api/admin/audit", params={"user": user.user_id}).json()["rows"]
        assert {r["action"] for r in mine} >= {"account_disabled", "account_enabled"}
        older = c.get("/api/admin/audit", params={"before": rows[0]["id"]}).json()["rows"]
        assert all(r["id"] < rows[0]["id"] for r in older)
        assert len(c.get("/api/admin/audit", params={"limit": 1}).json()["rows"]) == 1


def test_list_accounts_rows(served_team):
    srv = served_team()
    user = add(srv)
    add(srv, "wait@example.org", approved=False)
    srv["pat"](user)
    with owner_client(srv) as c:
        rows = {r["email"]: r for r in c.get("/api/admin/accounts").json()["accounts"]}
        pending = c.get("/api/admin/accounts", params={"state": "pending"}).json()["accounts"]
    assert rows[USER]["live_tokens"] == 1 and rows[USER]["totp"] is False and rows[USER]["role"] == "user"
    assert [r["email"] for r in pending] == ["wait@example.org"]
    assert "password_hash" not in json.dumps(rows) and "totp_secret" not in json.dumps(rows)


# ---- carried from Tasks 27 and 29

def google_sign_in(srv, c):
    from .test_google import sign_in_with_google
    return sign_in_with_google(c, srv)


def test_google_returning_user_matched_on_sub(served_team):
    srv = served_team()
    srv["google"].next_identity("ann@example.com", name="Ann", sub="sub-ann-1")
    with srv["client"]() as c:
        assert google_sign_in(srv, c).headers["location"] == "/"
    first = account(srv, "ann@example.com")
    assert first.google_sub == "sub-ann-1"
    srv["google"].next_identity("ann.new@example.com", name="Ann", sub="sub-ann-1")     # Google changed her email
    with srv["client"]() as c:
        assert google_sign_in(srv, c).headers["location"] == "/"
    with db(srv) as d:
        assert d.scalar(select(Account).where(Account.google_sub == "sub-ann-1")).id == first.id
        assert len(list(d.scalars(select(Account).where(Account.method == "google")))) == 1


def test_google_email_match_links_sub_once(served_team):
    srv = served_team()
    boss = add(srv, "boss@example.com", role="admin", password=BOSS_PW, enrolled=True)      # `serve admin add`
    srv["google"].next_identity("boss@example.com", sub="sub-boss")
    with srv["client"]() as c:
        assert google_sign_in(srv, c).headers["location"] == "/"
    assert account(srv, "boss@example.com").google_sub == "sub-boss"
    srv["google"].next_identity("boss@example.com", sub="sub-someone-else")      # a recycled address: not her account
    with srv["client"]() as c:
        r = google_sign_in(srv, c)
        assert "error=" in r.headers["location"] and not session_set(r, srv)
    assert account(srv, "boss@example.com").id == boss.id


def test_admin_resets_lost_authenticator(served_team):
    srv = served_team()
    boss = add(srv, BOSS, role="admin", password=BOSS_PW, enrolled=True)
    pat_token = srv["pat"](boss)
    pair = oauth_pair(srv, boss.id)
    with signed_in_client(srv, boss.id) as bc, owner_client(srv) as c:
        r = op(c, boss.id, "reset-totp")
        assert r.status_code == 200, r.text
        assert bc.get("/api/account").status_code == 401
    assert mcp(srv, pat_token).status_code == 401                  # a lost phone's clients go with it
    assert mcp(srv, pair["access_token"]).status_code == 401
    assert refresh(srv, pair).status_code == 400
    acct = account(srv, BOSS)
    assert acct.totp_secret is None and acct.totp_last_step is None
    (row,) = actions(srv, "totp_reset")
    assert row.user_id == srv["owner"].user_id and row.fields["target"] == boss.user_id
    with srv["client"]() as c:
        body = password_sign_in(c, srv, BOSS, BOSS_PW).json()
        assert body.get("totp_enroll") is True


def test_admin_cannot_reset_own_totp(served_team):
    """An admin replaces their own app in Settings, with a current code; the admin route refuses it."""
    srv = served_team()
    with db(srv) as d:
        d.get(Account, srv["owner"].id).totp_secret = totp.seal(srv["app"].state.keys.token, str(srv["owner"].id),
                                                                totp.new_secret())
        d.commit()
    with owner_client(srv) as c:
        r = op(c, srv["owner"].id, "reset-totp")
        assert r.status_code == 409 and "another admin" in r.json()["error"], r.text
    assert account(srv, OWNER_EMAIL).totp_secret is not None
    assert actions(srv, "totp_reset") == []


def test_replacing_own_authenticator_revokes_tokens(served_team):
    srv = served_team()
    secret = totp.new_secret()
    boss = add(srv, BOSS, role="admin", password=BOSS_PW)
    with db(srv) as d:
        d.get(Account, boss.id).totp_secret = totp.seal(srv["app"].state.keys.token, str(boss.id), secret)
        d.commit()
    pat_token = srv["pat"](boss)
    pair = oauth_pair(srv, boss.id)
    with signed_in_client(srv, boss.id) as bc:
        s = bc.post("/api/account/totp.start", json={"code": totp.code(secret, int(time.time()))})
        assert s.status_code == 200, s.text
        s = s.json()
        ok = bc.post("/api/account/totp.confirm",
                     json={"ticket": s["ticket"], "code": totp.code(s["secret"], int(time.time()))})
        assert ok.status_code == 200, ok.text
        assert bc.get("/api/account").status_code == 200            # this browser keeps its session
    assert mcp(srv, pat_token).status_code == 401
    assert mcp(srv, pair["access_token"]).status_code == 401
    assert refresh(srv, pair).status_code == 400
    assert len(actions(srv, "tokens_revoked")) == 1
