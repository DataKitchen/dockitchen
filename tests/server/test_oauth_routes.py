# Ported from dataops-testgen tests/unit/api/oauth/test_routes.py (Apache-2.0, DataKitchen, Inc.)
"""Step 2.6 M1, Task 18: the OAuth endpoints over HTTP: the metadata documents, loopback-only dynamic registration
(rate-limited and bounded), authorize with a consent page (session, CSRF, no framing), token and revoke.

The original tests drove the routes through mocks; here every request goes through the instance's real app (all its
middleware) into the embedded Postgres, and one test signs in with Chromium end to end."""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import json
import re
import threading
from unittest.mock import MagicMock
from urllib.parse import parse_qs, quote, urlencode, urlparse

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dockitchen import portable
from dockitchen import server as server_mod
from dockitchen.server import accounts, db, dbupgrade, sessions
from dockitchen.server.config import ServerConfig
from dockitchen.server.models import Account
from dockitchen.server.oauth import redirects, routes, tokens
from dockitchen.server.oauth.models import OAuth2AuthorizationCode, OAuth2Client, OAuth2Token
from dockitchen.server.statedir import Keys

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

PORT = 8765
PUBLIC = f"http://127.0.0.1:{PORT}"
MCP = PUBLIC + "/mcp"
KEYS = Keys(token=b"t" * 32, session=b"s" * 32)
GOOD = "correct horse battery"
CSRF = "X-DocKitchen-CSRF"
REDIRECT = "http://localhost:53682/callback"
VERIFIER = "v" * 64


def s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


# ---- an instance's app in this process, on the embedded Postgres

@pytest.fixture
def eng(pg):
    engine = db.init_engine(pg)
    dbupgrade.upgrade(engine)
    yield engine
    engine.dispose()


def make_app(eng, tmp_path, **over):
    base = dict(state_dir=tmp_path / "state", workspace=tmp_path, port=PORT, single_user=True, public_url=PUBLIC)
    cfg = ServerConfig(**{**base, **over})
    return server_mod.create_app(cfg, executor=MagicMock(engine=eng), keys=KEYS)


@pytest.fixture
def app(eng, tmp_path):
    return make_app(eng, tmp_path)


@pytest.fixture
def owner(eng) -> Account:
    with Session(eng, expire_on_commit=False) as s:
        return accounts.create(s, "owner@example.com", "Owner", "local", "admin", password=GOOD, approved_by="owner")


def call(app, method: str, path: str, *, client: str = "127.0.0.1", base: str = PUBLIC, headers: dict | None = None,
         **kw) -> httpx.Response:
    """One request into `app` from `client`, through every middleware."""
    async def go():
        transport = httpx.ASGITransport(app=app, client=(client, 40123))
        async with httpx.AsyncClient(transport=transport, base_url=base) as c:
            return await c.request(method, path, headers=headers, **kw)
    return asyncio.run(go())


def signed_in(app, eng, account) -> dict[str, str]:
    """Headers for a browser holding a live session of `account`: the cookie, and what its fetch sends on a change."""
    cfg = app.state.cfg
    with Session(eng) as s:
        cookie, csrf = sessions.issue(s, s.get(Account, account.id), KEYS.session)
    return {"Cookie": f"{cfg.session_cookie}={cookie}", "Origin": PUBLIC, CSRF: csrf}


def register(app, client: str = "127.0.0.1", headers: dict | None = None, **body) -> httpx.Response:
    data = {"client_name": "Claude Code (dockitchen)", "redirect_uris": [REDIRECT], "grant_types":
            ["authorization_code", "refresh_token"], "response_types": ["code"], "token_endpoint_auth_method": "none",
            **body}
    return call(app, "POST", "/oauth/register", client=client, json=data, headers=headers)


def new_client(app, **body) -> str:
    r = register(app, **body)
    assert r.status_code == 201, r.text
    return r.json()["client_id"]


def authorize_params(client_id: str, **over) -> dict:
    return {"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT, "state": "st",
            "code_challenge": s256(VERIFIER), "code_challenge_method": "S256", "resource": MCP, **over}


def consent(app, headers: dict, params: dict, decision: str = "allow") -> httpx.Response:
    return call(app, "POST", "/oauth/authorize", json={**params, "decision": decision}, headers=headers)


def code_from(r: httpx.Response) -> str:
    assert r.status_code == 200, r.text
    q = parse_qs(urlparse(r.json()["redirect"]).query)
    assert q["state"] == ["st"]
    return q["code"][0]


def token_form(code: str, client_id: str, **extra) -> dict:
    return {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "code_verifier": VERIFIER,
            "client_id": client_id, "resource": MCP, **extra}


def rows(eng, model) -> list:
    with Session(eng) as s:
        return list(s.scalars(select(model)))


# ---- metadata (ported from the metadata route's checks)

def test_authorization_server_metadata(app):
    r = call(app, "GET", "/.well-known/oauth-authorization-server")
    assert r.status_code == 200
    doc = r.json()
    assert doc["issuer"] == PUBLIC
    assert doc["authorization_endpoint"] == f"{PUBLIC}/oauth/authorize"
    assert doc["token_endpoint"] == f"{PUBLIC}/oauth/token"
    assert doc["revocation_endpoint"] == f"{PUBLIC}/oauth/revoke"
    assert doc["registration_endpoint"] == f"{PUBLIC}/oauth/register"
    assert doc["response_types_supported"] == ["code"]
    assert doc["grant_types_supported"] == ["authorization_code", "refresh_token"]
    assert doc["token_endpoint_auth_methods_supported"] == ["none"]
    assert doc["revocation_endpoint_auth_methods_supported"] == ["none"]
    assert doc["code_challenge_methods_supported"] == ["S256"]
    assert "end_session_endpoint" not in doc


def test_protected_resource_metadata(app):
    r = call(app, "GET", "/.well-known/oauth-protected-resource/mcp")
    assert r.status_code == 200
    doc = r.json()
    assert doc["resource"] == MCP
    assert doc["authorization_servers"] == [PUBLIC]
    assert doc["bearer_methods_supported"] == ["header"]


# ---- the loopback rule

@pytest.mark.parametrize("uri", ["http://127.0.0.1:53682/callback", "http://localhost:1/", "http://[::1]:65535/cb",
                                 "http://localhost:8080/callback?x=1"])
def test_loopback_redirects_accepted(uri):
    assert redirects.is_loopback_redirect(uri)


@pytest.mark.parametrize("uri", [
    "https://127.0.0.1:53682/callback",             # not http
    "http://127.0.0.1/callback",                    # no port
    "http://127.0.0.1:0/callback",
    "http://127.0.0.1:65536/callback",
    "http://127.0.0.1:053682/callback",
    "http://127.0.0.2:53682/callback",              # loopback, but not one of the three forms
    "http://LOCALHOST:53682/callback",
    "http://localhost.:53682/callback",
    "http://[::ffff:127.0.0.1]:53682/callback",
    "http://[0:0:0:0:0:0:0:1]:53682/callback",
    "http://2130706433:53682/callback",
    "http://localhost:53682",                       # no path
    "http://localhost:53682/cb#frag",
    "http://user@localhost:53682/cb",
    "http://localhost:53682@evil.example/cb",
    "http://evil.example:53682/cb",
    "http://localhost:53682\\@evil.example/",
    "http://localhost:53682/c b",
    "http://localhost:53682/cb\n",
    "javascript:alert(1)",
    "//localhost:53682/cb",
    "",
    "http://localhost:53682/" + "a" * 600,
])
def test_non_loopback_redirects_refused(uri):
    assert not redirects.is_loopback_redirect(uri)


def test_is_loopback_redirect_refuses_non_strings():
    assert not redirects.is_loopback_redirect(None)
    assert not redirects.is_loopback_redirect(["http://localhost:1/"])


# ---- POST /oauth/register

def test_register_client_returns_201_with_credentials(app, eng):
    r = register(app, client_name="My Tool")
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["client_name"] == "My Tool"
    assert data["redirect_uris"] == [REDIRECT]
    assert data["token_endpoint_auth_method"] == "none"
    assert data["grant_types"] == ["authorization_code", "refresh_token"]
    assert "client_secret" not in data and "client_secret_expires_at" not in data
    assert abs(data["client_id_issued_at"] - tokens.now()) < 60
    (saved,) = rows(eng, OAuth2Client)
    assert saved.client_id == data["client_id"] and saved.client_secret is None
    assert saved.token_endpoint_auth_method == "none"


def test_register_uses_defaults_for_missing_fields(app):
    r = call(app, "POST", "/oauth/register", json={"redirect_uris": [REDIRECT], "token_endpoint_auth_method": "none"})
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["client_name"] == ""
    assert data["grant_types"] == ["authorization_code", "refresh_token"]
    assert data["response_types"] == ["code"]


def test_register_accepts_a_form_post_without_origin(app):
    """A machine path (C4): form-encoded, no Origin, no CSRF."""
    r = call(app, "POST", "/oauth/register", data={"redirect_uris": REDIRECT, "token_endpoint_auth_method": "none"})
    assert r.status_code == 201, r.text
    assert r.json()["redirect_uris"] == [REDIRECT]


@pytest.mark.parametrize("auth_method", ["client_secret_basic", "client_secret_post", "private_key_jwt",
                                         "client_secret_jwt", "", None, ["none"], "MISSING"])
def test_register_refuses_confidential_client(app, eng, auth_method):
    body = {"redirect_uris": [REDIRECT]}
    if auth_method != "MISSING":            # RFC 7591: a missing method means client_secret_basic
        body["token_endpoint_auth_method"] = auth_method
    r = call(app, "POST", "/oauth/register", json=body)
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "invalid_client_metadata"
    assert "token_endpoint_auth_method" in r.json()["error_description"]
    assert rows(eng, OAuth2Client) == []


@pytest.mark.parametrize("uris", [["https://evil.example/cb"], ["http://evil.example:80/cb"], [],
                                  [REDIRECT, "http://evil.example:8080/cb"], "http://localhost:1/", [1], None,
                                  ["http://localhost:1/"] * 6])
def test_register_refuses_non_loopback_redirect(app, eng, uris):
    r = register(app, redirect_uris=uris)
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "invalid_redirect_uri"
    assert rows(eng, OAuth2Client) == []


@pytest.mark.parametrize("over", [{"grant_types": ["client_credentials"]}, {"response_types": ["token"]},
                                  {"client_name": "x" * 201}, {"client_name": ["a"]}, {"scope": 5}])
def test_register_refuses_other_metadata(app, eng, over):
    r = register(app, **over)
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "invalid_client_metadata"
    assert rows(eng, OAuth2Client) == []


def test_register_refuses_a_body_that_is_not_an_object(app):
    assert call(app, "POST", "/oauth/register", content=b"[1]",
                headers={"Content-Type": "application/json"}).status_code == 400
    assert call(app, "POST", "/oauth/register", content=b"{nope",
                headers={"Content-Type": "application/json"}).status_code == 400


def test_register_strips_control_characters_from_the_name(app):
    r = register(app, client_name="Claude\x1b[31m Code\u202e")
    assert r.status_code == 201, r.text
    assert r.json()["client_name"] == "Claude[31m Code"


def test_register_rate_limited(app, eng):
    """Review Focus 2: `registration_per_hour` (10) per address, then 429 with Retry-After."""
    for _ in range(10):
        assert register(app).status_code == 201
    r = register(app)
    assert r.status_code == 429
    assert int(r.headers["retry-after"]) > 0
    assert len(rows(eng, OAuth2Client)) == 10
    assert register(app, client="127.0.0.2").status_code == 201        # another address has its own 10


def test_register_limit_follows_config(eng, tmp_path):
    app = make_app(eng, tmp_path, registration_per_hour=2)
    assert [register(app).status_code for _ in range(3)] == [201, 201, 429]


def test_register_limit_keyed_by_client_ip_behind_proxy(eng, tmp_path):
    """C29: behind the trusted proxy each forwarded client address has its own 10; the proxy's own address is never
    the key, and requests whose client is unknown share one bucket."""
    host = "dk.example.com"
    app = make_app(eng, tmp_path, single_user=False, public_url=f"https://{host}", trusted_proxies=("127.0.0.1",))

    def reg(xff: str | None):
        headers = {"X-Forwarded-Proto": "https", "Host": host}
        if xff is not None:
            headers["X-Forwarded-For"] = xff
        return register(app, headers=headers, client="127.0.0.1")

    for _ in range(10):
        assert reg("203.0.113.1").status_code == 201
        assert reg("203.0.113.2").status_code == 201
    assert reg("203.0.113.1").status_code == 429
    assert reg("203.0.113.2").status_code == 429
    assert reg("203.0.113.3").status_code == 201
    # no usable client address: one shared, strict bucket
    unknown = [reg(f"garbage-{i}").status_code for i in range(11)]
    assert unknown == [201] * 10 + [429]


def test_register_refused_when_too_many_unused_clients(app, eng, monkeypatch):
    """Review Focus 2: unused clients are bounded. At the cap, unused clients over an hour old go first; if the cap is
    still reached, registration is refused (503) rather than evicting a client someone is signing in with."""
    monkeypatch.setattr(routes, "MAX_UNUSED_CLIENTS", 3)
    for i in range(3):
        assert register(app, client=f"127.0.1.{i}").status_code == 201
    r = register(app, client="127.0.1.9")
    assert r.status_code == 503, r.text
    assert int(r.headers["retry-after"]) > 0
    with Session(eng) as s:
        first = s.scalars(select(OAuth2Client).order_by(OAuth2Client.client_id_issued_at)).first()
        first.client_id_issued_at = tokens.now() - 3601
        s.commit()
    assert register(app, client="127.0.1.9").status_code == 201
    assert len(rows(eng, OAuth2Client)) == 3


def test_register_cap_counts_only_never_used_clients(app, eng, owner, monkeypatch):
    """A client that once got a token does not count against the unused cap, even with its tokens pruned."""
    monkeypatch.setattr(routes, "MAX_UNUSED_CLIENTS", 2)
    used = new_client(app)
    code = code_from(consent(app, signed_in(app, eng, owner), authorize_params(used)))
    assert call(app, "POST", "/oauth/token", data=token_form(code, used)).status_code == 200
    with Session(eng) as s:
        s.execute(OAuth2Token.__table__.delete())
        s.commit()
    assert register(app, client="127.0.1.1").status_code == 201
    assert register(app, client="127.0.1.2").status_code == 201
    assert register(app, client="127.0.1.3").status_code == 503


def test_register_total_clients_bounded(app, eng, monkeypatch):
    monkeypatch.setattr(routes, "MAX_CLIENTS", 2)
    assert register(app, client="127.0.2.1").status_code == 201
    assert register(app, client="127.0.2.2").status_code == 201
    assert register(app, client="127.0.2.3").status_code == 503


# ---- GET /oauth/authorize

def test_authorize_get_without_session_redirects_to_signin(app, eng, owner):
    cid = new_client(app)
    query = urlencode(authorize_params(cid))
    r = call(app, "GET", f"/oauth/authorize?{query}")
    assert r.status_code == 303
    assert r.headers["location"] == "/signin?next=" + quote(f"/oauth/authorize?{query}", safe="")
    assert rows(eng, OAuth2AuthorizationCode) == []


def test_authorize_with_session_shows_consent_not_code(app, eng, owner):
    cid = new_client(app, client_name="Claude Code (dockitchen)")
    r = call(app, "GET", "/oauth/authorize", params=authorize_params(cid), headers=signed_in(app, eng, owner))
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/html")
    assert "location" not in r.headers
    text = r.text
    today = dt.datetime.now(dt.UTC).strftime("%Y-%m-%d")
    assert "Claude Code (dockitchen)" in text
    assert f"registered {today}" in text
    assert "wants to use DocKitchen" in text
    assert "Owner" in text and "owner@example.com" in text
    assert "localhost:53682" in text
    assert 'id="dk-allow"' in text and 'id="dk-deny"' in text
    assert rows(eng, OAuth2AuthorizationCode) == []          # nothing issued until Allow


def test_consent_page_names_the_instance(eng, tmp_path, owner):
    app = make_app(eng, tmp_path, instance="team")
    cid = new_client(app)
    r = call(app, "GET", "/oauth/authorize", params=authorize_params(cid), headers=signed_in(app, eng, owner))
    assert r.status_code == 200
    assert "DocKitchen (team)" in r.text


def test_authorize_page_has_security_headers(app, eng, owner):
    """The consent page cannot be framed (frame-ancestors 'none', X-Frame-Options DENY) or cached."""
    cid = new_client(app)
    r = call(app, "GET", "/oauth/authorize", params=authorize_params(cid), headers=signed_in(app, eng, owner))
    assert r.status_code == 200
    csp = r.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in csp and "frame-ancestors 'self'" not in csp
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"
    nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
    assert f'<script nonce="{nonce}">' in r.text


def test_consent_page_escapes_the_client_name(app, eng, owner):
    cid = new_client(app, client_name='<img src=x onerror="alert(1)">')
    r = call(app, "GET", "/oauth/authorize", params=authorize_params(cid), headers=signed_in(app, eng, owner))
    assert r.status_code == 200
    assert "<img src=x" not in r.text
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in r.text


def test_consent_page_never_fills_a_placeholder_inside_the_client_name(app, eng, owner):
    """0.7.3: the page is filled in one pass, so a client named `{{account}}` shows that text, not the account."""
    cid = new_client(app, client_name="{{account}} {{instance_heading}} {{params}}")
    r = call(app, "GET", "/oauth/authorize", params=authorize_params(cid), headers=signed_in(app, eng, owner))
    assert r.status_code == 200
    assert "{{account}} {{instance_heading}} {{params}}" in r.text
    assert r.text.count(owner.email) == 1


@pytest.mark.parametrize("over", [{"client_id": "nobody"}, {"redirect_uri": "http://localhost:9/other"},
                                  {"redirect_uri": None}, {"code_challenge": None},
                                  {"code_challenge_method": "plain"}, {"response_type": "token"}])
def test_authorize_error_never_redirects(app, eng, owner, over):
    cid = new_client(app)
    params = {k: v for k, v in {**authorize_params(cid), **over}.items() if v is not None}
    r = call(app, "GET", "/oauth/authorize", params=params, headers=signed_in(app, eng, owner))
    assert r.status_code == 400, r.text
    assert "location" not in r.headers
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["x-frame-options"] == "DENY"


def test_a_state_longer_than_the_limit_is_refused(app, eng, owner):
    """`state` is at most MAX_STATE bytes, so the answer's redirect stays within what consent.html follows."""
    cid = new_client(app)
    headers = signed_in(app, eng, owner)
    longest = "\u20ac" * (redirects.MAX_STATE // 3)        # 3 bytes each in UTF-8
    r = call(app, "GET", "/oauth/authorize", params=authorize_params(cid, state=longest), headers=headers)
    assert r.status_code == 200, r.text
    r = consent(app, headers, authorize_params(cid, state=longest))
    assert r.status_code == 200 and redirects.is_loopback_answer(r.json()["redirect"]), r.text
    too_long = longest + "x" * (redirects.MAX_STATE - len(longest.encode()) + 1)
    r = call(app, "GET", "/oauth/authorize", params=authorize_params(cid, state=too_long), headers=headers)
    assert r.status_code == 400 and "state is longer than 1024 bytes" in r.text and "location" not in r.headers
    r = consent(app, headers, authorize_params(cid, state=too_long))
    assert r.status_code == 400 and r.json()["error_description"] == "state is longer than 1024 bytes", r.text


# ---- POST /oauth/authorize (the consent decision)

def test_consent_allow_issues_code(app, eng, owner):
    cid = new_client(app)
    r = consent(app, signed_in(app, eng, owner), authorize_params(cid))
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    assert r.json()["redirect"].startswith(REDIRECT + "?")
    code_from(r)
    (saved,) = rows(eng, OAuth2AuthorizationCode)
    assert saved.account_id == owner.id and saved.client_id == cid


def test_consent_post_without_session_401(app, eng, owner):
    cid = new_client(app)
    headers = signed_in(app, eng, owner)
    del headers["Cookie"]
    r = consent(app, headers, authorize_params(cid))
    assert r.status_code in (401, 403)
    assert rows(eng, OAuth2AuthorizationCode) == []


def test_consent_allow_without_csrf_403(app, eng, owner):
    cid = new_client(app)
    headers = signed_in(app, eng, owner)
    no_csrf = {k: v for k, v in headers.items() if k != CSRF}
    assert consent(app, no_csrf, authorize_params(cid)).status_code == 403
    assert consent(app, {**headers, CSRF: "forged"}, authorize_params(cid)).status_code == 403
    assert consent(app, {**headers, "Origin": "https://evil.example"}, authorize_params(cid)).status_code == 403
    assert rows(eng, OAuth2AuthorizationCode) == []


def test_consent_form_post_403(app, eng, owner):
    """C4: the consent decision is a fetch JSON post; a form post (which any site could make) is refused."""
    cid = new_client(app)
    headers = signed_in(app, eng, owner)
    r = call(app, "POST", "/oauth/authorize", data={**authorize_params(cid), "decision": "allow"}, headers=headers)
    assert r.status_code == 403
    assert rows(eng, OAuth2AuthorizationCode) == []


def test_deny_redirects_with_access_denied(app, eng, owner):
    cid = new_client(app)
    r = consent(app, signed_in(app, eng, owner), authorize_params(cid), decision="deny")
    assert r.status_code == 200, r.text
    url = urlparse(r.json()["redirect"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == REDIRECT
    q = parse_qs(url.query)
    assert q["error"] == ["access_denied"] and q["state"] == ["st"] and "code" not in q
    assert rows(eng, OAuth2AuthorizationCode) == []


@pytest.mark.parametrize("decision", ["", "yes", None])
def test_consent_needs_an_explicit_decision(app, eng, owner, decision):
    cid = new_client(app)
    body = {**authorize_params(cid)}
    if decision is not None:
        body["decision"] = decision
    r = call(app, "POST", "/oauth/authorize", json=body, headers=signed_in(app, eng, owner))
    assert r.status_code == 400
    assert rows(eng, OAuth2AuthorizationCode) == []


def test_consent_post_to_an_unregistered_redirect_never_redirects(app, eng, owner):
    cid = new_client(app)
    r = consent(app, signed_in(app, eng, owner), authorize_params(cid, redirect_uri="http://localhost:9/x"))
    assert r.status_code == 400
    assert "redirect" not in r.json()


def test_wrong_resource_refused_at_authorize_and_token(app, eng, owner):
    cid = new_client(app)
    headers = signed_in(app, eng, owner)
    other = "http://127.0.0.1:8766/mcp"
    r = call(app, "GET", "/oauth/authorize", params=authorize_params(cid, resource=other), headers=headers)
    assert r.status_code == 400 and "location" not in r.headers
    assert "invalid_target" in r.text
    r = consent(app, headers, authorize_params(cid, resource=other))
    assert r.status_code == 400 and r.json()["error"] == "invalid_target"
    code = code_from(consent(app, headers, authorize_params(cid)))
    r = call(app, "POST", "/oauth/token", data=token_form(code, cid, resource=other))
    assert r.status_code == 400 and r.json()["error"] == "invalid_target"


# ---- POST /oauth/token and /oauth/revoke

def test_token_endpoint_accepts_form_without_origin(app, eng, owner):
    """C4: Claude Code posts the code exchange form-encoded with no Origin and no CSRF header."""
    cid = new_client(app)
    code = code_from(consent(app, signed_in(app, eng, owner), authorize_params(cid)))
    r = call(app, "POST", "/oauth/token", data=token_form(code, cid))
    assert r.status_code == 200, r.text
    pair = r.json()
    assert pair["token_type"] == "Bearer" and pair["refresh_token"]
    assert r.headers["cache-control"] == "no-store"
    with Session(eng) as s:
        assert app.state.oauth.verify_access(s, pair["access_token"]).id == owner.id
    # the code is good once
    assert call(app, "POST", "/oauth/token", data=token_form(code, cid)).status_code == 400


def test_first_code_exchange_marks_the_client_used(app, eng, owner):
    cid = new_client(app)
    (client,) = rows(eng, OAuth2Client)
    assert client.first_token_at is None
    code = code_from(consent(app, signed_in(app, eng, owner), authorize_params(cid)))
    before = tokens.now()
    assert call(app, "POST", "/oauth/token", data=token_form(code, cid)).status_code == 200
    (client,) = rows(eng, OAuth2Client)
    assert before - 5 <= client.first_token_at <= tokens.now()
    first = client.first_token_at
    code = code_from(consent(app, signed_in(app, eng, owner), authorize_params(cid)))
    assert call(app, "POST", "/oauth/token", data=token_form(code, cid)).status_code == 200
    assert rows(eng, OAuth2Client)[0].first_token_at == first          # the first one, kept


def test_used_client_can_authorize_after_a_month_away(app, eng, owner):
    """Its token family expired and was pruned, housekeeping ran for days: Claude Code's cached client_id still
    gets the consent page."""
    from dockitchen.server import housekeeping
    cid = new_client(app)
    code = code_from(consent(app, signed_in(app, eng, owner), authorize_params(cid)))
    assert call(app, "POST", "/oauth/token", data=token_form(code, cid)).status_code == 200
    month = 31 * 86400
    with Session(eng) as s:
        s.execute(OAuth2Client.__table__.update().values(client_id_issued_at=OAuth2Client.client_id_issued_at - month))
        s.execute(OAuth2Token.__table__.update().values(
            family_issued_at=OAuth2Token.family_issued_at - month - 86400 * 2,
            issued_at=OAuth2Token.issued_at - month - 86400 * 2))
        s.commit()
    now = dt.datetime.now(dt.UTC)
    for d in range(3):
        assert housekeeping.run_due(eng, app.state.cfg, now + dt.timedelta(days=d), {})
    assert rows(eng, OAuth2Token) == []
    r = call(app, "GET", "/oauth/authorize", params=authorize_params(cid), headers=signed_in(app, eng, owner))
    assert r.status_code == 200 and 'id="dk-allow"' in r.text


def test_unknown_client_page_says_what_to_do(app, eng, owner):
    r = call(app, "GET", "/oauth/authorize", params=authorize_params("gone-client"),
             headers=signed_in(app, eng, owner))
    assert r.status_code == 400 and "location" not in r.headers
    assert "registration is gone" in r.text
    assert "/mcp" in r.text and "sign in" in r.text


def test_consent_audit_records_the_outcome(app, eng, owner, monkeypatch):
    from dockitchen.server import audit
    seen = []
    monkeypatch.setattr(audit, "record", lambda s, action, acct, **f: seen.append((action, f)))
    cid = new_client(app)
    headers = signed_in(app, eng, owner)
    consent(app, headers, authorize_params(cid))
    consent(app, headers, authorize_params(cid), decision="deny")
    outcomes = [(f["decision"], f["outcome"]) for a, f in seen if a == "oauth_consent"]
    assert outcomes == [("allow", "code"), ("deny", "access_denied")]


def test_token_refresh_rotates(app, eng, owner):
    cid = new_client(app)
    code = code_from(consent(app, signed_in(app, eng, owner), authorize_params(cid)))
    pair = call(app, "POST", "/oauth/token", data=token_form(code, cid)).json()
    r = call(app, "POST", "/oauth/token", data={"grant_type": "refresh_token", "refresh_token": pair["refresh_token"],
                                                 "client_id": cid, "resource": MCP})
    assert r.status_code == 200, r.text
    assert r.json()["refresh_token"] != pair["refresh_token"]


def test_token_endpoint_refuses_bad_requests(app):
    assert call(app, "POST", "/oauth/token", data={"grant_type": "password"}).status_code in (400, 401)
    r = call(app, "POST", "/oauth/token", content=b"\xff\xfe", headers={"Content-Type": "application/json"})
    assert r.status_code == 400


def test_token_endpoint_rate_limited(eng, tmp_path, monkeypatch):
    """Token and revoke share a per-address limit (an honest client never comes near it)."""
    monkeypatch.setattr(routes, "TOKEN_PER_MINUTE", 3)
    app3 = make_app(eng, tmp_path)          # the limiter is built when the routes mount
    codes = [call(app3, "POST", "/oauth/token", data={"grant_type": "refresh_token", "refresh_token": "x",
                                                      "client_id": "nobody"}).status_code for _ in range(4)]
    assert codes[:3] != [429] * 3 and codes[3] == 429
    assert call(app3, "POST", "/oauth/revoke", data={"token": "x", "client_id": "nobody"}).status_code == 429
    assert call(app3, "POST", "/oauth/token", data={"grant_type": "refresh_token"},
                client="127.0.0.9").status_code != 429


def test_revoke_endpoint(app, eng, owner):
    cid = new_client(app)
    code = code_from(consent(app, signed_in(app, eng, owner), authorize_params(cid)))
    pair = call(app, "POST", "/oauth/token", data=token_form(code, cid)).json()
    r = call(app, "POST", "/oauth/revoke", data={"token": pair["refresh_token"], "client_id": cid})
    assert r.status_code == 200, r.text
    with Session(eng) as s:
        assert all(row.refresh_revoked_at for row in s.scalars(select(OAuth2Token)))
    r = call(app, "POST", "/oauth/token", data={"grant_type": "refresh_token", "refresh_token": pair["refresh_token"],
                                                 "client_id": cid})
    assert r.status_code == 400
    # an unknown token is not an error (RFC 7009)
    assert call(app, "POST", "/oauth/revoke", data={"token": "nothing", "client_id": cid}).status_code == 200


def test_oauth_paths_are_exactly_the_machine_paths(app):
    """Only the three machine paths take a form without Origin; the consent decision is not one of them."""
    r = call(app, "POST", "/oauth/authorize", data={"decision": "allow"})
    assert r.status_code == 403
    r = call(app, "POST", "/oauth/register/", data={"redirect_uris": REDIRECT})
    assert r.status_code == 403


# ---- end to end in Chromium, on a real served instance

def _browser(monkeypatch):
    import os
    import pwd
    from pathlib import Path
    pw_mod = pytest.importorskip("playwright.sync_api")
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    for cache in (real_home / "Library" / "Caches" / "ms-playwright", real_home / ".cache" / "ms-playwright"):
        if cache.is_dir() and "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
            monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(cache))
    return pw_mod.sync_playwright().start()


def _callback_server():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    hits = []

    class Callback(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"signed in")

        def log_message(self, *a):
            pass

    cb = HTTPServer(("127.0.0.1", 0), Callback)
    threading.Thread(target=cb.serve_forever, daemon=True).start()
    return cb, hits


@pytest.mark.parametrize("decision", ["allow", "deny"])
def test_signin_and_consent_in_a_browser(served, monkeypatch, decision):
    """What `claude mcp add --transport http` then `/mcp` does: register a loopback client, open /oauth/authorize in
    the browser, sign in, see the consent page, click Allow (or Deny), land on the loopback callback, exchange the
    code. Chromium, the real CSP, a served instance on its own embedded Postgres."""
    s = served()
    url = s["url"]
    cb, hits = _callback_server()
    redirect = f"http://127.0.0.1:{cb.server_address[1]}/callback"
    pw = None
    try:
        with httpx.Client(base_url=url, timeout=30) as c:
            r = c.post("/oauth/register", json={"client_name": "Claude Code (dockitchen)", "redirect_uris": [redirect],
                                                "token_endpoint_auth_method": "none"})
            assert r.status_code == 201, r.text
            cid = r.json()["client_id"]
        params = {"response_type": "code", "client_id": cid, "redirect_uri": redirect, "state": "st",
                  "code_challenge": s256(VERIFIER), "code_challenge_method": "S256", "resource": url + "/mcp"}
        pw = _browser(monkeypatch)
        try:
            browser = pw.chromium.launch()
        except Exception as e:       # noqa: BLE001 - skip only when the binary is missing
            if "Executable doesn't exist" not in str(e):
                raise
            pytest.skip(f"Playwright browsers not installed: {e}")
        page = browser.new_page()
        errors = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.goto(url + "/oauth/authorize?" + urlencode(params))
        page.wait_for_url(re.compile(r".*/signin\?next=.*"))
        page.fill("input[name=email]", "owner@example.com")
        page.fill("input[name=password]", GOOD)
        page.click("button[type=submit]")
        page.wait_for_selector("#dk-allow")
        body = page.text_content("body")
        assert "Claude Code (dockitchen)" in body and f"127.0.0.1:{cb.server_address[1]}" in body
        assert "owner@example.com" in body
        page.click("#dk-allow" if decision == "allow" else "#dk-deny")
        page.wait_for_url(re.compile(re.escape(redirect) + r"\?.*"), timeout=15000)
        assert "signed in" in page.text_content("body")
        assert len(hits) == 1
        q = parse_qs(urlparse(hits[0]).query)
        assert q["state"] == ["st"]
        assert not [e for e in errors if "Content Security Policy" in e]
        browser.close()
        if decision == "deny":
            assert q["error"] == ["access_denied"] and "code" not in q
            return
        with httpx.Client(base_url=url, timeout=30) as c:
            r = c.post("/oauth/token", data={"grant_type": "authorization_code", "code": q["code"][0],
                                             "redirect_uri": redirect, "code_verifier": VERIFIER, "client_id": cid,
                                             "resource": url + "/mcp"})
            assert r.status_code == 200, r.text
            pair = r.json()
        with Session(s["app"].state.executor.engine) as sess:
            assert s["app"].state.oauth.verify_access(sess, pair["access_token"]).email == "owner@example.com"
            assert sess.scalar(select(func.count()).select_from(OAuth2Token)) == 1
    finally:
        if pw is not None:
            pw.stop()
        cb.shutdown()


def test_register_error_body_is_json(app):
    r = register(app, redirect_uris=["https://evil.example/"])
    assert json.loads(r.text)["error_description"]
