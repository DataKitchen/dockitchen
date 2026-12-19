# Ported from dataops-testgen testgen/common/models/oauth.py (Apache-2.0, DataKitchen, Inc.)
"""OAuth clients, authorization codes and tokens (`dbupgrade/0003_oauth.sql`).

Only public clients exist (`token_endpoint_auth_method` "none"): Claude Code registers one per sign-in. A code is
stored as its SHA-256 (`code_hash`); a token row stores its access token's `jti` and the SHA-256 of its refresh
token, never either token. Rows form families: the code exchange starts one (`family_id`, `family_issued_at`), each
refresh adds a row whose `parent_id` is the row it rotated from and marks that row `rotated_at`.
"""
from __future__ import annotations

import enum
import uuid

from authlib.integrations.sqla_oauth2 import OAuth2AuthorizationCodeMixin, OAuth2ClientMixin
from sqlalchemy import BigInteger, Column, ForeignKey, Integer, String, Text, Uuid

from dockitchen.server.db import Base
from dockitchen.server.oauth import tokens


CODE_TTL_S = 300        # an authorization code is good for five minutes


class OAuth2ClientAuthMethod(enum.StrEnum):
    """How a client authenticates at the token and revocation endpoints. Only public clients: no secret."""

    NONE = "none"


class OAuth2Client(Base, OAuth2ClientMixin):
    __tablename__ = "oauth_client"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    client_id = Column(String(48), unique=True, nullable=False)
    client_secret = Column(String(120))
    client_id_issued_at = Column(BigInteger, nullable=False, default=0)
    client_secret_expires_at = Column(BigInteger, nullable=False, default=0)
    first_token_at = Column(BigInteger)        # the first code exchange; NULL: never used (0004)

    def check_client_secret(self, client_secret: str) -> bool:
        return False        # no client holds a secret

    def check_endpoint_auth_method(self, method: str, endpoint: str) -> bool:  # noqa: ARG002
        """Only "none", and only for a client registered with it, at every endpoint."""
        return method == OAuth2ClientAuthMethod.NONE and self.token_endpoint_auth_method == method

    def get_allowed_scope(self, scope: str) -> str:
        """The scope as requested: no endpoint grants or limits access by scope."""
        return scope or ""


class OAuth2AuthorizationCode(Base, OAuth2AuthorizationCodeMixin):
    """The mixin's `code` attribute holds the code's SHA-256 (column `code_hash`)."""

    __tablename__ = "oauth_code"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    code = Column("code_hash", Text, unique=True, nullable=False)
    client_id = Column(String(48), ForeignKey("oauth_client.client_id", ondelete="CASCADE"), nullable=False)
    account_id = Column(Uuid, ForeignKey("account.id", ondelete="CASCADE"), nullable=False)
    auth_time = Column(BigInteger, nullable=False, default=lambda: tokens.now())
    resource = Column(Text)

    def is_expired(self) -> bool:
        return self.auth_time + CODE_TTL_S < tokens.now()


class OAuth2Token(Base):
    """One access token (by `jti`) and, for the authorization-code and refresh grants, one refresh token (by hash).
    authlib's token interface: `check_client`, `get_scope`, `get_expires_in`, `is_expired`, `is_revoked`."""

    __tablename__ = "oauth_token"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    client_id = Column(String(48), ForeignKey("oauth_client.client_id", ondelete="CASCADE"))    # NULL: a PAT (0005)
    account_id = Column(Uuid, ForeignKey("account.id", ondelete="CASCADE"), nullable=False)
    family_id = Column(Uuid, nullable=False)
    parent_id = Column(Uuid, ForeignKey("oauth_token.id", ondelete="SET NULL"))
    code_hash = Column(Text)
    scope = Column(Text, nullable=False, default="")
    aud = Column(Text, nullable=False)
    jti = Column(Text, unique=True, nullable=False)
    issued_at = Column(BigInteger, nullable=False)
    expires_in = Column(Integer, nullable=False)
    access_revoked_at = Column(BigInteger, nullable=False, default=0)
    refresh_hash = Column(Text, unique=True)
    family_issued_at = Column(BigInteger, nullable=False)
    rotated_at = Column(BigInteger)
    refresh_revoked_at = Column(BigInteger, nullable=False, default=0)
    # Personal access tokens (`pat.py`, 0005): kind "pat" rows carry a name and the SHA-256 of the whole token.
    kind = Column(Text, nullable=False, default="oauth")
    name = Column(Text)
    token_hash = Column(Text, unique=True)
    last_used = Column(BigInteger)
    revoked_by = Column(Text)
    warned_at = Column(BigInteger)
    audited_at = Column(BigInteger)     # epoch seconds of the last `token_used` audit row (audit.token_used)

    def check_client(self, client) -> bool:
        return self.client_id == client.get_client_id()

    def get_scope(self) -> str:
        return self.scope or ""

    def get_expires_in(self) -> int:
        return self.expires_in

    @property
    def access_exp(self) -> int:
        return self.issued_at + self.expires_in

    def is_expired(self) -> bool:
        return self.access_exp <= tokens.now()

    def is_revoked(self) -> bool:
        return bool(self.access_revoked_at)

    def refresh_family_expired(self) -> bool:
        """A family lives `REFRESH_TTL_S` from its first token: rotating does not extend it."""
        return self.family_issued_at + tokens.REFRESH_TTL_S <= tokens.now()

    def is_refresh_token_active(self) -> bool:
        """Usable for a refresh: has a refresh token, never rotated, not revoked, family not expired."""
        return (self.refresh_hash is not None and self.rotated_at is None and not self.refresh_revoked_at
                and not self.refresh_family_expired())
