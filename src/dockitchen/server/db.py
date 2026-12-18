# Ported from dataops-testgen testgen/common/models/__init__.py (Apache-2.0, DataKitchen, Inc.)
"""SQLAlchemy engine and session helpers for the server's database."""
from __future__ import annotations

import contextlib
import platform
from typing import ContextManager, Iterator

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

POOL_SIZE = 5
POOL_MAX_OVERFLOW = 10

_engine: Engine | None = None
_sessionmaker: sessionmaker | None = None


class Base(DeclarativeBase):
    pass


def init_engine(uri: str) -> Engine:
    """Create the process-wide engine for `uri` (replacing and disposing any earlier one)."""
    global _engine, _sessionmaker
    if _engine is not None:
        _engine.dispose()
    _engine = create_engine(
        uri,
        echo=False,
        pool_size=POOL_SIZE,
        max_overflow=POOL_MAX_OVERFLOW,
        pool_pre_ping=True,
        # TimeZone=UTC so timestamps never shift with the host's zone.
        connect_args={"application_name": platform.node() or "dockitchen", "options": "-c TimeZone=UTC"},
    )
    _sessionmaker = sessionmaker(_engine, expire_on_commit=False)
    return _engine


def _require() -> sessionmaker:
    if _sessionmaker is None:
        raise RuntimeError("database engine is not initialised; call db.init_engine(uri) first")
    return _sessionmaker


@contextlib.contextmanager
def _session() -> Iterator[Session]:
    sess = _require()()
    try:
        yield sess
        sess.commit()
    except BaseException:
        sess.rollback()
        raise
    finally:
        sess.close()


def session() -> ContextManager[Session]:
    """A session that commits on clean exit and rolls back on any exception."""
    return _session()


def db_session() -> Iterator[Session]:
    """FastAPI dependency form of `session()`."""
    with _session() as sess:
        yield sess
