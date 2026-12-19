# Ported from dataops-testgen testgen/common/auth.py (Apache-2.0, DataKitchen, Inc.)
"""Access tokens (HS256 JWTs under the instance's `keys/token.key`), the hashes tokens are stored as, and the
successor pair a refresh token rotates to.

An access token's claims are exactly `sub` (the account id), `aud` (the instance's `/mcp` URL), `typ="access"`,
`jti` and `exp`. With no `iat`, the token is a pure function of those five values and the key, so the refresh
grant's reuse grace can re-mint the very same token from what its row stores (`encode_access`).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time

import jwt

ACCESS_TTL_S = 3600
REFRESH_TTL_S = 30 * 86400
REUSE_GRACE_S = 60

ALGORITHM = "HS256"
TYP = "access"


class InvalidToken(Exception):
    """Not an access token this instance issued for this audience, or no longer valid."""


class AccountInactive(InvalidToken):
    """A live access token whose account is no longer `active` (pending or disabled): the MCP answers 403, not 401,
    since signing in again cannot help."""


def now() -> int:
    """Epoch seconds. Every OAuth time goes through here, so tests can move the clock."""
    return int(time.time())


def sha256(s: str) -> str:
    """Hex SHA-256 of `s`: what a code or refresh token is stored as."""
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def new_jti() -> str:
    return secrets.token_hex(16)


def new_refresh() -> str:
    return secrets.token_urlsafe(32)


def encode_access(key: bytes, sub: str, audience: str, jti: str, exp: int) -> str:
    """The access JWT for these claims. Deterministic: the same arguments give the same token."""
    return jwt.encode({"sub": str(sub), "aud": audience, "typ": TYP, "jti": jti, "exp": int(exp)}, key,
                      algorithm=ALGORITHM)


def mint_access(key: bytes, account_id, audience: str) -> tuple[str, str, int]:
    """A fresh access token for `account_id` on `audience`; returns (token, jti, exp)."""
    jti = new_jti()
    exp = now() + ACCESS_TTL_S
    return encode_access(key, str(account_id), audience, jti, exp), jti, exp


def decode_access(key: bytes, token: str, audience: str) -> dict:
    """The claims of a valid access token for `audience`. Raises InvalidToken for anything else: another key,
    another audience, another type, another algorithm (only HS256), a missing claim, or an expired token."""
    if not isinstance(token, str) or not token:
        raise InvalidToken("no token")
    try:
        claims = jwt.decode(token, key, algorithms=[ALGORITHM], audience=audience,
                            options={"require": ["sub", "aud", "jti", "exp"]})
    except jwt.InvalidTokenError as e:
        raise InvalidToken(f"invalid token: {type(e).__name__}") from None
    if claims.get("typ") != TYP or not isinstance(claims.get("jti"), str) or not isinstance(claims.get("sub"), str):
        raise InvalidToken("not an access token")
    return claims


def jti_of(key: bytes, token: str, audience: str) -> str | None:
    """The `jti` of a token this key signed for `audience`, expired or not (revocation needs no live token).
    None for anything else."""
    try:
        claims = jwt.decode(token, key, algorithms=[ALGORITHM], audience=audience,
                            options={"require": ["jti"], "verify_exp": False})
    except (jwt.InvalidTokenError, TypeError):
        return None
    jti = claims.get("jti")
    return jti if claims.get("typ") == TYP and isinstance(jti, str) else None


def _mac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def successor(key: bytes, refresh: str) -> tuple[str, str]:
    """The pair `refresh` rotates to: (refresh', jti'), with refresh' = urlsafe_b64(HMAC-SHA256(key, refresh)) and
    jti' = HMAC-SHA256(key, refresh + ":access")[:32] in hex. Derived, so the reuse grace needs no plain-text copy."""
    nxt = base64.urlsafe_b64encode(_mac(key, refresh)).rstrip(b"=").decode("ascii")
    jti = _mac(key, refresh + ":access").hex()[:32]
    return nxt, jti
