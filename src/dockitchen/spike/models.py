# Ported from dataops-testgen testgen/common/models/oauth.py (Apache-2.0, DataKitchen, Inc.)
"""OAuth clients, authorization codes and tokens (authlib's SQLAlchemy mixins), and the account table."""
from __future__ import annotations

import time
from enum import StrEnum

from authlib.integrations.sqla_oauth2 import OAuth2AuthorizationCodeMixin, OAuth2ClientMixin, OAuth2TokenMixin
from sqlalchemy import Column, ForeignKey, Integer, String, func, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.hybrid import hybrid_property

from dockitchen.spike import config
from dockitchen.spike.db import Base, get_current_session


class Account(Base):
    __tablename__ = "accounts"

    id = Column(postgresql.UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    username = Column(String(100), unique=True, nullable=False)
    password = Column(String(100), nullable=False)

    @classmethod
    def get(cls, username: str) -> Account | None:
        return get_current_session().scalars(
            select(cls).where(func.lower(cls.username) == func.lower(username))).first()


class OAuth2ClientAuthMethod(StrEnum):
    """Only public clients register (token_endpoint_auth_method none)."""

    NONE = "none"


class OAuth2Client(Base, OAuth2ClientMixin):
    __tablename__ = "oauth2_clients"

    id = Column(postgresql.UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    client_secret = Column(String(120))

    def check_client_secret(self, client_secret: str) -> bool:
        return False

    def check_endpoint_auth_method(self, method: str, endpoint: str) -> bool:  # noqa: ARG002
        return self.token_endpoint_auth_method == method

    def get_allowed_scope(self, scope: str) -> str:
        return scope or ""


class OAuth2AuthorizationCode(Base, OAuth2AuthorizationCodeMixin):
    __tablename__ = "oauth2_authorization_codes"

    id = Column(postgresql.UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    user_id = Column(postgresql.UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    resource = Column(String(255))   # the RFC 8707 resource the client asked for


class OAuth2Token(Base, OAuth2TokenMixin):
    __tablename__ = "oauth2_tokens"

    id = Column(postgresql.UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    user_id = Column(postgresql.UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="CASCADE"), nullable=True)
    access_token = Column(String(2048), unique=True, nullable=False)
    refresh_token = Column(String(255), index=True)
    jti = Column(String(64), unique=True, index=True)
    refresh_token_chain_issued_at = Column(Integer, nullable=True)

    @hybrid_property
    def refresh_chain_issued_at(self) -> int:
        return self.refresh_token_chain_issued_at or self.issued_at

    @refresh_chain_issued_at.expression  # type: ignore[no-redef]
    def refresh_chain_issued_at(cls):
        return func.coalesce(cls.refresh_token_chain_issued_at, cls.issued_at)

    def is_refresh_token_active(self) -> bool:
        if self.refresh_token_revoked_at:
            return False
        return self.refresh_chain_issued_at + config.REFRESH_TOKEN_EXPIRES_IN >= time.time()
