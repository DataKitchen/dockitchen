"""The workspace's content folders: templates, personas and destinations.

    content_dir(kind)  $WRITER_DOCS/<kind> when $WRITER_DOCS is set (a test sandbox; it wins over the workspace keys),
                       else the workspace's `<kind>:` key, else <workspace root>/<kind>.

Every reader of a content folder goes through here, so a workspace may keep them anywhere it names. The imports stay
inside the functions: the plugin host imports engine modules bare, without the dockitchen package.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

Kind = Literal["templates", "personas", "destinations"]
KINDS: tuple[str, ...] = ("templates", "personas", "destinations")


def _check(kind: str) -> None:
    if kind not in KINDS:
        raise ValueError(f"unknown content folder {kind!r}; one of {', '.join(KINDS)}")


def workspace_dir(kind: Kind) -> Path:
    """The workspace's own folder for `kind`, ignoring $WRITER_DOCS: the `<kind>:` key, else <root>/<kind>."""
    _check(kind)
    from dockitchen.workspace import settings
    s = settings()
    return getattr(s, kind) or s.root / kind


def content_dir(kind: Kind) -> Path:
    """The folder holding `kind`: $WRITER_DOCS/<kind> when $WRITER_DOCS is set, else the workspace's folder."""
    _check(kind)
    env = os.environ.get("WRITER_DOCS")
    if env:
        return Path(env) / kind
    return workspace_dir(kind)
