# Ported from dataops-testgen tests/unit/api/oauth/test_server.py (Apache-2.0, DataKitchen, Inc.)
"""Step 2.6 M1, Task 17: the OAuth models, the access tokens and the authorization server.

The original tests drove the server through mocks; here they run against the embedded Postgres, through the server's
own entry points (the routes are Task 18). Confidential clients do not exist on this server: the tests that checked
their methods now check that such a client is refused."""
from __future__ import annotations

import base64
import hashlib
import threading
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from authlib.oauth2.rfc6749.errors import InvalidRequestError, OAuth2Error
from fastapi import Request
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from dockitchen import portable
from dockitchen.server import accounts, audit, db, dbupgrade, sessions
from dockitchen.server.config import ServerConfig
from dockitchen.server.models import Account
from dockitchen.server.oauth import server as oserver
from dockitchen.server.oauth import tokens
from dockitchen.server.oauth.models import OAuth2AuthorizationCode, OAuth2Client, OAuth2Token
from dockitchen.server.statedir import Keys

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

KEY = b"t" * 32
KEYS = Keys(token=KEY, session=b"s" * 32)
REDIRECT_URI = "http://127.0.0.1:53682/callback"
CODE_VERIFIER = "v" * 64
P1, P2 = 47001, 47002


def _s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def _basic(client_id: str, secret: str) -> dict[str, str]:
    return {"Authorization": f"Basic {base64.b64encode(f'{client_id}:{secret}'.encode()).decode()}"}


def _cfg(tmp_path, port=P1) -> ServerConfig:
    return ServerConfig(state_dir=tmp_path / f"state-{port}", workspace=tmp_path / "ws", port=port,
                        single_user=True, public_url=f"http://127.0.0.1:{port}")


@pytest.fixture
def sess(pg):
    eng = db.init_engine(pg)
    dbupgrade.upgrade(eng)
    with Session(eng, expire_on_commit=False) as s:
        yield s
    eng.dispose()


@pytest.fixture
def srv(tmp_path):
    return oserver.AuthorizationServer(_cfg(tmp_path), KEYS)


@pytest.fixture
def alice(sess) -> Account:
    return accounts.create(sess, "alice@example.com", "Alice", "password", "user", password="correct horse battery",
                           approved_by="owner")


@pytest.fixture
def clock(monkeypatch):
    """`tokens.now()` under the test's control: `clock.t` is the current epoch second."""
    class Clock:
        t = tokens.now()
    c = Clock()
    monkeypatch.setattr(tokens, "now", lambda: c.t)
    return c


@pytest.fixture
def audited(monkeypatch):
    calls = []
    monkeypatch.setattr(audit, "record", lambda session, action, account, **f: calls.append((action, account, f)))
    return calls


def add_client(sess, client_id="pub", auth_method="none", redirect=REDIRECT_URI, scope="") -> OAuth2Client:
    client = OAuth2Client(client_id=client_id, client_secret=None if auth_method == "none" else "the-real-secret",
                          client_id_issued_at=tokens.now())
    client.set_client_metadata({"client_name": "Claude Code", "grant_types": ["authorization_code", "refresh_token"],
                                "redirect_uris": [redirect], "response_types": ["code"], "scope": scope,
                                "token_endpoint_auth_method": auth_method})
    sess.add(client)
    sess.commit()
    return client


def authorize_params(client_id="pub", **over) -> dict:
    return {"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT_URI, "state": "st",
            "code_challenge": _s256(CODE_VERIFIER), "code_challenge_method": "S256", **over}


def get_code(srv, sess, account, client_id="pub", **over) -> str:
    status, _payload, headers = srv.authorization_response(sess, authorize_params(client_id, **over), account)
    assert status == 302, (status, _payload)
    location = dict(headers)["Location"]
    assert location.startswith(REDIRECT_URI)
    q = parse_qs(urlparse(location).query)
    assert q["state"] == ["st"]
    return q["code"][0]


def code_form(code, client_id="pub", **extra) -> dict:
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI,
            "code_verifier": CODE_VERIFIER, **extra}
    if client_id:
        form["client_id"] = client_id
    return form


def refresh_form(refresh, client_id="pub", **extra) -> dict:
    return {"grant_type": "refresh_token", "refresh_token": refresh, "client_id": client_id, **extra}


def issue(srv, sess, account, client_id="pub") -> dict:
    status, payload, _ = srv.token_response(sess, code_form(get_code(srv, sess, account, client_id), client_id))
    assert status == 200, payload
    return payload


def all_rows(sess) -> list[OAuth2Token]:
    sess.expire_all()
    return list(sess.scalars(select(OAuth2Token)))


def accepted(srv, sess, access) -> bool:
    try:
        srv.verify_access(sess, access)
    except tokens.InvalidToken:
        return False
    return True


# ---- tokens

def test_access_token_has_aud_and_typ(srv, sess, alice, pub):
    pair = issue(srv, sess, alice)
    claims = jwt.decode(pair["access_token"], KEY, algorithms=["HS256"], audience=srv.cfg.mcp_url)
    assert claims["aud"] == f"http://127.0.0.1:{P1}/mcp"
    assert claims["typ"] == "access"
    assert claims["sub"] == str(alice.id)
    assert set(claims) == {"sub", "aud", "typ", "jti", "exp"}
    assert jwt.get_unverified_header(pair["access_token"])["alg"] == "HS256"
    assert pair["token_type"] == "Bearer" and pair["expires_in"] == tokens.ACCESS_TTL_S == 3600
    assert tokens.decode_access(KEY, pair["access_token"], srv.cfg.mcp_url)["jti"] == claims["jti"]
    assert srv.verify_access(sess, pair["access_token"]).id == alice.id


def test_ttls():
    assert (tokens.ACCESS_TTL_S, tokens.REFRESH_TTL_S, tokens.REUSE_GRACE_S) == (3600, 30 * 86400, 60)


def test_mint_access_returns_token_jti_exp():
    tok, jti, exp = tokens.mint_access(KEY, "acct-1", "http://h/mcp")
    claims = tokens.decode_access(KEY, tok, "http://h/mcp")
    assert (claims["jti"], claims["exp"], claims["sub"]) == (jti, exp, "acct-1")
    assert tokens.now() + 3590 < exp <= tokens.now() + 3600


def test_token_for_other_audience_refused(tmp_path, sess, alice, pub):
    """C10, Review Focus 5: two instances on one host, the same token.key, only the port differs: the refusal can
    only come from the `aud` check."""
    one = oserver.AuthorizationServer(_cfg(tmp_path, P1), KEYS)
    two = oserver.AuthorizationServer(_cfg(tmp_path, P2), KEYS)
    assert one.keys.token == two.keys.token
    access = issue(one, sess, alice)["access_token"]
    assert accepted(one, sess, access)
    assert not accepted(two, sess, access)
    with pytest.raises(tokens.InvalidToken):
        tokens.decode_access(KEY, access, f"http://127.0.0.1:{P2}/mcp")


@pytest.mark.parametrize("change", ["typ", "alg-none", "other-key", "no-jti", "expired", "no-aud"])
def test_decode_access_refuses_a_forged_or_wrong_token(change):
    aud = "http://127.0.0.1:1/mcp"
    claims = {"sub": "a", "aud": aud, "typ": "access", "jti": "j" * 32, "exp": tokens.now() + 60}
    key, alg = KEY, "HS256"
    if change == "typ":
        claims["typ"] = "refresh"
    elif change == "no-jti":
        del claims["jti"]
    elif change == "expired":
        claims["exp"] = tokens.now() - 10
    elif change == "no-aud":
        del claims["aud"]
    elif change == "other-key":
        key = b"x" * 32
    if change == "alg-none":
        token = jwt.encode(claims, None, algorithm="none")
    else:
        token = jwt.encode(claims, key, algorithm=alg)
    with pytest.raises(tokens.InvalidToken):
        tokens.decode_access(KEY, token, aud)


def test_successor_is_the_hmac_of_the_refresh_token():
    refresh = "some-refresh-token"
    nxt, jti = tokens.successor(KEY, refresh)
    import hmac
    mac = hmac.new(KEY, refresh.encode(), hashlib.sha256).digest()
    assert nxt == base64.urlsafe_b64encode(mac).rstrip(b"=").decode()
    assert jti == hmac.new(KEY, (refresh + ":access").encode(), hashlib.sha256).hexdigest()[:32]
    assert tokens.successor(KEY, refresh) == (nxt, jti)
    assert tokens.successor(b"o" * 32, refresh) != (nxt, jti)
    assert tokens.sha256("abc") == hashlib.sha256(b"abc").hexdigest()


def test_session_cookie_is_not_a_bearer_token(srv, sess, alice):
    cookie, csrf = sessions.issue(sess, alice, KEYS.session)
    for value in (cookie, csrf, cookie.split(".")[0]):
        with pytest.raises(tokens.InvalidToken):
            tokens.decode_access(KEY, value, srv.cfg.mcp_url)
        assert not accepted(srv, sess, value)


def test_refresh_stored_as_hash(srv, sess, alice, pub):
    pair = issue(srv, sess, alice)
    second = srv.token_response(sess, refresh_form(pair["refresh_token"]))[1]
    secrets_ = [pair["refresh_token"], second["refresh_token"], pair["access_token"], second["access_token"]]
    rows = all_rows(sess)
    assert {r.refresh_hash for r in rows} == {tokens.sha256(pair["refresh_token"]),
                                              tokens.sha256(second["refresh_token"])}
    dump = "\n".join(str(row) for row in sess.execute(text("SELECT * FROM oauth_token")).all())
    dump += "\n".join(str(row) for row in sess.execute(text("SELECT * FROM oauth_code")).all())
    for secret in secrets_:
        assert secret not in dump


def test_code_stored_as_hash(srv, sess, alice):
    add_client(sess)
    code = get_code(srv, sess, alice)
    dump = "\n".join(str(row) for row in sess.execute(text("SELECT * FROM oauth_code")).all())
    assert code not in dump and tokens.sha256(code) in dump
    srv.token_response(sess, code_form(code))
    (row,) = all_rows(sess)
    assert row.code_hash == tokens.sha256(code)


# ---- authorization code grant (ported)

@pytest.fixture
def pub(sess):
    return add_client(sess)


def test_public_client_exchanges_code_without_secret(srv, sess, alice, pub, audited):
    status, payload, _ = srv.token_response(sess, code_form(get_code(srv, sess, alice)))
    assert status == 200
    assert payload["access_token"] and payload["refresh_token"]
    (row,) = all_rows(sess)
    assert row.account_id == alice.id and row.client_id == "pub" and row.parent_id is None
    assert row.family_id and row.family_issued_at == row.issued_at
    assert [a for a, _, _ in audited] == ["oauth_token_issued"]
    assert all(payload["refresh_token"] not in repr(f) and payload["access_token"] not in repr(f)
               for _, _, f in audited)


def test_public_client_without_code_verifier_is_rejected(srv, sess, alice, pub):
    form = code_form(get_code(srv, sess, alice))
    del form["code_verifier"]
    status, payload, _ = srv.token_response(sess, form)
    assert status == 400
    assert not all_rows(sess)


def test_wrong_code_verifier_is_rejected(srv, sess, alice, pub):
    status, payload, _ = srv.token_response(sess, code_form(get_code(srv, sess, alice), code_verifier="w" * 64))
    assert (status, payload["error"]) == (400, "invalid_grant")
    assert not all_rows(sess)


def test_authorize_without_code_challenge_is_refused(srv, sess, alice, pub):
    params = authorize_params()
    del params["code_challenge"]
    with pytest.raises(OAuth2Error):
        srv.consent_grant(sess, params)
    status, payload, headers = srv.authorization_response(sess, params, alice)
    assert "code=" not in dict(headers).get("Location", "")       # a 302 carries error=invalid_request, never a code
    assert not sess.scalars(select(OAuth2AuthorizationCode)).first()


def test_authorize_with_plain_challenge_is_refused(srv, sess, alice, pub):
    with pytest.raises(OAuth2Error):
        srv.consent_grant(sess, authorize_params(code_challenge_method="plain", code_challenge=CODE_VERIFIER))


def test_consent_grant_names_the_client(srv, sess, pub):
    grant = srv.consent_grant(sess, authorize_params())
    assert grant.client.client_id == "pub"
    assert grant.client.client_metadata["client_name"] == "Claude Code"


@pytest.mark.parametrize("redirect", ["http://127.0.0.1:53683/callback", "http://127.0.0.1:53682/other",
                                      "http://localhost:53682/callback", "https://evil.example/callback", ""])
def test_redirect_uri_must_match_exactly(srv, sess, alice, pub, redirect):
    params = authorize_params(redirect_uri=redirect)
    if not redirect:
        del params["redirect_uri"]
    with pytest.raises(OAuth2Error):
        srv.consent_grant(sess, params)
    status, _, headers = srv.authorization_response(sess, params, alice)
    assert status == 400
    assert "Location" not in dict(headers)


def test_token_redirect_uri_must_match_the_codes(srv, sess, alice, pub):
    code = get_code(srv, sess, alice)
    status, payload, _ = srv.token_response(sess, code_form(code, redirect_uri="http://127.0.0.1:53683/callback"))
    assert (status, payload["error"]) == (400, "invalid_grant")


def test_deny_redirects_with_access_denied(srv, sess, pub):
    status, _, headers = srv.authorization_response(sess, authorize_params(), None)
    assert status == 302
    q = parse_qs(urlparse(dict(headers)["Location"]).query)
    assert q["error"] == ["access_denied"] and "code" not in q


@pytest.mark.parametrize("state", ["pending", "disabled"])
def test_inactive_account_gets_no_code(srv, sess, alice, pub, state):
    sess.execute(update(Account).where(Account.id == alice.id).values(state=state))
    sess.commit()
    sess.refresh(alice)
    status, _, headers = srv.authorization_response(sess, authorize_params(), alice)
    assert "code=" not in dict(headers).get("Location", "")
    assert not sess.scalars(select(OAuth2AuthorizationCode)).first()


def test_code_of_account_disabled_before_exchange_is_refused(srv, sess, alice, pub):
    code = get_code(srv, sess, alice)
    sess.execute(update(Account).where(Account.id == alice.id).values(state="disabled"))
    sess.commit()
    status, payload, _ = srv.token_response(sess, code_form(code))
    assert status == 400
    assert not all_rows(sess)


def test_code_is_single_use_and_reuse_revokes_its_tokens(srv, sess, alice, pub):
    """RFC 6749 4.1.2: a code used twice is refused, and the tokens issued from it are revoked."""
    code = get_code(srv, sess, alice)
    first = srv.token_response(sess, code_form(code))[1]
    status, payload, _ = srv.token_response(sess, code_form(code))
    assert (status, payload["error"]) == (400, "invalid_grant")
    assert not accepted(srv, sess, first["access_token"])
    assert srv.token_response(sess, refresh_form(first["refresh_token"]))[0] == 400


def test_code_expires(srv, sess, alice, pub, clock):
    code = get_code(srv, sess, alice)
    clock.t += 301
    status, payload, _ = srv.token_response(sess, code_form(code))
    assert (status, payload["error"]) == (400, "invalid_grant")


def test_code_is_bound_to_its_client(srv, sess, alice, pub):
    add_client(sess, "other")
    code = get_code(srv, sess, alice)
    status, payload, _ = srv.token_response(sess, code_form(code, client_id="other"))
    assert (status, payload["error"]) == (400, "invalid_grant")


def test_wrong_resource_refused_at_authorize_and_token(srv, sess, alice, pub):
    with pytest.raises(OAuth2Error):
        srv.consent_grant(sess, authorize_params(resource=f"http://127.0.0.1:{P2}/mcp"))
    code = get_code(srv, sess, alice, resource=srv.cfg.mcp_url)
    status, payload, _ = srv.token_response(sess, code_form(code, resource=f"http://127.0.0.1:{P2}/mcp"))
    assert (status, payload["error"]) == (400, "invalid_target")
    assert srv.token_response(sess, code_form(code, resource=srv.cfg.mcp_url))[0] == 200


def test_a_scope_the_client_did_not_register_is_granted_and_refreshes(srv, sess, alice, pub):
    code = get_code(srv, sess, alice, scope="read")
    first = srv.token_response(sess, code_form(code))[1]
    assert first["scope"] == "read"
    assert srv.token_response(sess, refresh_form(first["refresh_token"], scope="read"))[0] == 200


# ---- client authentication (ported: only public clients exist here)

def test_public_client_with_wrong_basic_secret_is_rejected(srv, sess, alice, pub):
    status, payload, headers = srv.token_response(sess, code_form(get_code(srv, sess, alice)), _basic("pub", "guess"))
    assert (status, payload["error"]) == (401, "invalid_client")
    assert "WWW-Authenticate" in dict(headers)
    assert not all_rows(sess)


def test_public_client_with_wrong_post_secret_is_rejected(srv, sess, alice, pub):
    status, payload, _ = srv.token_response(sess, code_form(get_code(srv, sess, alice), client_secret="guess"))
    assert (status, payload["error"]) == (400, "invalid_client")   # 401 only after a Basic attempt (RFC 6749 5.2)
    assert not all_rows(sess)


def test_public_client_refresh_with_secret_is_rejected(srv, sess, alice, pub):
    first = issue(srv, sess, alice)
    status, payload, _ = srv.token_response(sess, refresh_form(first["refresh_token"], client_secret="guess"))
    assert (status, payload["error"]) == (400, "invalid_client")
    (row,) = all_rows(sess)
    assert row.rotated_at is None and not row.refresh_revoked_at


@pytest.mark.parametrize("auth_method", ["client_secret_basic", "client_secret_post"])
def test_confidential_client_is_refused(srv, sess, alice, auth_method):
    add_client(sess, "conf", auth_method)
    code = get_code(srv, sess, alice, "conf")
    if auth_method == "client_secret_basic":
        r = srv.token_response(sess, code_form(code, client_id=None), _basic("conf", "the-real-secret"))
    else:
        r = srv.token_response(sess, code_form(code, "conf", client_secret="the-real-secret"))
    assert r[0] == (401 if auth_method == "client_secret_basic" else 400) and r[1]["error"] == "invalid_client"
    assert srv.token_response(sess, code_form(code, "conf"))[1]["error"] == "invalid_client"
    assert not all_rows(sess)


def test_unknown_client_is_refused(srv, sess, alice):
    with pytest.raises(OAuth2Error):
        srv.consent_grant(sess, authorize_params("nobody"))
    assert srv.token_response(sess, code_form("x", "nobody"))[1]["error"] == "invalid_client"


# ---- refresh grant

def test_public_client_refresh_rotates_and_keeps_old_access(srv, sess, alice, pub, audited):
    first = issue(srv, sess, alice)
    status, second, _ = srv.token_response(sess, refresh_form(first["refresh_token"]))
    assert status == 200
    assert second["refresh_token"] and second["refresh_token"] != first["refresh_token"]
    assert second["access_token"] != first["access_token"]
    old, new = sorted(all_rows(sess), key=lambda r: r.parent_id is not None)
    assert old.rotated_at and not old.refresh_revoked_at and not old.access_revoked_at
    assert new.parent_id == old.id and new.family_id == old.family_id
    assert new.family_issued_at == old.family_issued_at
    assert accepted(srv, sess, first["access_token"]) and accepted(srv, sess, second["access_token"])
    assert srv.token_response(sess, refresh_form(second["refresh_token"]))[0] == 200
    assert [a for a, _, _ in audited] == ["oauth_token_issued", "oauth_token_refreshed", "oauth_token_refreshed"]


def test_successor_pair_is_derived_from_the_presented_token(srv, sess, alice, pub):
    first = issue(srv, sess, alice)
    second = srv.token_response(sess, refresh_form(first["refresh_token"]))[1]
    nxt, jti = tokens.successor(KEY, first["refresh_token"])
    assert second["refresh_token"] == nxt
    assert tokens.decode_access(KEY, second["access_token"], srv.cfg.mcp_url)["jti"] == jti


def test_refresh_reuse_within_60s_returns_same_pair(srv, sess, alice, pub, clock):
    """C9: the rotated token presented again at +30 s gets the first rotation's pair, byte for byte; the family
    stays valid."""
    first = issue(srv, sess, alice)
    status, second, _ = srv.token_response(sess, refresh_form(first["refresh_token"]))
    assert status == 200
    clock.t += 30
    status, again, _ = srv.token_response(sess, refresh_form(first["refresh_token"]))
    assert status == 200
    assert again["access_token"] == second["access_token"]
    assert again["refresh_token"] == second["refresh_token"]
    assert len(all_rows(sess)) == 2
    assert accepted(srv, sess, second["access_token"]) and accepted(srv, sess, first["access_token"])
    assert srv.token_response(sess, refresh_form(second["refresh_token"]))[0] == 200


def test_refresh_reuse_after_60s_revokes_family(srv, sess, alice, pub, clock, audited):
    first = issue(srv, sess, alice)
    second = srv.token_response(sess, refresh_form(first["refresh_token"]))[1]
    clock.t += 10
    third = srv.token_response(sess, refresh_form(second["refresh_token"]))[1]
    clock.t += 61
    status, payload, _ = srv.token_response(sess, refresh_form(second["refresh_token"]))
    assert (status, payload["error"]) == (400, "invalid_grant")
    assert srv.token_response(sess, refresh_form(third["refresh_token"]))[0] == 400
    for pair in (first, second, third):
        assert not accepted(srv, sess, pair["access_token"])
    assert all(r.refresh_revoked_at and r.access_revoked_at for r in all_rows(sess))
    assert "oauth_refresh_reuse" in [a for a, _, _ in audited]


def test_grace_replay_is_audited(srv, sess, alice, pub, clock, audited):
    """The grace answer is recorded, with no token in the record."""
    first = issue(srv, sess, alice)
    second = srv.token_response(sess, refresh_form(first["refresh_token"]))[1]
    clock.t += 5
    again = srv.token_response(sess, refresh_form(first["refresh_token"]))[1]
    assert (again["access_token"], again["refresh_token"]) == (second["access_token"], second["refresh_token"])
    actions = [a for a, _, _ in audited]
    assert actions[-1] == "oauth_refresh_replayed"
    _, account, fields = audited[-1]
    assert account.id == alice.id and fields["client_id"] == "pub"
    assert not any(v in str(fields) for v in (*first.values(), *second.values()) if isinstance(v, str) and len(v) > 20)


def test_grace_reuse_after_successor_rotated_revokes_family(srv, sess, alice, pub, clock, audited):
    """R0 presented again inside the grace, after its successor R1 has itself been rotated: an honest client almost
    never does this (it already used R1), so it is treated as theft: audited, and the whole family revoked."""
    first = issue(srv, sess, alice)
    second = srv.token_response(sess, refresh_form(first["refresh_token"]))[1]
    clock.t += 5
    third = srv.token_response(sess, refresh_form(second["refresh_token"]))[1]
    clock.t += 5
    status, payload, _ = srv.token_response(sess, refresh_form(first["refresh_token"]))
    assert (status, payload["error"]) == (400, "invalid_grant")
    assert srv.token_response(sess, refresh_form(third["refresh_token"]))[0] == 400
    for pair in (first, second, third):
        assert not accepted(srv, sess, pair["access_token"])
    assert all(r.refresh_revoked_at and r.access_revoked_at for r in all_rows(sess))
    reuse = [f for a, _, f in audited if a == "oauth_refresh_reuse"]
    assert reuse and reuse[-1]["within_grace"] is True and reuse[-1]["family_revoked"] is True


def test_grace_reuse_after_successor_access_revoked_is_refused_and_audited(srv, sess, alice, pub, clock, audited):
    """Inside the grace with the successor's access token revoked: the pair cannot be answered again, so the request
    is refused (and audited) without revoking the family, whose refresh token is still the client's to use."""
    first = issue(srv, sess, alice)
    second = srv.token_response(sess, refresh_form(first["refresh_token"]))[1]
    assert srv.revocation_response(sess, {"token": second["access_token"], "client_id": "pub",
                                          "token_type_hint": "access_token"})[0] == 200
    clock.t += 5
    status, _, _ = srv.token_response(sess, refresh_form(first["refresh_token"]))
    assert status == 400
    reuse = [f for a, _, f in audited if a == "oauth_refresh_reuse"]
    assert reuse and reuse[-1]["within_grace"] is True and reuse[-1]["family_revoked"] is False
    assert srv.token_response(sess, refresh_form(second["refresh_token"]))[0] == 200


def test_refresh_reuse_at_exactly_61s_after_first_rotation(srv, sess, alice, pub, clock):
    first = issue(srv, sess, alice)
    second = srv.token_response(sess, refresh_form(first["refresh_token"]))[1]
    clock.t += 61
    assert srv.token_response(sess, refresh_form(first["refresh_token"]))[0] == 400
    assert not accepted(srv, sess, second["access_token"])
    assert srv.token_response(sess, refresh_form(second["refresh_token"]))[0] == 400


def test_reuse_revocation_leaves_other_families_alone(srv, sess, alice, pub, clock):
    one = issue(srv, sess, alice)
    two = issue(srv, sess, alice)
    srv.token_response(sess, refresh_form(one["refresh_token"]))
    clock.t += 61
    srv.token_response(sess, refresh_form(one["refresh_token"]))
    assert accepted(srv, sess, two["access_token"])
    assert srv.token_response(sess, refresh_form(two["refresh_token"]))[0] == 200


def test_grace_reuse_by_another_client_is_refused(srv, sess, alice, pub, clock):
    add_client(sess, "other")
    first = issue(srv, sess, alice)
    srv.token_response(sess, refresh_form(first["refresh_token"]))
    clock.t += 5
    status, payload, _ = srv.token_response(sess, refresh_form(first["refresh_token"], client_id="other"))
    assert (status, payload["error"]) == (400, "invalid_grant")


def test_public_client_refresh_chain_expires_with_its_first_token(srv, sess, alice, pub, clock):
    first = issue(srv, sess, alice)
    clock.t += tokens.REFRESH_TTL_S - 30
    second = srv.token_response(sess, refresh_form(first["refresh_token"]))[1]
    clock.t += 60
    status, payload, _ = srv.token_response(sess, refresh_form(second["refresh_token"]))
    assert (status, payload["error"]) == (400, "invalid_grant")


def test_refresh_refused_for_disabled_account(srv, sess, alice, pub):
    first = issue(srv, sess, alice)
    sess.execute(update(Account).where(Account.id == alice.id).values(state="disabled"))
    sess.commit()
    status, payload, _ = srv.token_response(sess, refresh_form(first["refresh_token"]))
    assert status == 400 and "access_token" not in payload
    assert not accepted(srv, sess, first["access_token"])


def test_grace_answer_refused_for_disabled_account(srv, sess, alice, pub):
    first = issue(srv, sess, alice)
    srv.token_response(sess, refresh_form(first["refresh_token"]))
    sess.execute(update(Account).where(Account.id == alice.id).values(state="disabled"))
    sess.commit()
    status, payload, _ = srv.token_response(sess, refresh_form(first["refresh_token"]))
    assert status == 400 and "access_token" not in payload


def test_unknown_refresh_token_is_refused(srv, sess, alice, pub):
    issue(srv, sess, alice)
    status, payload, _ = srv.token_response(sess, refresh_form("nope"))
    assert (status, payload["error"]) == (400, "invalid_grant")


def test_concurrent_refreshes_of_one_token_get_one_pair(srv, pg, sess, alice, pub):
    """Two refreshes racing on one token: the row lock serializes them, so the second takes the grace answer."""
    first = issue(srv, sess, alice)
    results, barrier = [], threading.Barrier(4)

    def go():
        with db.session() as s:
            barrier.wait()
            results.append(srv.token_response(s, refresh_form(first["refresh_token"])))
    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [r[0] for r in results] == [200] * 4, results
    assert len({(r[1]["access_token"], r[1]["refresh_token"]) for r in results}) == 1
    assert len(all_rows(sess)) == 2


# ---- verify_access (the check behind every MCP call)

def test_verify_access_refuses_revoked_expired_and_inactive(srv, sess, alice, pub, clock):
    pair = issue(srv, sess, alice)
    assert accepted(srv, sess, pair["access_token"])
    (row,) = all_rows(sess)
    row.issued_at -= tokens.ACCESS_TTL_S + 1
    sess.commit()
    assert not accepted(srv, sess, pair["access_token"])
    pair = issue(srv, sess, alice)
    sess.execute(update(Account).where(Account.id == alice.id).values(state="disabled"))
    sess.commit()
    assert not accepted(srv, sess, pair["access_token"])


def test_verify_access_refuses_a_token_with_no_row(srv, sess, alice):
    access, _, _ = tokens.mint_access(KEY, str(alice.id), srv.cfg.mcp_url)
    assert not accepted(srv, sess, access)


def test_verify_access_refuses_a_row_for_another_account(srv, sess, alice, pub):
    pair = issue(srv, sess, alice)
    bob = accounts.create(sess, "bob@example.com", "Bob", "password", "user", password="correct horse battery",
                          approved_by="owner")
    claims = tokens.decode_access(KEY, pair["access_token"], srv.cfg.mcp_url)
    forged = tokens.encode_access(KEY, str(bob.id), srv.cfg.mcp_url, claims["jti"], claims["exp"])
    assert not accepted(srv, sess, forged)


# ---- revocation (RFC 7009)

def test_public_client_revokes_its_refresh_token_and_its_family(srv, sess, alice, pub, audited):
    first = issue(srv, sess, alice)
    second = srv.token_response(sess, refresh_form(first["refresh_token"]))[1]
    status, _, _ = srv.revocation_response(sess, {"token": second["refresh_token"], "client_id": "pub"})
    assert status == 200
    assert all(r.refresh_revoked_at and r.access_revoked_at for r in all_rows(sess))
    assert not accepted(srv, sess, first["access_token"]) and not accepted(srv, sess, second["access_token"])
    assert srv.token_response(sess, refresh_form(second["refresh_token"]))[0] == 400
    assert "oauth_token_revoked" in [a for a, _, _ in audited]


def test_revoking_an_access_token_alone_keeps_the_refresh_token(srv, sess, alice, pub):
    pair = issue(srv, sess, alice)
    status, _, _ = srv.revocation_response(sess, {"token": pair["access_token"], "client_id": "pub",
                                                  "token_type_hint": "access_token"})
    assert status == 200
    assert not accepted(srv, sess, pair["access_token"])
    assert srv.token_response(sess, refresh_form(pair["refresh_token"]))[0] == 200


def test_revoking_by_refresh_token_under_an_access_hint_still_revokes_the_family(srv, sess, alice, pub):
    pair = issue(srv, sess, alice)
    srv.revocation_response(sess, {"token": pair["refresh_token"], "client_id": "pub",
                                   "token_type_hint": "access_token"})
    assert srv.token_response(sess, refresh_form(pair["refresh_token"]))[0] == 400


def test_public_client_revokes_with_a_bearer_header(srv, sess, alice, pub):
    pair = issue(srv, sess, alice)
    status, _, _ = srv.revocation_response(sess, {"token": pair["refresh_token"], "client_id": "pub"},
                                           {"Authorization": f"Bearer {pair['access_token']}"})
    assert status == 200


def test_revoking_an_unknown_token_answers_200(srv, sess, alice, pub):
    assert srv.revocation_response(sess, {"token": "nothing-like-it", "client_id": "pub"})[0] == 200


def test_another_client_cannot_revoke_the_token(srv, sess, alice, pub):
    add_client(sess, "other")
    pair = issue(srv, sess, alice)
    status, _, _ = srv.revocation_response(sess, {"token": pair["refresh_token"], "client_id": "other"})
    assert status == 400
    assert srv.token_response(sess, refresh_form(pair["refresh_token"]))[0] == 200


def test_confidential_client_cannot_revoke_by_client_id_alone(srv, sess, alice):
    add_client(sess, "conf", "client_secret_basic")
    status, payload, _ = srv.revocation_response(sess, {"token": "x", "client_id": "conf"})
    assert (status, payload["error"]) == (400, "invalid_client")


# ---- S256CodeChallenge (ported unit tests)

def _challenge_grant(data: dict[str, str]) -> MagicMock:
    grant = MagicMock()
    grant.request.payload.data = data
    grant.request.payload.datalist = {key: [value] for key, value in data.items()}
    return grant


@pytest.mark.parametrize("method", ["plain", ""])
def test_code_challenge_rejects_methods_other_than_s256(method):
    grant = _challenge_grant({"code_challenge": _s256(CODE_VERIFIER), "code_challenge_method": method})
    with pytest.raises(InvalidRequestError, match="Unsupported 'code_challenge_method'"):
        oserver.S256CodeChallenge(required=True).validate_code_challenge(grant, REDIRECT_URI)


@pytest.mark.parametrize("data", [
    {"code_challenge": _s256(CODE_VERIFIER), "code_challenge_method": "S256"},
    {"code_challenge": _s256(CODE_VERIFIER)},
])
def test_code_challenge_accepts_s256_or_omitted_method(data):
    oserver.S256CodeChallenge(required=True).validate_code_challenge(_challenge_grant(data), REDIRECT_URI)


@pytest.mark.parametrize("data", [{}, {"code_challenge_method": "S256"}, {"code_challenge": ""}])
def test_code_challenge_is_required_for_every_client(data):
    with pytest.raises(InvalidRequestError, match="Missing 'code_challenge'"):
        oserver.S256CodeChallenge(required=True).validate_code_challenge(_challenge_grant(data), REDIRECT_URI)


# ---- server wiring (ported)

def test_create_authorization_server_returns_configured_server(srv):
    classes = [entry[0] for entry in srv._token_grants]
    assert oserver.RefreshTokenGrant in classes and oserver.AuthorizationCodeGrant in classes
    assert "revocation" in srv._endpoints


def test_generate_bearer_token_raises_when_no_user(srv):
    client = MagicMock(client_id="pub")
    with pytest.raises(RuntimeError):
        srv.generate_token(grant_type="authorization_code", client=client, user=None)


def test_migration_creates_the_oauth_tables(sess):
    names = set(sess.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")))
    assert {"oauth_client", "oauth_code", "oauth_token"} <= names
    cols = set(sess.scalars(text("SELECT column_name FROM information_schema.columns WHERE table_name='oauth_token'")))
    assert {"jti", "refresh_hash", "code_hash", "parent_id", "rotated_at", "family_id"} <= cols
    assert "access_token" not in cols and "refresh_token" not in cols


# ---- the consent redirect under the real CSP, in Chromium (spike lesson; Task 18 builds the consent page)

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


def test_consent_redirect_to_loopback_is_not_blocked_by_csp(served, monkeypatch):
    """The consent page (Task 18, C4) posts with `fetch` and then navigates to the redirect the JSON answer names.
    Under the server's one CSP (`form-action 'self'` included), Chromium must reach a loopback `redirect_uri` on
    another port: the callback server below sees the request."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from fastapi.responses import HTMLResponse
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
    cb_url = f"http://127.0.0.1:{cb.server_address[1]}/callback?code=abc&state=st"
    threading.Thread(target=cb.serve_forever, daemon=True).start()

    def routes(app):
        @app.get("/test/consent")
        def page(request: Request):
            nonce = request.state.csp_nonce
            return HTMLResponse(f"""<!doctype html><button id="allow">Allow</button>
<script nonce="{nonce}">document.getElementById('allow').addEventListener('click', async () => {{
  const r = await fetch('/test/consent-answer', {{headers: {{'Accept': 'application/json'}}}});
  const j = await r.json(); window.location.assign(j.redirect);
}});</script>""")

        @app.get("/test/consent-answer")
        def answer():
            return {"redirect": cb_url}

    s = served(routes=routes)
    pw = _browser(monkeypatch)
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
        resp = page.goto(s["url"] + "/test/consent")
        assert resp.status == 200, (resp.status, page.content())
        assert "form-action 'self'" in resp.headers["content-security-policy"]
        page.click("#allow")
        page.wait_for_url(cb_url, timeout=15000)
        assert "signed in" in page.text_content("body")
        assert hits == ["/callback?code=abc&state=st"]
        assert not [e for e in errors if "Content Security Policy" in e]
        browser.close()
    finally:
        pw.stop()
        cb.shutdown()

