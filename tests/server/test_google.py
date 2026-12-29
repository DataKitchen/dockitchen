"""Step 2.6 M2, Task 27: Google sign-in for a team server. The ID token's `hd` and `email_verified` are checked (the
email's domain never is), `state` and `nonce` are bound to the browser by a signed, HttpOnly cookie, the code exchange
uses PKCE, and an existing account (a `password` admin made by `serve admin add`) is reached by its email.

No test talks to Google: unit tests sign tokens with a test key, route tests use `FakeGoogle` (`fake_google.py`)."""
from __future__ import annotations

import logging
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import func, select, text

from app.browser import _skip_if_no_browser       # imported first: it pins Playwright's browser cache before HOME moves
from dockitchen import portable
from dockitchen.server import accounts, config, google
from dockitchen.server.models import Account, AuditRecord, WebSession

from .fake_google import CLIENT_ID, CLIENT_SECRET, TestKey

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

ISS = "https://accounts.google.com"
ISSUERS = google.GOOGLE.issuers
NONCE = "n-" + "x" * 30


# ---- unit: verify_id_token

@pytest.fixture(scope="module")
def key():
    return TestKey()


def claims(**over):
    now = int(time.time())
    out = {"iss": ISS, "aud": CLIENT_ID, "sub": "1234567890", "email": "ann@example.com", "email_verified": True,
           "name": "Ann Example", "hd": "example.com", "iat": now, "exp": now + 3600, "nonce": NONCE}
    for k, v in over.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = v
    return out


def verify(key, token, **kw):
    args = {"jwks": key.jwks(), "issuers": ISSUERS, "nonce": NONCE, **kw}
    return google.verify_id_token(token, CLIENT_ID, "example.com", **args)


def refused(key, token, **kw) -> str:
    with pytest.raises(google.GoogleRefused) as e:
        verify(key, token, **kw)
    return e.value.code


def test_valid_token_gives_identity(key):
    who = verify(key, key.sign(claims(hd="Example.COM")))
    assert who == google.GoogleIdentity(sub="1234567890", email="ann@example.com", name="Ann Example",
                                        hd="example.com")


def test_unverified_email_refused(key):
    assert refused(key, key.sign(claims(email_verified=False))) == "unverified"
    assert refused(key, key.sign(claims(email_verified="false"))) == "unverified"
    assert refused(key, key.sign(claims(email_verified=None))) == "unverified"
    assert verify(key, key.sign(claims(email_verified="true"))).email == "ann@example.com"


def test_email_domain_alone_not_trusted(key):
    assert refused(key, key.sign(claims(hd=None, email="eve@example.com"))) == "domain"


def test_wrong_audience_issuer_or_nonce_refused(key):
    assert refused(key, key.sign(claims(aud="someone-else"))) == "token"
    assert refused(key, key.sign(claims(aud=[CLIENT_ID, "someone-else"]))) == "token"
    assert refused(key, key.sign(claims(iss="https://evil.example"))) == "token"
    assert refused(key, key.sign(claims(nonce="another-nonce"))) == "token"
    assert refused(key, key.sign(claims(nonce=None))) == "token"


def test_expired_id_token_refused(key):
    now = int(time.time())
    assert refused(key, key.sign(claims(iat=now - 3700, exp=now - 61)), now=now) == "token"
    assert verify(key, key.sign(claims(iat=now - 3700, exp=now - 59)), now=now).sub == "1234567890"
    assert verify(key, key.sign(claims(iat=now + 59)), now=now).sub == "1234567890"     # iat backdated/skewed: 60 s
    assert refused(key, key.sign(claims(iat=now + 61)), now=now) == "token"


def test_other_key_or_alg_refused(key):
    other = TestKey()
    assert refused(key, other.sign(claims())) == "token"
    assert refused(key, key.sign(claims(), alg="HS256")) == "token"
    assert refused(key, "not.a.token") == "token"


def test_refusal_messages_carry_no_claim_value(key):
    for over in ({"hd": "other.example"}, {"email_verified": False}, {"aud": "zzz-aud"}):
        with pytest.raises(google.GoogleRefused) as e:
            verify(key, key.sign(claims(email="secret-person@example.com", **over)))
        msg = str(e.value)
        assert "secret-person" not in msg and "other.example" not in msg and "zzz-aud" not in msg


def test_google_config_validation(tmp_path, monkeypatch):
    assert config.SignIn().google_domain is None and config.SignIn().join is True
    monkeypatch.delenv("DOCKITCHEN_GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("DOCKITCHEN_GOOGLE_CLIENT_SECRET", raising=False)
    base = dict(state_dir=tmp_path / "s", workspace=tmp_path / "w")
    single = config.ServerConfig(**base, single_user=True, signin=config.SignIn(google_domain="example.com"))
    with pytest.raises(ValueError, match="single-user mode has no Google sign-in"):
        config.validate(single)
    team = config.ServerConfig(**base, public_url="https://dk.example.com",
                               signin=config.SignIn(google_domain="example.com"))
    with pytest.raises(ValueError) as e:
        config.validate(team)
    assert "DOCKITCHEN_GOOGLE_CLIENT_ID" in str(e.value) and "DOCKITCHEN_GOOGLE_CLIENT_SECRET" in str(e.value)
    monkeypatch.setenv("DOCKITCHEN_GOOGLE_CLIENT_ID", "id")
    with pytest.raises(ValueError):
        config.validate(team)
    monkeypatch.setenv("DOCKITCHEN_GOOGLE_CLIENT_SECRET", "secret")
    config.validate(team)
    assert config.google_client() == ("id", "secret")
    assert config.google_client({}) is None


def test_signin_loaded_from_config_file(tmp_path):
    import argparse
    p = tmp_path / "dk.yaml"
    p.write_text("instance: team\npublic_url: https://dk.example.com\nsignin:\n  google_domain: Example.com\n"
                 "  join: false\n")
    cfg = config.load(argparse.Namespace(config=str(p)), {})
    assert cfg.signin == config.SignIn(google_domain="example.com", join=False)
    assert cfg.google_state_cookie == "dk_team_gstate"
    p.write_text("signin:\n  google_client_secret: x\n")
    with pytest.raises(ValueError, match="signin"):
        config.load(argparse.Namespace(config=str(p)), {})


# ---- routes, through FakeGoogle

def start(c, srv, next_path="/"):
    """`GET /signin/google`, then the fake's authorize: (callback URL, the state cookie's value)."""
    r = c.get("/signin/google", params={"next": next_path})
    assert r.status_code == 303, r.text
    gstate = srv["cfg"].google_state_cookie
    assert gstate in c.cookies
    r2 = srv["google"].http.get(r.headers["location"])
    assert r2.status_code == 303, r2.text
    return r2.headers["location"], c.cookies[gstate]


def callback(c, url, **headers):
    parts = urlsplit(url)
    return c.get(parts.path + "?" + parts.query, headers=headers)


def sign_in_with_google(c, srv, next_path="/", **headers):
    url, _ = start(c, srv, next_path)
    return callback(c, url, **headers)


def error_of(r) -> str | None:
    assert r.status_code == 303, r.text
    loc = urlsplit(r.headers["location"])
    return parse_qs(loc.query).get("error", [None])[0] if loc.path == "/signin" else None


def session_set(r, srv) -> bool:
    return any(h.startswith(srv["cfg"].session_cookie + "=") and not h.startswith(srv["cfg"].session_cookie + "=;")
               for h in r.headers.get_list("set-cookie"))


def db(srv):
    return srv["app"].state.sessionmaker()


def audit_rows(srv, action):
    with db(srv) as d:
        return list(d.scalars(select(AuditRecord).where(AuditRecord.action == action).order_by(AuditRecord.id)))


def count(srv, model):
    with db(srv) as d:
        return d.scalar(select(func.count()).select_from(model))


def account(srv, email):
    with db(srv) as d:
        return d.scalar(select(Account).where(Account.email == email))


def signed_in(c) -> bool:
    return c.get("/api/workspace").status_code == 200


def test_authorize_redirect_and_state_cookie(served_team):
    srv = served_team()
    with srv["client"]() as c:
        r = c.get("/signin/google", params={"next": "/docs"})
    assert r.status_code == 303
    loc = urlsplit(r.headers["location"])
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == srv["google"].endpoints.authorize
    q = {k: v[0] for k, v in parse_qs(loc.query).items()}
    assert q["client_id"] == CLIENT_ID and q["response_type"] == "code"
    assert q["redirect_uri"] == srv["url"] + "/signin/google/callback"
    assert q["scope"] == "openid email profile" and q["hd"] == "example.com" and q["prompt"] == "select_account"
    assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) == 43
    assert q["state"] and q["nonce"] and q["state"] != q["nonce"]
    assert CLIENT_SECRET not in r.headers["location"]
    (cookie,) = [h for h in r.headers.get_list("set-cookie") if h.startswith(srv["cfg"].google_state_cookie + "=")]
    attrs = {a.strip().lower() for a in cookie.split(";")[1:]}
    assert {"httponly", "secure", "samesite=lax", "path=/signin/google", "max-age=600"} <= attrs
    from dockitchen.server import signin as signin_mod
    value = cookie.split(";")[0].split("=", 1)[1]
    fields = signin_mod._unpack_state(srv["app"].state.keys.session, value, time.time())
    assert fields is not None and fields["state"] == q["state"] and fields["nonce"] == q["nonce"]
    assert fields["next"] == "/docs" and 590 <= fields["exp"] - time.time() <= 600
    assert signin_mod._unpack_state(b"another key" * 3, value, time.time()) is None


def test_google_user_starts_user_role(served_team):
    srv = served_team()
    srv["google"].next_identity("ann@example.com", name="Ann Example")
    with srv["client"]() as c:
        r = sign_in_with_google(c, srv, next_path="/docs")
        assert r.status_code == 303 and r.headers["location"] == "/docs"
        assert session_set(r, srv)
        assert signed_in(c)
    acct = account(srv, "ann@example.com")
    assert (acct.method, acct.role, acct.state, acct.approved_by) == ("google", "user", "active", "google")
    assert acct.name == "Ann Example" and acct.last_sign_in is not None
    (row,) = audit_rows(srv, "signin")
    assert row.fields.get("method") == "google" and row.account_id == acct.id


def test_google_user_in_admins_list_gets_admin(served_team):
    srv = served_team(admins=("Lead@example.com",))
    srv["google"].next_identity("lead@example.com")
    with srv["client"]() as c:
        assert error_of(sign_in_with_google(c, srv)) is None
    assert account(srv, "lead@example.com").role == "admin"


def test_google_signin_reaches_existing_account_by_email(served_team):
    srv = served_team()
    with db(srv) as d:          # what `serve admin add boss@example.com --password-stdin` makes
        boss = accounts.create(d, "boss@example.com", "Boss", "password", "admin", password="a long boss passphrase",
                               approved_by="cli")
    before = count(srv, Account)
    srv["google"].next_identity("Boss@Example.com", name="Someone Else")
    with srv["client"]() as c:
        r = sign_in_with_google(c, srv)
        assert error_of(r) is None and session_set(r, srv)
        assert c.get("/api/workspace").status_code == 200
    assert count(srv, Account) == before
    again = account(srv, "boss@example.com")
    assert again.id == boss.id and again.method == "password" and again.role == "admin"
    assert again.name == "Boss"         # only a google account's name follows the token


def test_google_name_refreshed_on_sign_in(served_team):
    srv = served_team()
    srv["google"].next_identity("ann@example.com", name="Ann")
    with srv["client"]() as c:
        sign_in_with_google(c, srv)
    srv["google"].next_identity("ann@example.com", name="Ann Married")
    with srv["client"]() as c:
        assert error_of(sign_in_with_google(c, srv)) is None
    assert account(srv, "ann@example.com").name == "Ann Married"


def test_google_user_id_taken_gets_suggestion(served_team):
    srv = served_team()
    with db(srv) as d:
        accounts.create(d, "ann@other.example", "Other Ann", "password", "user", password="another long passphrase",
                        approved_by="owner")
    srv["google"].next_identity("ann@example.com")
    with srv["client"]() as c:
        assert error_of(sign_in_with_google(c, srv)) is None
    assert account(srv, "ann@example.com").user_id == "ann-2"


def test_google_signin_inactive_account_refused(served_team):
    srv = served_team()
    with db(srv) as d:
        acct = accounts.create(d, "gone@example.com", "Gone", "google", "user", approved_by="owner")
        acct.state = "disabled"
        d.commit()
    srv["google"].next_identity("gone@example.com")
    with srv["client"]() as c:
        r = sign_in_with_google(c, srv)
        assert error_of(r) == "inactive" and not session_set(r, srv)
        assert not signed_in(c)


def test_hd_mismatch_refused(served_team, key):
    with pytest.raises(google.GoogleRefused) as e:
        verify(key, key.sign(claims(hd="other.example")))
    assert e.value.code == "domain"
    srv = served_team()
    srv["google"].next_identity("eve@other.example", hd="other.example")
    with srv["client"]() as c:
        r = sign_in_with_google(c, srv)
        assert error_of(r) == "domain" and not session_set(r, srv)
        assert not signed_in(c)
    (row,) = audit_rows(srv, "signin_failed")
    assert row.fields.get("reason") == "domain" and row.fields.get("method") == "google"
    assert account(srv, "eve@other.example") is None


def test_unverified_email_refused_through_callback(served_team):
    srv = served_team()
    srv["google"].next_identity("ann@example.com", email_verified="false")
    with srv["client"]() as c:
        assert error_of(sign_in_with_google(c, srv)) == "unverified"
    assert account(srv, "ann@example.com") is None


def test_state_mismatch_refused(served_team):
    srv = served_team()
    srv["google"].next_identity("ann@example.com")
    with srv["client"]() as c:
        url, _ = start(c, srv)
        parts = urlsplit(url)
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        r = c.get(parts.path, params={"code": q["code"], "state": "attacker-" + q["state"][:10]})
        assert error_of(r) == "state" and not session_set(r, srv)
        assert not signed_in(c)
    assert count(srv, WebSession) == 0 and account(srv, "ann@example.com") is None
    assert srv["google"].exchanged == 0          # refused before the code was spent


def test_callback_without_state_cookie_refused(served_team):
    srv = served_team()
    srv["google"].next_identity("ann@example.com")
    with srv["client"]() as c:
        url, _ = start(c, srv)
    with srv["client"]() as other:      # another browser: the link, not the cookie
        r = callback(other, url)
        assert error_of(r) == "state" and not session_set(r, srv)
    assert count(srv, WebSession) == 0


def test_forged_state_cookie_refused(served_team):
    srv = served_team()
    srv["google"].next_identity("ann@example.com")
    gstate = srv["cfg"].google_state_cookie
    with srv["client"]() as c:
        url, value = start(c, srv)
    payload, sig = value.rsplit(".", 1)
    forged = payload + "." + ("A" if sig[0] != "A" else "B") + sig[1:]
    with srv["client"]() as c2:
        assert error_of(callback(c2, url, Cookie=f"{gstate}={forged}")) == "state"
    assert count(srv, WebSession) == 0


def test_callback_replayed_refused(served_team):
    srv = served_team()
    srv["google"].next_identity("ann@example.com")
    gstate = srv["cfg"].google_state_cookie
    with srv["client"]() as c:
        url, value = start(c, srv)
        r = callback(c, url)
        assert error_of(r) is None and session_set(r, srv)
        assert any(h.startswith(gstate + "=") and "max-age=0" in h.lower() for h in r.headers.get_list("set-cookie"))
        assert gstate not in c.cookies
    sessions_after = count(srv, WebSession)
    with srv["client"]() as c2:         # the same URL and the same cookie, sent again
        parts = urlsplit(url)
        r = c2.get(parts.path + "?" + parts.query, headers={"Cookie": f"{gstate}={value}"})
        assert error_of(r) == "state" and not session_set(r, srv)
    srv["app"].state.backoff.reset()    # the replay above counted against this address
    with srv["client"]() as c3:         # and without the cookie
        assert error_of(callback(c3, url)) == "state"
    assert count(srv, WebSession) == sessions_after


def test_callback_cross_site_navigation_allowed(served_team):
    srv = served_team()
    srv["google"].next_identity("ann@example.com")
    nav = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
    with srv["client"]() as c:
        r = sign_in_with_google(c, srv, **nav)
        assert r.status_code == 303 and error_of(r) is None and session_set(r, srv)
        # a cross-site fetch of the same URL is still the gate's 403
        url, _ = start(c, srv)
        assert callback(c, url, **{"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors",
                                   "Sec-Fetch-Dest": "empty"}).status_code == 403


def test_refusals_back_off_per_address(served_team, monkeypatch):
    srv = served_team()
    b = srv["app"].state.backoff
    now = b.clock()
    monkeypatch.setattr(b, "clock", lambda: now)        # a first failure waits 1 s: a slow runner could outlast it
    srv["google"].next_identity("eve@other.example", hd="other.example")
    with srv["client"]() as c:
        assert error_of(sign_in_with_google(c, srv)) == "domain"
    assert srv["app"].state.backoff.delay("ip:127.0.0.1") > 0
    srv["app"].state.backoff.reset()
    srv["google"].next_identity("ann@example.com")
    with srv["client"]() as c:
        assert error_of(sign_in_with_google(c, srv)) is None
    assert srv["app"].state.backoff.delay("ip:127.0.0.1") == 0


def test_rotates_existing_session(served_team):
    srv = served_team()
    srv["google"].next_identity("ann@example.com")
    with srv["client"]() as c:
        sign_in_with_google(c, srv)
        old = c.cookies[srv["cfg"].session_cookie]
        srv["google"].next_identity("ann@example.com")
        sign_in_with_google(c, srv)
        assert c.cookies[srv["cfg"].session_cookie] != old
    with db(srv) as d:
        assert d.scalar(select(func.count()).select_from(WebSession).where(WebSession.revoked.is_(None))) == 1


def test_signin_page_shows_google_button(served_team):
    srv = served_team()
    with srv["client"]() as c:
        page = c.get("/signin").text
    assert 'href="/signin/google"' in page and "Sign in with Google" in page


def test_signin_page_shows_the_tagline_under_the_name(served_team):
    srv = served_team()
    with srv["client"]() as c:
        page = c.get("/signin").text
    head, _, rest = page.partition("</h1>")
    assert "<h1>DocKitchen" in head
    assert rest.lstrip().startswith('<p class="dk-tagline">Repeatable content, made by your team with AI.</p>'), rest[:200]


def test_google_routes_404_when_not_configured(served):
    srv = served()
    import httpx
    with httpx.Client(base_url=srv["url"], follow_redirects=False, timeout=30) as c:
        assert c.get("/signin/google").status_code == 404
        assert c.get("/signin/google/callback", params={"code": "x", "state": "y"}).status_code == 404
        page = c.get("/signin").text
    assert "/signin/google" not in page and "Sign in with Google" not in page


def test_google_secrets_never_logged_or_stored(served_team, caplog):
    """The client secret, the code, the ID token and the PKCE verifier appear in no log record, no audit row, no
    account row and no response body."""
    caplog.set_level(logging.DEBUG)
    srv = served_team()
    fake = srv["google"]
    fake.next_identity("ann@example.com")
    with srv["client"]() as c:
        r = sign_in_with_google(c, srv)
        assert error_of(r) is None
        fake.next_identity("eve@other.example", hd="other.example")
        r2 = sign_in_with_google(c, srv)
        assert error_of(r2) == "domain"
    secrets = [CLIENT_SECRET, *fake.codes, *fake.id_tokens, *fake.verifiers]
    assert len(fake.codes) == 2 and len(fake.id_tokens) == 2 and len(fake.verifiers) == 2
    logged = "\n".join(f"{rec.getMessage()} {rec.args!r} {rec.exc_text or ''}" for rec in caplog.records)
    with db(srv) as d:
        stored = "\n".join(str(row) for row in d.execute(text(
            "SELECT action, user_id, fields::text FROM audit_log UNION ALL "
            "SELECT email, name, coalesce(password_hash, '') FROM account")))
    for s in secrets:
        assert s and s not in logged and s not in stored and s not in r.text and s not in r2.text


def test_google_signin_end_to_end_browser(served_team):
    pw_mod = pytest.importorskip("playwright.sync_api")
    srv = served_team()
    srv["google"].next_identity("ann@example.com", name="Ann Example")
    pw = pw_mod.sync_playwright().start()
    try:
        try:
            browser = pw.chromium.launch()
        except Exception as e:      # noqa: BLE001 - skip only when the binary is missing (B7)
            _skip_if_no_browser(e)
            raise
        context = browser.new_context(ignore_https_errors=True)
        page = context.new_page()
        page.goto(srv["url"] + "/signin")
        page.click("text=Sign in with Google")
        page.wait_for_url(lambda u: urlsplit(u).path == "/" and u.startswith(srv["url"]))
        cookies = {c["name"]: c for c in context.cookies()}
        assert cookies[srv["cfg"].session_cookie]["httpOnly"]
        assert srv["cfg"].google_state_cookie not in cookies
        assert page.request.get(srv["url"] + "/api/workspace").status == 200
        browser.close()
    finally:
        pw.stop()
    assert account(srv, "ann@example.com").method == "google"


# ---- fix round 1

def test_email_domain_must_match_configured_domain(served_team):
    """`hd` says the Workspace manages the account, but a Workspace may hold users on other domains: an email outside
    `google_domain` reaches no account and makes none."""
    srv = served_team()
    with db(srv) as d:
        owner = accounts.create(d, "owner@other.example", "Owner", "password", "admin",
                                password="a long owner passphrase", approved_by="cli",
                                user_id="other-owner")
    before = count(srv, Account)
    srv["google"].next_identity("owner@other.example", hd="example.com")
    with srv["client"]() as c:
        r = sign_in_with_google(c, srv)
        assert error_of(r) == "domain" and not session_set(r, srv)
        assert not signed_in(c)
    srv["app"].state.backoff.reset()
    srv["google"].next_identity("new@alias.example", hd="example.com")
    with srv["client"]() as c:
        assert error_of(sign_in_with_google(c, srv)) == "domain"
    assert count(srv, Account) == before and account(srv, "new@alias.example") is None
    assert account(srv, "owner@other.example").last_sign_in == owner.last_sign_in
    assert count(srv, WebSession) == 0


def test_backoff_refusal_audited(served_team):
    srv = served_team()
    srv["app"].state.backoff.fail("ip:127.0.0.1")
    with srv["client"]() as c:
        url, _ = start(c, srv)
        assert error_of(callback(c, url)) == "wait"
    (row,) = audit_rows(srv, "signin_failed")
    assert row.fields.get("reason") == "wait" and row.fields.get("method") == "google"


def test_state_cookie_secure_only_on_https(tmp_path):
    from dockitchen.server import signin as signin_mod
    https = config.ServerConfig(state_dir=tmp_path, workspace=tmp_path / "w", public_url="https://dk.example.com")
    http = config.ServerConfig(state_dir=tmp_path, workspace=tmp_path / "w", public_url="http://127.0.0.1:8770")
    assert "; Secure" in signin_mod._gstate_cookie(https, "v", 600)
    assert "Secure" not in signin_mod._gstate_cookie(http, "v", 600)


def test_access_log_never_carries_query(served_team):
    """uvicorn's access log at info, as production runs it: the path is logged, a query string (a code, a state) on
    any path never is."""
    import io
    srv = served_team(log_level="info")
    access = logging.getLogger("uvicorn.access")
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(logging.Formatter("%(message)s"))
    access.addHandler(handler)
    try:
        with srv["client"]() as c:
            c.get("/signin/google/callback", params={"code": "SECRETCODE123", "state": "SECRETSTATE"})
            c.get("/oauth/authorize", params={"client_id": "x", "code_challenge": "SECRETCHALLENGE"})
            c.get("/signin", params={"next": "/SECRETNEXT"})
        for _ in range(50):
            if buf.getvalue().count("\n") >= 3:
                break
            time.sleep(0.05)
    finally:
        access.removeHandler(handler)
    out = buf.getvalue()
    assert "/signin/google/callback" in out and "/oauth/authorize" in out and "GET /signin " in out, out
    for secret in ("SECRETCODE123", "SECRETSTATE", "SECRETCHALLENGE", "SECRETNEXT", "?"):
        assert secret not in out, out
