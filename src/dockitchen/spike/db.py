# Ported from dataops-testgen testgen/common/standalone_postgres.py and testgen/common/models/__init__.py (Apache-2.0, DataKitchen, Inc.)
"""Embedded PostgreSQL (pixeltable-pgserver) and the session-per-request pattern."""
from __future__ import annotations

import contextlib
import contextvars
import functools
import logging
from pathlib import Path

import anyio
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.orm import Session as SASession

LOG = logging.getLogger("dockitchen.spike")

POOL_SIZE = 5
POOL_MAX_OVERFLOW = 10
NEW_INSTALL_POSTGRES_VERSION = 16

_server = None
engine = None
Session: sessionmaker | None = None
_context_session: contextvars.ContextVar[SASession | None] = contextvars.ContextVar("context_session", default=None)


class Base(DeclarativeBase):
    __allow_unmapped__ = True


def start_server(data_dir: Path) -> str:
    """Start (or reuse) the embedded postmaster on `data_dir`; build the engine. Returns the URI."""
    global _server, engine, Session
    import pixeltable_pgserver as pgserver

    data_dir.mkdir(parents=True, exist_ok=True)
    existing = pgserver.pgdata_version(data_dir)
    version = existing if existing is not None else NEW_INSTALL_POSTGRES_VERSION
    LOG.info("starting embedded PostgreSQL (data: %s, pg%s)", data_dir, version)
    _server = pgserver.get_server(data_dir, postgres_version=version)
    uri = _server.get_uri()
    engine = create_engine(uri, pool_size=POOL_SIZE, max_overflow=POOL_MAX_OVERFLOW,
                           connect_args={"options": "-c TimeZone=UTC"})
    Session = sessionmaker(engine, expire_on_commit=False)
    return uri


def stop_server() -> None:
    global _server
    if _server is not None:
        _server.cleanup()
        _server = None


def postmaster_pid() -> int | None:
    return _server.get_postmaster_info().pid if _server is not None else None


@functools.cache
def session_limiter() -> anyio.CapacityLimiter:
    return anyio.CapacityLimiter(POOL_SIZE + POOL_MAX_OVERFLOW)


@contextlib.contextmanager
def bound_session(session: SASession | None):
    token = _context_session.set(session)
    try:
        yield session
    finally:
        _context_session.reset(token)


def get_current_session() -> SASession:
    session = _context_session.get()
    if session is None:
        raise RuntimeError("no database session bound")
    return session


@contextlib.contextmanager
def database_session():
    """A session that commits on a clean exit and rolls back on an exception (outside a request)."""
    existing = _context_session.get()
    if existing is not None:
        yield existing
        return
    with Session() as session, bound_session(session):
        try:
            yield session
        except Exception:
            session.rollback()
            raise
        else:
            session.commit()


async def db_session():
    """FastAPI dependency: one session per request, commit on success, roll back on error."""
    async with session_limiter():
        session = Session()
        try:
            with bound_session(session):
                yield session
            await anyio.to_thread.run_sync(session.commit)
        except Exception:
            await anyio.to_thread.run_sync(session.rollback)
            raise
        finally:
            await anyio.to_thread.run_sync(session.close)
