# Ported from dataops-testgen testgen/api/oauth/server.py (Apache-2.0, DataKitchen, Inc.)
"""OAuth 2.1 authorization server on authlib: authorization code + PKCE (S256 only), refresh with rotation,
RFC 7009 revocation."""
from __future__ import annotations

import logging
import secrets
import time
from typing import ClassVar

import jwt
from authlib.oauth2.rfc6749 import AuthorizationServer, JsonRequest, OAuth2Request, grants
from authlib.oauth2.rfc6749.authenticate_client import authenticate_none
from authlib.oauth2.rfc6749.errors import InvalidRequestError
from authlib.oauth2.rfc7009 import RevocationEndpoint
from authlib.oauth2.rfc7636 import CodeChallenge
from sqlalchemy import and_, case, or_, select, update

from dockitchen.spike import config
from dockitchen.spike.auth import create_access_token
from dockitchen.spike.db import get_current_session
from dockitchen.spike.models import Account, OAuth2AuthorizationCode, OAuth2Client, OAuth2ClientAuthMethod, OAuth2Token

LOG = logging.getLogger("dockitchen.spike")

CLIENT_AUTH_METHODS = [m.value for m in OAuth2ClientAuthMethod]
REFRESH_REUSE_GRACE_SECONDS = 60


class S256CodeChallenge(CodeChallenge):
    DEFAULT_CODE_CHALLENGE_METHOD = "S256"
    SUPPORTED_CODE_CHALLENGE_METHOD: ClassVar[list[str]] = ["S256"]

    def validate_code_challenge(self, grant, redirect_uri):
        data = grant.request.payload.data
        if not data.get("code_challenge"):
            raise InvalidRequestError("Missing 'code_challenge'")
        method = data.get("code_challenge_method")
        if method is not None and method not in self.SUPPORTED_CODE_CHALLENGE_METHOD:
            raise InvalidRequestError("Unsupported 'code_challenge_method'")
        super().validate_code_challenge(grant, redirect_uri)


class AuthorizationCodeGrant(grants.AuthorizationCodeGrant):
    TOKEN_ENDPOINT_AUTH_METHODS: ClassVar[list[str]] = CLIENT_AUTH_METHODS

    def save_authorization_code(self, code, request):
        item = OAuth2AuthorizationCode(
            code=code, client_id=request.client.client_id, redirect_uri=request.redirect_uri, scope=request.scope,
            user_id=request.user.id, code_challenge=request.payload.data.get("code_challenge"),
            code_challenge_method=request.payload.data.get("code_challenge_method"),
            resource=request.payload.data.get("resource") or None)
        get_current_session().add(item)
        return item

    def query_authorization_code(self, code, client):
        item = get_current_session().scalars(select(OAuth2AuthorizationCode).where(
            OAuth2AuthorizationCode.code == code, OAuth2AuthorizationCode.client_id == client.client_id)).first()
        if item and not item.is_expired():
            return item
        return None

    def delete_authorization_code(self, authorization_code):
        get_current_session().delete(authorization_code)

    def authenticate_user(self, authorization_code):
        return get_current_session().get(Account, authorization_code.user_id)


class RefreshTokenGrant(grants.RefreshTokenGrant):
    TOKEN_ENDPOINT_AUTH_METHODS: ClassVar[list[str]] = CLIENT_AUTH_METHODS

    def issue_token(self, user, refresh_token):
        scope = self.request.payload.scope or refresh_token.get_scope()
        return self.generate_token(user=user, scope=scope, include_refresh_token=True)

    def authenticate_refresh_token(self, refresh_token):
        item = get_current_session().scalars(select(OAuth2Token).where(OAuth2Token.refresh_token == refresh_token)).first()
        if not item:
            return None
        if item.is_refresh_token_active():
            return item
        if item.refresh_token_revoked_at and item.check_client(self.request.client):
            if item.refresh_token_revoked_at < int(time.time()) - REFRESH_REUSE_GRACE_SECONDS:
                _revoke_chain(item)
        return None

    def authenticate_user(self, credential):
        return get_current_session().get(Account, credential.user_id)

    def revoke_old_credential(self, credential):
        credential.refresh_token_revoked_at = int(time.time())


def _chain_of(credential: OAuth2Token):
    return and_(OAuth2Token.client_id == credential.client_id, OAuth2Token.user_id == credential.user_id,
                OAuth2Token.refresh_chain_issued_at == credential.refresh_chain_issued_at)


def _revoke_chain(credential: OAuth2Token) -> int:
    now = int(time.time())
    access_live = and_(OAuth2Token.access_token_revoked_at == 0, OAuth2Token.issued_at + OAuth2Token.expires_in > now)
    result = get_current_session().execute(
        update(OAuth2Token)
        .where(_chain_of(credential), or_(access_live, OAuth2Token.refresh_token_revoked_at == 0))
        .values(access_token_revoked_at=case((access_live, now), else_=OAuth2Token.access_token_revoked_at),
                refresh_token_revoked_at=case((OAuth2Token.refresh_token_revoked_at == 0, now),
                                              else_=OAuth2Token.refresh_token_revoked_at)))
    return result.rowcount


class SpikeRevocationEndpoint(RevocationEndpoint):
    CLIENT_AUTH_METHODS: ClassVar[list[str]] = CLIENT_AUTH_METHODS

    def query_token(self, token_string, token_type_hint):
        session = get_current_session()
        by_access = select(OAuth2Token).where(OAuth2Token.access_token == token_string)
        by_refresh = select(OAuth2Token).where(OAuth2Token.refresh_token == token_string)
        if token_type_hint == "access_token":  # noqa: S105
            return session.scalars(by_access).first()
        if token_type_hint == "refresh_token":  # noqa: S105
            return session.scalars(by_refresh).first()
        return session.scalars(by_access).first() or session.scalars(by_refresh).first()

    def revoke_token(self, token, request):
        now = int(time.time())
        token.access_token_revoked_at = now
        if request.form.get("token_type_hint") != "access_token":
            token.refresh_token_revoked_at = now
            _revoke_chain(token)


class SpikeAuthorizationServer(AuthorizationServer):
    def query_client(self, client_id):
        return get_current_session().scalars(select(OAuth2Client).where(OAuth2Client.client_id == client_id)).first()

    def save_token(self, token, request):
        jti = jwt.decode(token["access_token"], options={"verify_signature": False})["jti"]
        item = OAuth2Token(client_id=request.client.client_id, user_id=request.user.id if request.user else None,
                           jti=jti, **token)
        if token.get("refresh_token") and isinstance(request.refresh_token, OAuth2Token):
            item.refresh_token_chain_issued_at = request.refresh_token.refresh_chain_issued_at
        get_current_session().add(item)

    def create_oauth2_request(self, request):
        return request if isinstance(request, OAuth2Request) else None

    def create_json_request(self, request):
        return request if isinstance(request, JsonRequest) else None

    def handle_response(self, status_code, payload, headers):
        return status_code, payload, headers

    def send_signal(self, name, *args, **kwargs):
        pass


def _authenticate_none(query_client, request):
    if request.headers.get("Authorization", "").lower().startswith("basic "):
        return None
    return authenticate_none(query_client, request)


def _generate_bearer_token(grant_type, client, user=None, scope=None, expires_in=None,  # noqa: ARG001
                           include_refresh_token=True):
    if user is None:
        raise RuntimeError(f"token generation requires a user (client_id={client.client_id})")
    access_token, _ = create_access_token(user.username)
    token = {"token_type": "Bearer", "access_token": access_token,
             "expires_in": expires_in or config.ACCESS_TOKEN_EXPIRES_IN}
    if include_refresh_token:
        token["refresh_token"] = secrets.token_urlsafe(48)
    if scope:
        token["scope"] = scope
    return token


def create_authorization_server() -> SpikeAuthorizationServer:
    server = SpikeAuthorizationServer()
    server.register_client_auth_method(OAuth2ClientAuthMethod.NONE, _authenticate_none)
    server.register_grant(AuthorizationCodeGrant, [S256CodeChallenge(required=True)])
    server.register_grant(RefreshTokenGrant)
    server.register_endpoint(SpikeRevocationEndpoint)
    server.register_token_generator("default", _generate_bearer_token)
    return server
