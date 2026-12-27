"""ORM classes for the base schema (`dbupgrade/0001_base.sql`) and later tables, each added with its migration:
`WebSession` (`0002_sessions.sql`), `AuditRecord` (`0006_audit.sql`). `Account.username`, `join_reason` and
`requested_at` come with `0007_join.sql`; `totp_last_step` with `0008_totp.sql`; `must_change_password` and
`google_sub` with `0009_password_reset.sql`; `DrainMark` with `0010_drain.sql`; `welcome_dismissed` with
`0011_welcome.sql`; `voice` (the person's favorite voice) with `0012_voice.sql`."""
from __future__ import annotations

import datetime as dt
import enum
import uuid
from decimal import Decimal

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, Numeric, Text, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from dockitchen.server.db import Base


class JobStatus(enum.StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    LOST = "lost"
    PAUSED = "paused"


_TS = DateTime(timezone=True)


class Account(Base):
    __tablename__ = "account"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[str] = mapped_column(Text, unique=True)
    email: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text, default="")
    method: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text, default="user")
    state: Mapped[str] = mapped_column(Text, default="pending")
    password_hash: Mapped[str | None] = mapped_column(Text)
    totp_secret: Mapped[str | None] = mapped_column(Text)
    created: Mapped[dt.datetime] = mapped_column(_TS, server_default=func.now())
    approved_by: Mapped[str | None] = mapped_column(Text)
    last_sign_in: Mapped[dt.datetime | None] = mapped_column(_TS)
    username: Mapped[str | None] = mapped_column(Text, unique=True)
    join_reason: Mapped[str | None] = mapped_column(Text)
    requested_at: Mapped[dt.datetime | None] = mapped_column(_TS)
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    google_sub: Mapped[str | None] = mapped_column(Text, unique=True)
    welcome_dismissed: Mapped[bool] = mapped_column(Boolean, default=False)
    voice: Mapped[str | None] = mapped_column(Text)
    slack_id: Mapped[str | None] = mapped_column(Text)     # a Slack member ID, so a review request tags them (0.7)


class Job(Base):
    __tablename__ = "job"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    tool: Mapped[str] = mapped_column(Text)
    doc: Mapped[str | None] = mapped_column(Text)
    requester_id: Mapped[str | None] = mapped_column(Text)
    via: Mapped[str] = mapped_column(Text, default="app")
    backend: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default=JobStatus.QUEUED.value)
    estimate_calls: Mapped[int | None] = mapped_column(Integer)
    created: Mapped[dt.datetime] = mapped_column(_TS, server_default=func.now())
    claimed: Mapped[dt.datetime | None] = mapped_column(_TS)
    started: Mapped[dt.datetime | None] = mapped_column(_TS)
    finished: Mapped[dt.datetime | None] = mapped_column(_TS)
    pid: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    made_commit: Mapped[bool] = mapped_column(Boolean, default=False)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric)
    resets_at: Mapped[dt.datetime | None] = mapped_column(_TS)
    reported: Mapped[bool] = mapped_column(Boolean, default=False)


class BackendPause(Base):
    __tablename__ = "backend_pause"

    backend: Mapped[str] = mapped_column(Text, primary_key=True)
    until: Mapped[dt.datetime] = mapped_column(_TS)
    reason: Mapped[str | None] = mapped_column(Text)


class DrainMark(Base):
    """The drain mark (`0010_drain.sql`): at most one row, present while the instance is draining for an upgrade."""
    __tablename__ = "drain_mark"

    id: Mapped[bool] = mapped_column(Boolean, primary_key=True, default=True)
    since: Mapped[dt.datetime] = mapped_column(_TS, server_default=func.now())


class WebSession(Base):
    """A browser session (`0002_sessions.sql`). The row holds SHA-256 of the session id, never the id itself; the
    cookie carries the id signed with the instance's session key."""
    __tablename__ = "web_session"

    id_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("account.id", ondelete="CASCADE"))
    created: Mapped[dt.datetime] = mapped_column(_TS)
    last_seen: Mapped[dt.datetime] = mapped_column(_TS)
    expires: Mapped[dt.datetime] = mapped_column(_TS)
    revoked: Mapped[dt.datetime | None] = mapped_column(_TS)
    account: Mapped[Account] = relationship(lazy="joined")


class AuditRecord(Base):
    """One audit row (`0006_audit.sql`). `account_id` has no foreign key: the trail outlives the account. `fields`
    holds what `audit.record` kept of the caller's keyword arguments (never a secret, see `audit.clean`)."""
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[dt.datetime] = mapped_column(_TS, server_default=func.now())
    action: Mapped[str] = mapped_column(Text)
    account_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    user_id: Mapped[str | None] = mapped_column(Text)
    fields: Mapped[dict] = mapped_column(JSONB, default=dict)
