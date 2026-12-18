# Ported from dataops-testgen testgen/common/models/__init__.py (Apache-2.0, DataKitchen, Inc.)
"""ORM classes for the base schema (`dbupgrade/0001_base.sql`). Later tables add their class with their migration."""
from __future__ import annotations

import datetime as dt
import enum
import uuid
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, Integer, Numeric, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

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
