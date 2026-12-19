# Ported from dataops-testgen testgen/api/oauth/server.py (Apache-2.0, DataKitchen, Inc.)
"""The OAuth 2.1 authorization server on authlib, one per instance: `AuthorizationServer(cfg, keys)`.

- Authorization code with PKCE, S256 only and always required. `redirect_uri` is required and must equal a
  registered one exactly. A code is good once, for five minutes; a code presented again revokes every token issued
  from it (RFC 6749 4.1.2).
- Refresh, rotating on every use. A rotated refresh token presented again within `REUSE_GRACE_S` of its rotation
  (a retry after a lost answer, or two refreshes racing) gets the pair already issued for it, byte for byte: the pair
  is derived from the presented token (`tokens.successor`), so no plain-text copy is kept. Presented later, it revokes
  the whole family; so does presenting it inside the grace after its successor has itself been rotated (the client
  already used the successor, so this is no retry). A family lives `REFRESH_TTL_S` from its first token.
- RFC 7009 revocation: a refresh token revokes its family, an access token only itself.
- Only public clients (`token_endpoint_auth_method` "none"). A request carrying a secret is refused.
- Only `active` accounts get codes or tokens, and `verify_access` (the check behind every MCP call) refuses a token
  whose account is no longer active.
- Every token's `aud` is this instance's `cfg.mcp_url`. A `resource` parameter (RFC 8707) that names anything else is
  refused at authorize and at token.

The routes (Task 18) call `consent_grant`, `authorization_response`, `token_response` and `revocation_response` with
their request's database session; each commits what it changed, error answers included (a reuse revocation is an
error answer that must stick). Issue, refresh, grace replay, revoke and reuse are passed to `audit.record`, never with a token.
"""
from __future__ import annotations

import contextlib
import contextvars
import logging
import uuid
from collections.abc import Iterator, Mapping
from typing import ClassVar

from authlib.oauth2.rfc6749 import AuthorizationServer as _AuthlibServer
from authlib.oauth2.rfc6749 import JsonRequest, OAuth2Request, grants
from authlib.oauth2.rfc6749.authenticate_client import authenticate_none
from authlib.oauth2.rfc6749.errors import InvalidClientError, InvalidRequestError, OAuth2Error
from authlib.oauth2.rfc6749.requests import BasicOAuth2Payload
from authlib.oauth2.rfc7009 import RevocationEndpoint
from authlib.oauth2.rfc7636 import CodeChallenge
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from dockitchen.server import audit
from dockitchen.server.models import Account
from dockitchen.server.oauth import tokens
from dockitchen.server.oauth.models import OAuth2AuthorizationCode, OAuth2Client, OAuth2ClientAuthMethod, OAuth2Token

LOG = logging.getLogger("dockitchen.server")
# authlib logs every issued token and code at DEBUG ("Issue token {...}"): never let its DEBUG records through, whatever
# level the root logger has (tokens never appear in logs).
logging.getLogger("authlib").setLevel(logging.INFO)

CLIENT_AUTH_METHODS = [m.value for m in OAuth2ClientAuthMethod]

_db: contextvars.ContextVar[Session | None] = contextvars.ContextVar("oauth_db", default=None)


@contextlib.contextmanager
def _bound(session: Session) -> Iterator[Session]:
    token = _db.set(session)
    try:
        yield session
    finally:
        _db.reset(token)


def _session() -> Session:
    session = _db.get()
    if session is None:
        raise RuntimeError("no database session bound to the authorization server")
    return session


def _active(account_id) -> Account | None:
    account = _session().get(Account, account_id, populate_existing=True)
    return account if account is not None and account.state == "active" else None


class InvalidTargetError(OAuth2Error):
    """RFC 8707: the `resource` is not this instance's MCP."""

    error = "invalid_target"


class _Request(OAuth2Request):
    """An authlib request from a plain dict of parameters (query or form) and headers."""

    def __init__(self, method: str, uri: str, data: Mapping[str, str], headers: Mapping[str, str] | None):
        super().__init__(method, uri, headers={str(k).title(): v for k, v in (headers or {}).items()})
        self._params = {str(k): v for k, v in data.items()}
        self.payload = BasicOAuth2Payload(self._params)

    @property
    def form(self):
        return self._params

    @property
    def args(self):
        return self._params


class S256CodeChallenge(CodeChallenge):
    DEFAULT_CODE_CHALLENGE_METHOD = "S256"
    SUPPORTED_CODE_CHALLENGE_METHOD: ClassVar[list[str]] = ["S256"]

    def validate_code_challenge(self, grant, redirect_uri):
        # Authlib makes PKCE optional for confidential clients and lets an empty method through,
        # which stores a method the token endpoint cannot verify.
        data = grant.request.payload.data
        if not data.get("code_challenge"):
            raise InvalidRequestError("Missing 'code_challenge'")
        method = data.get("code_challenge_method")
        if method is not None and method not in self.SUPPORTED_CODE_CHALLENGE_METHOD:
            raise InvalidRequestError("Unsupported 'code_challenge_method'")
        super().validate_code_challenge(grant, redirect_uri)


def _check_resource(server: AuthorizationServer, resource) -> None:
    if resource in (None, ""):
        return
    if not isinstance(resource, str) or resource.rstrip("/") != server.audience:
        raise InvalidTargetError(description=f"resource must be {server.audience}")


def revoke_account_tokens(session: Session, account_id, now: int) -> int:
    """Revoke every live OAuth access and refresh token of an account (disabled, tokens revoked by an admin, an
    authenticator replaced: Task 30). Personal access tokens are `pat.revoke_all`'s. Returns how many rows changed;
    the caller commits."""
    live = (OAuth2Token.account_id == account_id) & (OAuth2Token.kind == "oauth")
    ids = set(session.scalars(select(OAuth2Token.id).where(
        live, (OAuth2Token.access_revoked_at == 0) | (OAuth2Token.refresh_revoked_at == 0))))
    session.execute(update(OAuth2Token).where(live, OAuth2Token.access_revoked_at == 0).values(access_revoked_at=now))
    session.execute(update(OAuth2Token).where(live, OAuth2Token.refresh_revoked_at == 0).values(refresh_revoked_at=now))
    return len(ids)


def _revoke_family(family_id, now: int) -> int:
    """Revoke every live access and refresh token of a family. Returns the rows changed."""
    session = _session()
    n = session.execute(update(OAuth2Token).where(OAuth2Token.family_id == family_id,
                                                  OAuth2Token.access_revoked_at == 0)
                        .values(access_revoked_at=now)).rowcount
    n += session.execute(update(OAuth2Token).where(OAuth2Token.family_id == family_id,
                                                   OAuth2Token.refresh_revoked_at == 0)
                         .values(refresh_revoked_at=now)).rowcount
    session.expire_all()
    return n


class AuthorizationCodeGrant(grants.AuthorizationCodeGrant):
    TOKEN_ENDPOINT_AUTH_METHODS: ClassVar[list[str]] = CLIENT_AUTH_METHODS

    def validate_authorization_request(self):
        payload = self.request.payload
        if not payload.data.get("redirect_uri"):
            raise InvalidRequestError("Missing 'redirect_uri' in request.", state=payload.state)
        _check_resource(self.server, payload.data.get("resource"))
        return super().validate_authorization_request()

    def save_authorization_code(self, code, request):
        item = OAuth2AuthorizationCode(
            code=tokens.sha256(code), client_id=request.client.client_id, redirect_uri=request.payload.redirect_uri,
            response_type=request.payload.response_type or "", scope=request.scope or "", account_id=request.user.id,
            auth_time=tokens.now(), code_challenge=request.payload.data.get("code_challenge"),
            code_challenge_method=request.payload.data.get("code_challenge_method"),
            resource=request.payload.data.get("resource") or None)
        _session().add(item)
        return item

    def query_authorization_code(self, code, client):
        session = _session()
        code_hash = tokens.sha256(code)
        item = session.scalars(select(OAuth2AuthorizationCode).where(
            OAuth2AuthorizationCode.code == code_hash, OAuth2AuthorizationCode.client_id == client.client_id)
            .with_for_update()).first()
        if item is None:
            # Used before? Then it leaked: revoke what it bought.
            for family_id in set(session.scalars(select(OAuth2Token.family_id)
                                                 .where(OAuth2Token.code_hash == code_hash))):
                _revoke_family(family_id, tokens.now())
                audit.record(session, "oauth_code_reuse", None, client_id=client.client_id, family=str(family_id))
                LOG.warning("authorization code presented again: revoked its tokens (client_id=%s)", client.client_id)
            return None
        return None if item.is_expired() else item

    def validate_token_request(self):
        super().validate_token_request()
        _check_resource(self.server, self.request.payload.data.get("resource"))
        _check_resource(self.server, self.request.authorization_code.resource)

    def delete_authorization_code(self, authorization_code):
        _session().delete(authorization_code)

    def authenticate_user(self, authorization_code):
        return _active(authorization_code.account_id)


class RefreshTokenGrant(grants.RefreshTokenGrant):
    """Rotating refresh tokens with the reuse grace (module docstring)."""

    TOKEN_ENDPOINT_AUTH_METHODS: ClassVar[list[str]] = CLIENT_AUTH_METHODS
    INCLUDE_NEW_REFRESH_TOKEN = True

    _replay: OAuth2Token | None = None

    def authenticate_refresh_token(self, refresh_token):
        session = _session()
        item = session.scalars(select(OAuth2Token).where(OAuth2Token.refresh_hash == tokens.sha256(refresh_token))
                               .with_for_update().execution_options(populate_existing=True)).first()
        if item is None or not item.check_client(self.request.client):
            return None
        if item.refresh_revoked_at or item.refresh_family_expired():
            return None
        if item.rotated_at is None:
            return item
        now = tokens.now()
        account = session.get(Account, item.account_id)
        if now - item.rotated_at > tokens.REUSE_GRACE_S:
            revoked = _revoke_family(item.family_id, now)
            audit.record(session, "oauth_refresh_reuse", account, client_id=item.client_id,
                         family=str(item.family_id), within_grace=False, family_revoked=True)
            LOG.warning("rotated refresh token presented again: revoked %d live tokens of its family (client_id=%s)",
                        revoked, item.client_id)
            return None
        child = self._issued_child(item, refresh_token)
        if child is not None and not (child.rotated_at or child.refresh_revoked_at or child.access_revoked_at
                                      or child.is_expired()):
            self._replay = child
            return item
        if child is not None and child.rotated_at and not child.refresh_revoked_at:
            # Its successor has itself been rotated: the client already used R1, so R0 coming back is not a retry.
            revoked = _revoke_family(item.family_id, now)
            audit.record(session, "oauth_refresh_reuse", account, client_id=item.client_id,
                         family=str(item.family_id), within_grace=True, family_revoked=True)
            LOG.warning("recently rotated refresh token presented again after its successor was rotated: revoked %d "
                        "live tokens of its family (client_id=%s)", revoked, item.client_id)
            return None
        audit.record(session, "oauth_refresh_reuse", account, client_id=item.client_id, family=str(item.family_id),
                     within_grace=True, family_revoked=False)
        LOG.info("recently rotated refresh token presented again, its successor is gone: refused (client_id=%s)",
                 item.client_id)
        return None

    def _issued_child(self, item: OAuth2Token, refresh_token: str) -> OAuth2Token | None:
        """The row `item` rotated to, if it is the pair `refresh_token` derives (live or not: the caller decides)."""
        nxt, jti = tokens.successor(self.server.keys.token, refresh_token)
        child = _session().scalars(select(OAuth2Token).where(OAuth2Token.parent_id == item.id)
                                   .execution_options(populate_existing=True)).first()
        if child is None or child.jti != jti or child.refresh_hash != tokens.sha256(nxt):
            return None
        return child

    def authenticate_user(self, credential):
        return _active(credential.account_id)

    def issue_token(self, user, refresh_token):
        scope = self.request.payload.scope or refresh_token.get_scope()
        nxt, jti = tokens.successor(self.server.keys.token, self.request.form["refresh_token"])
        return self.server.bearer(user.id, jti, tokens.now() + tokens.ACCESS_TTL_S, nxt, scope)

    def create_token_response(self):
        child = self._replay
        if child is None:
            return super().create_token_response()
        if self.authenticate_user(child) is None:
            raise InvalidRequestError("There is no 'user' for this token.")
        nxt, _ = tokens.successor(self.server.keys.token, self.request.form["refresh_token"])
        token = self.server.bearer(child.account_id, child.jti, child.access_exp, nxt, child.scope)
        session = _session()
        audit.record(session, "oauth_refresh_replayed", session.get(Account, child.account_id),
                     client_id=child.client_id, family=str(child.family_id))
        LOG.info("recently rotated refresh token presented again: answered with its pair (client_id=%s)",
                 child.client_id)
        return 200, token, self.TOKEN_RESPONSE_HEADER

    def revoke_old_credential(self, refresh_token):
        """The rotated token's access token stays valid until it expires: a request already under way may carry it."""
        refresh_token.rotated_at = tokens.now()


class DocKitchenRevocationEndpoint(RevocationEndpoint):
    CLIENT_AUTH_METHODS: ClassVar[list[str]] = CLIENT_AUTH_METHODS

    def query_token(self, token_string, token_type_hint):
        session = _session()

        def by_refresh():
            return session.scalars(select(OAuth2Token)
                                   .where(OAuth2Token.refresh_hash == tokens.sha256(token_string))).first()

        def by_access():
            jti = tokens.jti_of(self.server.keys.token, token_string, self.server.audience)
            return session.scalars(select(OAuth2Token).where(OAuth2Token.jti == jti)).first() if jti else None

        first, second = (by_access, by_refresh) if token_type_hint == "access_token" else (by_refresh, by_access)  # noqa: S105
        return first() or second()

    def revoke_token(self, token, request):
        """What the token is decides, not the hint: a refresh token revokes its family, an access token itself."""
        now = tokens.now()
        session = _session()
        is_refresh = token.refresh_hash is not None and token.refresh_hash == tokens.sha256(request.form["token"])
        if is_refresh:
            _revoke_family(token.family_id, now)
        elif not token.access_revoked_at:
            token.access_revoked_at = now
        audit.record(session, "oauth_token_revoked", session.get(Account, token.account_id),
                     client_id=token.client_id, family=str(token.family_id),
                     kind="refresh_token" if is_refresh else "access_token")


def _authenticate_none(query_client, request):
    """Authenticate a public client by client_id, unless the request also carries HTTP Basic credentials.

    A client presenting HTTP Basic credentials is authenticating with a secret, and a failed secret
    must not fall through to client_id-only authentication.
    """
    if request.headers.get("Authorization", "").lower().startswith("basic "):
        return None
    return authenticate_none(query_client, request)


class AuthorizationServer(_AuthlibServer):
    """One instance's authorization server. `cfg.mcp_url` is every token's audience; `keys.token` signs them."""

    def __init__(self, cfg, keys):
        super().__init__()
        self.cfg = cfg
        self.keys = keys
        self.audience = cfg.mcp_url
        self.register_client_auth_method(OAuth2ClientAuthMethod.NONE, _authenticate_none)
        self.register_grant(AuthorizationCodeGrant, [S256CodeChallenge(required=True)])
        self.register_grant(RefreshTokenGrant)
        self.register_endpoint(DocKitchenRevocationEndpoint)
        self.register_token_generator("default", self._generate_bearer_token)

    # ---- the entry points the routes call

    def consent_grant(self, session: Session, params: Mapping[str, str]):
        """Validate an authorization request for the consent page; returns the grant (`grant.client`). Raises
        OAuth2Error for anything wrong with it."""
        with _bound(session):
            return self.get_consent_grant(self._request("GET", "/oauth/authorize", params))

    def authorization_response(self, session: Session, params: Mapping[str, str], account: Account | None):
        """Allow (`account`) or deny (None) an authorization request: (status, payload, headers), a 302 to the
        client's `redirect_uri` with a code or `error=access_denied`. An account that is not `active` is a deny."""
        with _bound(session):
            request = self._request("POST", "/oauth/authorize", params)
            try:
                grant = self.get_consent_grant(request)
            except OAuth2Error as error:
                return self.handle_error_response(request, error)
            user = account if account is not None and account.state == "active" else None
            response = self.create_authorization_response(request, grant_user=user, grant=grant)
            session.commit()
            return response

    def token_response(self, session: Session, form: Mapping[str, str], headers: Mapping[str, str] | None = None):
        """The token endpoint: (status, payload, headers)."""
        with _bound(session):
            response = self.create_token_response(self._request("POST", "/oauth/token", form, headers))
            session.commit()
            return response

    def revocation_response(self, session: Session, form: Mapping[str, str],
                            headers: Mapping[str, str] | None = None):
        """The revocation endpoint (RFC 7009): (status, payload, headers); 200 for a token nobody knows."""
        with _bound(session):
            response = self.create_endpoint_response("revocation",
                                                     self._request("POST", "/oauth/revoke", form, headers))
            session.commit()
            return response

    def verify_access(self, session: Session, token: str) -> Account:
        """The account behind a bearer token on this instance's MCP, checked in this order: the token is a valid
        access JWT for `cfg.mcp_url` whose row exists and names the same account (else tokens.InvalidToken); that
        account is `active` (else tokens.AccountInactive, an InvalidToken: 403, even for a revoked token, since
        disabling an account revokes its tokens, B3); the row is unrevoked and unexpired (else tokens.InvalidToken)."""
        claims = tokens.decode_access(self.keys.token, token, self.audience)
        row = session.scalars(select(OAuth2Token).where(OAuth2Token.jti == claims["jti"])
                              .execution_options(populate_existing=True)).first()
        if row is None or row.aud != self.audience or str(row.account_id) != claims["sub"]:
            raise tokens.InvalidToken("token not live")
        account = session.get(Account, row.account_id, populate_existing=True)
        if account is None:
            raise tokens.InvalidToken("account not active")
        # The account's state first (B3): disabling an account also revokes its tokens (Task 30), and its holder
        # still hears 403 "account not active" (signing in again cannot help), not 401.
        if account.state != "active":
            raise tokens.AccountInactive("account not active")
        if row.access_revoked_at or row.is_expired():
            raise tokens.InvalidToken("token not live")
        return account

    # ---- authlib's hooks

    def _request(self, method: str, path: str, data: Mapping[str, str], headers=None) -> _Request:
        return _Request(method, self.cfg.public_url.rstrip("/") + path, data, headers)

    def bearer(self, account_id, jti: str, exp: int, refresh: str | None, scope: str | None) -> dict:
        """The token answer for an access token with these claims (re-mintable: `tokens.encode_access`)."""
        token = {"token_type": "Bearer",
                 "access_token": tokens.encode_access(self.keys.token, str(account_id), self.audience, jti, exp),
                 "expires_in": max(int(exp) - tokens.now(), 0)}
        if refresh:
            token["refresh_token"] = refresh
        if scope:
            token["scope"] = scope
        return token

    def _generate_bearer_token(self, grant_type, client, user=None, scope=None, expires_in=None,  # noqa: ARG002
                               include_refresh_token=True):
        if user is None:
            raise RuntimeError(f"token generation requires a user (client_id={client.client_id})")
        refresh = tokens.new_refresh() if include_refresh_token else None
        return self.bearer(user.id, tokens.new_jti(), tokens.now() + tokens.ACCESS_TTL_S, refresh, scope)

    def authenticate_client(self, request, methods, endpoint="token"):
        """authlib's, but a client that tried HTTP Basic gets 401 (RFC 6749 5.2): only "none" is registered, so
        authlib would answer 400 for every failure."""
        try:
            return super().authenticate_client(request, methods, endpoint)
        except InvalidClientError as error:
            if request.headers.get("Authorization", "").lower().startswith("basic "):
                error.status_code = 401
            raise

    def query_client(self, client_id):
        return _session().scalars(select(OAuth2Client).where(OAuth2Client.client_id == client_id)).first()

    def save_token(self, token, request):
        claims = tokens.decode_access(self.keys.token, token["access_token"], self.audience)
        parent = request.refresh_token if isinstance(request.refresh_token, OAuth2Token) else None
        code = request.authorization_code if parent is None else None
        issued_at = claims["exp"] - tokens.ACCESS_TTL_S
        item = OAuth2Token(
            id=uuid.uuid4(), client_id=request.client.client_id, account_id=request.user.id,
            family_id=parent.family_id if parent else uuid.uuid4(), parent_id=parent.id if parent else None,
            code_hash=code.code if code is not None else None, scope=token.get("scope") or "", aud=self.audience,
            jti=claims["jti"], issued_at=issued_at, expires_in=tokens.ACCESS_TTL_S,
            refresh_hash=tokens.sha256(token["refresh_token"]) if token.get("refresh_token") else None,
            family_issued_at=parent.family_issued_at if parent else issued_at)
        session = _session()
        session.add(item)
        if parent is None:      # a code exchange: the client is used from now on, whatever becomes of its tokens
            session.execute(update(OAuth2Client).where(OAuth2Client.client_id == item.client_id,
                                                       OAuth2Client.first_token_at.is_(None))
                            .values(first_token_at=issued_at))
        session.flush()
        audit.record(session, "oauth_token_refreshed" if parent else "oauth_token_issued", request.user,
                     client_id=item.client_id, family=str(item.family_id))

    def create_oauth2_request(self, request):
        return request if isinstance(request, OAuth2Request) else None

    def create_json_request(self, request):
        return request if isinstance(request, JsonRequest) else None

    def handle_response(self, status_code, payload, headers):
        return status_code, payload, headers

    def send_signal(self, name, *args, **kwargs):
        pass
