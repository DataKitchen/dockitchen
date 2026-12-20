"""Numbered database upgrades: `dbupgrade/NNNN_name.sql`, applied in order, each in its own transaction."""
from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import Engine, text

SCRIPTS = Path(__file__).parent / "dbupgrade"
_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


def _scripts(directory: Path) -> list[tuple[int, Path]]:
    found = []
    for path in sorted(directory.iterdir()):
        match = _NAME.match(path.name)
        if match:
            found.append((int(match.group(1)), path))
    revisions = [r for r, _ in found]
    if len(set(revisions)) != len(revisions):
        raise ValueError(f"duplicate revision number in {directory}")
    return found


def latest_revision(scripts: Path = SCRIPTS) -> int:
    """The newest revision this dockitchen knows: its last upgrade script's number (0 with none)."""
    return max((n for n, _ in _scripts(scripts)), default=0)


def current_revision(engine: Engine) -> int:
    with engine.connect() as conn:
        if conn.execute(text("SELECT to_regclass('schema_revision')")).scalar() is None:
            return 0
        return conn.execute(text("SELECT coalesce(max(revision), 0) FROM schema_revision")).scalar_one()


def upgrade(engine: Engine, scripts: Path = SCRIPTS) -> int:
    """Apply every script newer than the recorded revision; return the new revision.

    A script that fails rolls back only itself: earlier scripts stay applied and the recorded revision is the last good one.
    """
    revision = current_revision(engine)
    for number, path in _scripts(scripts):
        if number <= revision:
            continue
        with engine.begin() as conn:
            raw = conn.connection
            with raw.cursor() as cur:
                cur.execute(path.read_text())
            conn.execute(text("DELETE FROM schema_revision"))
            conn.execute(text("INSERT INTO schema_revision (revision) VALUES (:r)"), {"r": number})
        revision = number
    return revision
