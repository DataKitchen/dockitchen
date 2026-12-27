"""Content packs: reviewers, voices and templates others made, as Markdown and YAML that never runs.

    names.py     `<pack>:<path>` names, and how they map to snapshot paths
    manifest.py  dockitchen.pack.yaml (`format: 1`) and its schema, pack.schema.json
    check.py     the allowlist: file types, paths, keys, limits; what `dockitchen pack check` runs
    fetch.py     safe fetch: a repo at a ref as plain files into a cache keyed by commit, never checked out
    lock.py      packs.lock: each pack's source, tag, commit, who approved it and when; a commit per change
    snapshot.py  the pack files a document used, copied into its recipe/packs/ so a replay never needs the pack

This module holds what the rest of DocKitchen calls: `file(kind, ref)` (where a pack name's file is: the document's
snapshot while one is being read, else the installed pack), `install` / `remove` / `preview` (what `pack add`,
`update` and `remove` call) and `users` (the documents that used a pack). A workspace may use many packs; a pack's
contents are reached only by its prefix, so built-in and workspace names are unchanged and always win.
"""
from __future__ import annotations

import contextlib
import contextvars
from pathlib import Path


class PackError(Exception):
    """A pack can't be fetched, checked, locked or found; the message says what to do."""


KINDS = ("personas", "templates")          # content folders a pack may hold (never destinations)
_DOC: contextvars.ContextVar[str | None] = contextvars.ContextVar("dockitchen_pack_doc", default=None)


@contextlib.contextmanager
def reading(doc: str | None):
    """While a document's steps are hashed or run: pack names resolve to the document's own snapshot first."""
    token = _DOC.set(doc)
    try:
        yield
    finally:
        _DOC.reset(token)


def reading_doc() -> str | None:
    return _DOC.get()


def _root_of_workspace() -> Path | None:
    from dockitchen.workspace import WorkspaceError, settings
    try:
        return settings().root
    except WorkspaceError:
        return None


def root(name: str) -> Path | None:
    """The installed pack's folder: packs.lock's commit in the cache, fetched again from its source when the cache
    lacks it (a fresh clone of the workspace). None when the workspace doesn't use the pack or it can't be fetched."""
    from . import fetch, lock
    ws = _root_of_workspace()
    if ws is None:
        return None
    try:
        e = lock.entry(name, ws)
    except PackError:
        return None
    if e is None:
        return None
    d = fetch.cached(name, e.commit)
    if d is not None:
        return d
    try:
        return fetch.fetch(e.source, e.tag or e.commit, name, expect=e.commit).root
    except PackError:
        return None


def file(kind: str, ref: str) -> Path:
    """Where the pack-named `ref` (`seo:reviewers/x.md`, `seo:seo-post/template.yaml`) is: the snapshot of the
    document being read when it holds it, else the installed pack's file. A pack the workspace doesn't use gives a
    path that doesn't exist, so "not found" errors name it."""
    from . import names, snapshot
    pack, rest = names.split(ref)
    if pack is None:
        raise ValueError(f"{ref!r} is not a pack name")
    doc = _DOC.get()
    if doc is not None:
        s = snapshot.path(doc, pack, kind, rest)
        if s.exists():
            return s
    base = root(pack) if kind in KINDS else None
    if base is None:
        return Path(f"(pack {pack} is not installed)") / kind / rest
    return base.joinpath(kind, *rest.split("/"))


def installed() -> dict:
    """{name: lock.Entry} for the workspace's packs ({} outside a workspace)."""
    from . import lock
    ws = _root_of_workspace()
    return lock.read(ws) if ws is not None else {}


def preview(source: str, ref: str, name: str):
    """Fetch and check a pack without changing the workspace: a fetch.Fetched whose root holds every file, for the
    preview and diff a person reads before saying yes."""
    from . import fetch
    return fetch.fetch(source, ref, name)


def install(source: str, ref: str, name: str, *, approved_by: str, requested_by: str = "",
            root: str | Path | None = None, commit: bool = True):
    """Add or update a pack: fetch and check it, then record it in packs.lock (committed). `approved_by` is the
    person who said yes; `requested_by` the agent that asked, if one did. Returns the lock.Entry."""
    from . import fetch, lock
    if not str(approved_by).strip():
        raise PackError("a pack is added only with a person's yes: approved_by is empty")
    got = fetch.fetch(source, ref, name)
    e = lock.Entry(name=name, source=source, tag=ref, commit=got.commit, approved_by=approved_by.strip(),
                   approved_at=lock.now(), requested_by=requested_by.strip())
    lock.write_entry(e, root, commit=commit)
    return e


def remove(name: str, *, by: str, root: str | Path | None = None, commit: bool = True) -> list[str]:
    """Take a pack out of packs.lock (committed). Documents that used it keep their snapshots; returns their names."""
    from . import lock
    used = users(name)
    lock.drop_entry(name, by, root, commit=commit)
    return used


def users(name: str) -> list[str]:
    """The documents holding a snapshot of the pack (recipe/packs/<name>/)."""
    from dockitchen.engine.config import docs_root
    try:
        base = docs_root()
    except Exception:  # noqa: BLE001 - no workspace: no documents
        return []
    return sorted(p.parents[2].name for p in base.glob(f"*/recipe/packs/{name}") if p.is_dir())
