"""`packs.lock`: the packs a workspace uses, and who said yes to each. It sits at the workspace's root.

    lock: 1
    packs:
      seo:
        source: https://github.com/your-handle/dockitchen-seo
        tag: v1.2.0                      # the ref that was asked for (a tag, branch or commit)
        commit: 0123...                  # the commit it named: what loads
        approved_by: Your Name           # the person who said yes
        approved_at: 2026-12-27T10:00:00+00:00
        requested_by: claude             # optional: the agent that asked for it

Every change to it is its own git commit (`write_entry`, `drop_entry`), so `git log packs.lock` is the record of who
added, updated and removed what. Nothing here fetches: install.py fetches, then writes the entry.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

from . import PackError, names

FILE = "packs.lock"
LOCK = 1
_SHA = re.compile(r"\A[0-9a-f]{40}\Z")
HEADER = "# The packs this workspace uses, and who approved each. Written by dockitchen: each change is a commit.\n"


@dataclass(frozen=True)
class Entry:
    name: str
    source: str
    tag: str
    commit: str
    approved_by: str
    approved_at: str
    requested_by: str = ""

    def as_yaml(self) -> dict:
        d = asdict(self)
        d.pop("name")
        if not d["requested_by"]:
            d.pop("requested_by")
        return d


def path(root: str | Path | None = None) -> Path:
    if root is None:
        from dockitchen.workspace import settings
        root = settings().root
    return Path(root) / FILE


def read(root: str | Path | None = None) -> dict[str, Entry]:
    """{name: Entry}, in the file's order; {} without a lock. PackError for a lock that doesn't read."""
    f = path(root)
    if not f.is_file():
        return {}
    try:
        data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise PackError(f"{f}: YAML does not parse: {str(e).splitlines()[0]}") from None
    if not isinstance(data, dict) or not isinstance(data.get("packs") or {}, dict):
        raise PackError(f"{f}: expected lock: {LOCK} and a packs: mapping")
    if data.get("lock", LOCK) != LOCK:
        raise PackError(f"{f}: lock {data.get('lock')} is newer than this DocKitchen reads ({LOCK}); upgrade it")
    out = {}
    for name, row in (data.get("packs") or {}).items():
        if not isinstance(row, dict):
            raise PackError(f"{f}: packs.{name} is not a mapping")
        e = Entry(name=str(name), **{k: str(row.get(k) or "") for k in
                                      ("source", "tag", "commit", "approved_by", "approved_at", "requested_by")})
        if problem := _problem(e):
            raise PackError(f"{f}: packs.{name}: {problem}")
        out[e.name] = e
    return out


def _problem(e: Entry) -> str | None:
    if why := names.problem(e.name):
        return why
    if not _SHA.match(e.commit):
        return f"commit {e.commit!r} is not a full commit id"
    if not e.source:
        return "no source"
    if not e.approved_by.strip():
        return "no approved_by: every pack needs a person's yes"
    if any(re.search(r"[\x00-\x1f\x7f]", v) for v in (e.source, e.tag, e.approved_by, e.requested_by)):
        return "a value holds a control character"
    return None


def entry(name: str, root: str | Path | None = None) -> Entry | None:
    return read(root).get(name)


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _dump(entries: dict[str, Entry]) -> str:
    body = {"lock": LOCK, "packs": {n: e.as_yaml() for n, e in entries.items()}}
    return HEADER + yaml.safe_dump(body, sort_keys=False, allow_unicode=True)


def _save(root: Path | None, entries: dict[str, Entry], message: str, by: str, commit: bool) -> str | None:
    """Write the lock and, with `commit`, commit it alone: its commit sha (None when not committed)."""
    f = path(root)
    if entries:
        f.write_text(_dump(entries), encoding="utf-8")
    elif f.exists():
        f.unlink()
    if not commit:
        return None
    from dockitchen import gitsync
    top = gitsync._run(f.parent, "rev-parse", "--show-toplevel").stdout.strip()
    if not top:
        raise PackError(f"{f.parent} is not in a git repo: packs.lock is committed with each change")
    try:
        return gitsync.commit(Path(top), [f.resolve().relative_to(Path(top).resolve()).as_posix()], message,
                              requested_by=by)
    except gitsync.SyncError as e:
        raise PackError(f"packs.lock not committed: {e}") from None


def write_entry(e: Entry, root: str | Path | None = None, *, commit: bool = True) -> str | None:
    """Add or replace one pack's entry and commit packs.lock ("DocKitchen: pack add|update <name> ..."); the commit's
    sha. PackError for an entry with no person's yes or a bad commit id."""
    if problem := _problem(e):
        raise PackError(f"packs.{e.name}: {problem}")
    entries = read(root)
    verb = "update" if e.name in entries else "add"
    entries[e.name] = e
    msg = f"DocKitchen: pack {verb} {e.name} {e.tag or e.commit[:12]} ({e.commit[:12]})\n\nApproved-by: {e.approved_by}"
    if e.requested_by:
        msg += f"\nAgent: {e.requested_by}"
    return _save(Path(root) if root else None, entries, msg, e.approved_by, commit)


def drop_entry(name: str, by: str, root: str | Path | None = None, *, commit: bool = True) -> str | None:
    """Take one pack out of packs.lock and commit it ("DocKitchen: pack remove <name>"). PackError when it isn't
    there."""
    entries = read(root)
    if name not in entries:
        raise PackError(f"no pack {name!r} in packs.lock")
    if not str(by).strip():
        raise PackError("removing a pack needs the name of the person who asked")
    del entries[name]
    return _save(Path(root) if root else None, entries, f"DocKitchen: pack remove {name}\n\nRemoved-by: {by}", by,
                 commit)
