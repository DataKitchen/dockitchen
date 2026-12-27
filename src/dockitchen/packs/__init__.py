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


FAILED_FOR = 300.0         # seconds a failed fetch of a lock entry is not tried again in this process
_FAILED: dict[tuple[str, str], float] = {}
AUDIT_DIR = "audit"        # <state dir>/packs/audit/: `pack_fetched` rows waiting for the server to write them
AUDITED_DIR = "audited"    # <state dir>/packs/audited/: a marker per lock entry this instance has audited
STATE_ENV = "DOCKITCHEN_PACKS_STATE"    # the instance's <state dir>/packs, from the server to its workers


def state_dir() -> Path:
    """This instance's packs folder (`$DOCKITCHEN_PACKS_STATE`, set by the server for itself and its workers); without
    one, the cache's `<cache>/packs/.state/`."""
    import os
    v = os.environ.get(STATE_ENV, "").strip()
    if v:
        return Path(v)
    from . import fetch
    return fetch.cache_root() / ".state"


def root(name: str) -> Path | None:
    """The installed pack's folder: packs.lock's commit in the cache, fetched again from its source when the cache
    lacks it (a fresh clone of the workspace). None when the workspace doesn't use the pack or it can't be fetched.

    A fetch from a lock entry follows the same rules as an add: on a team server its source must pass decision C
    (`pull.require_trusted`: a trusted index or the admin's allow_urls; a local folder only when trusted), and the
    first time this instance uses an entry, cached or not, is an audit row (`pack_fetched`). When the entry's tag
    moved or was deleted, the pinned commit is fetched by its id: the commit fixes the content a person approved. A
    failed fetch is not tried again in this process for FAILED_FOR seconds, so a page that lists packs doesn't wait on
    git each time."""
    import time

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
        _note_fetch(e)
        return d
    key = (name, e.commit)
    if time.monotonic() - _FAILED.get(key, float("-inf")) < FAILED_FOR:
        return None
    try:
        got = _fetch_entry(e)
    except PackError:
        _FAILED[key] = time.monotonic()
        return None
    _FAILED.pop(key, None)
    _note_fetch(e)
    return got


def _fetch_entry(e) -> Path:
    """Fetch a lock entry's commit (see root): decision C on a team server; then the repo's tags and branches are
    listed. While the entry's tag still names its commit, the tag is fetched (a failure is a failure). Only when the
    listing shows the tag moved or was deleted, or the entry is a commit pin (tag == commit), is the commit fetched by
    its id, and then only when an advertised tag or branch reaches it (fetch._reachable)."""
    from . import fetch, pull
    fetch.protocol(e.source)                # an unknown protocol is refused before anything else
    if pull.team_server():
        pull.require_trusted(e.source)      # a file:// or local source too: only when a trusted index lists it
    refs = pull.remote_refs(e.source)       # can't be listed: no fallback, the fetch fails
    if e.tag and e.tag != e.commit:
        try:
            want = fetch.wanted(e.tag, refs)
        except fetch.NameMismatch:
            raise
        except PackError:
            want = None                     # the tag or branch was deleted
        if want is not None and refs.get(want.removeprefix("refs/")) == e.commit:
            return fetch.fetch(e.source, e.tag, e.name, expect=e.commit, refs=refs).root
    return fetch.fetch(e.source, e.commit, e.name, expect=e.commit, pinned=True, refs=refs).root


def _note_fetch(e) -> None:
    """On a team server, a `pack_fetched` audit row the first time this instance uses a lock entry (a marker in its
    state's audited/ says it did; the shared cache says nothing about which instance fetched what). A worker has no
    database: it leaves the row in the instance's <state>/packs/audit/, and the server writes it when the job ends
    (`audit_fetches`). Never raises."""
    from . import pull
    if not pull.team_server():
        return
    import json
    import os
    try:
        base = state_dir()
        done = base / AUDITED_DIR / f"{e.name}-{e.commit}"
        if done.exists():
            return
        d = base / AUDIT_DIR
        d.mkdir(parents=True, exist_ok=True)
        done.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(done, "x", encoding="utf-8") as fh:     # one process wins; the others leave it to that one
                fh.write(f"{e.source} {e.tag}\n")
        except FileExistsError:
            return
        rec = {"name": e.name, "source": e.source, "tag": e.tag, "commit": e.commit, "approved_by": e.approved_by,
               "requested_by": pull.requester() or ""}
        tmp = d / f".{e.name}-{e.commit[:12]}-{os.getpid()}.tmp"
        tmp.write_text(json.dumps(rec), encoding="utf-8")
        os.replace(tmp, d / f"{e.name}-{e.commit}.json")
    except OSError:
        return
    audit_fetches()


def audit_fetches(session=None) -> int:
    """Write this instance's waiting `pack_fetched` rows (see _note_fetch) to the server's audit log and drop them: with
    `session`, on its engine; else when this process has a database (the server itself). The number written; never
    raises."""
    import json
    d = state_dir() / AUDIT_DIR
    files = sorted(d.glob("*.json")) if d.is_dir() else []
    if not files:
        return 0
    try:
        from dockitchen.server import audit, db
        if session is None and getattr(db, "_sessionmaker", None) is None:
            return 0
    except Exception:  # noqa: BLE001 - no server here: the rows wait for one
        return 0
    n = 0
    for f in files:
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
            f.unlink()
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict):
            continue
        fields = {k: str(rec.get(k) or "") for k in ("name", "source", "tag", "commit", "approved_by", "requested_by")}
        try:
            if session is not None:
                audit.record(session, "pack_fetched", None, **fields)
            else:
                with db.session() as s:
                    audit.record(s, "pack_fetched", None, **fields)
            n += 1
        except Exception:  # noqa: BLE001 - audit.record never raises; a broken database loses this row only
            continue
    return n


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
