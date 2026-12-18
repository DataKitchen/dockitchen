# Ported from dataops-testgen testgen/common/auth.py (Apache-2.0, DataKitchen, Inc.)
"""Access-token and sign-in JWTs (HS256, PyJWT), passwords (bcrypt), and the token check behind every MCP call."""
from __future__ import annotations

import secrets
import time
from datetime import UTC, datetime, timedelta

import bcrypt
import jwt
from sqlalchemy import select

from dockitchen.spike import config
from dockitchen.spike.models import Account, OAuth2Token

SIGNIN_AUD = f"{config.BASE_URL}/oauth"


class AuthError(Exception):
    """Token authentication failed."""


def _encode(payload: dict) -> str:
    return jwt.encode(payload, config.token_key(), algorithm="HS256")


def create_access_token(username: str, expiry_seconds: int = config.ACCESS_TOKEN_EXPIRES_IN) -> tuple[str, str]:
    """An access token for the MCP: `aud` is this server's /mcp URL, `typ` access. Returns (token, jti)."""
    jti = secrets.token_hex(16)
    now = datetime.now(UTC)
    token = _encode({"sub": username, "aud": config.MCP_URL, "iss": config.BASE_URL, "typ": "access", "jti": jti,
                     "iat": int(now.timestamp()), "exp": int((now + timedelta(seconds=expiry_seconds)).timestamp())})
    return token, jti


def create_signin_token(username: str) -> str:
    """The sign-in cookie: a JWT whose audience and type are not the MCP's, so it cannot be used as a bearer."""
    now = datetime.now(UTC)
    return _encode({"sub": username, "aud": SIGNIN_AUD, "typ": "signin",
                    "exp": int((now + timedelta(seconds=config.SIGNIN_EXPIRES_IN)).timestamp())})


def decode(token: str, audience: str, typ: str) -> dict:
    try:
        payload = jwt.decode(token, config.token_key(), algorithms=["HS256"], audience=audience,
                             options={"require": ["exp", "aud", "sub"]})
    except jwt.InvalidTokenError as e:
        raise AuthError(f"invalid token: {e}") from e
    if payload.get("typ") != typ:
        raise AuthError("wrong token type")
    return payload


def authorize_access_token(token: str, session) -> tuple[Account, OAuth2Token, dict]:
    """The checks on every MCP call: a valid access JWT for this /mcp, whose row (by jti) exists, is not revoked and
    has not expired, for an account that exists."""
    payload = decode(token, config.MCP_URL, "access")
    row = session.scalars(select(OAuth2Token).where(OAuth2Token.jti == payload.get("jti"))).first()
    if row is None:
        raise AuthError("no such token")
    if row.access_token_revoked_at:
        raise AuthError("token revoked")
    if row.issued_at + row.expires_in < time.time():
        raise AuthError("token expired")
    account = session.get(Account, row.user_id) if row.user_id else None
    if account is None or account.username.lower() != str(payload["sub"]).lower():
        raise AuthError("no such account")
    return account, row, payload


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode(), hashed.encode())
