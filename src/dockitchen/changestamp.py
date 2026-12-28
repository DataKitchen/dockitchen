"""The workspace's change stamp (0.7.1): one file every `dockitchen` command replaces when it ends, so a reader in
another process (the app's Documents listing, app/docstate.py) knows with one stat that something may have changed.

    <workspace>/.dockitchen/stamp/changed       replaced (a new file, so a new inode) by `bump(root)`

Every write to a document is a `dockitchen` command (the app's own writes, a job's worker, the MCP's tools and a
person's terminal all run one: app/bridge.py), and the command line replaces the stamp when it ends, whatever it did.
Only a running server reads it, so only a server makes the folder (`ensure`, when its watcher starts): with no
folder `bump` writes nothing, and a command run where no server ever ran (`--help` included) leaves no trace.
`signature(root)` is the stamp's (inode, size, mtime, ctime), or None when there is none yet. The folder holds a
`.gitignore` of `*`, as `.dockitchen/jobs/` does, so no workspace ever shows or commits it. A stamp that cannot be
written (a read-only checkout) is skipped: readers still see the change on their slower checks.
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

DIR = ".dockitchen/stamp"
FILE = "changed"


def path(root: Path | str) -> Path:
    return Path(root) / DIR / FILE


def signature(root: Path | str) -> tuple | None:
    try:
        st = os.stat(path(root))
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def ensure(root: Path | str) -> None:
    """Make the stamp folder and a first stamp (a server, as its watcher starts; never raises)."""
    try:
        if not Path(root).is_dir():
            return
        d = Path(root) / DIR
        d.mkdir(parents=True, exist_ok=True)
        ignore = d / ".gitignore"
        if not ignore.is_file():
            ignore.write_text("*\n", encoding="utf-8")
    except OSError:
        return
    bump(root)


def bump(root: Path | str) -> None:
    """Replace the stamp, when a server made its folder (never raises)."""
    try:
        d = Path(root) / DIR
        if not d.is_dir():
            return
        tmp = d / f".{FILE}.{os.getpid()}.{uuid.uuid4().hex[:8]}"
        tmp.write_text(uuid.uuid4().hex + "\n", encoding="utf-8")
        os.replace(tmp, d / FILE)
    except OSError:
        pass


def bump_current() -> None:
    """Replace the stamp of the workspace this process works in, if there is one (never raises)."""
    try:
        from dockitchen import workspace
        root = workspace.workspace_root()
    except Exception:  # noqa: BLE001 - no workspace, or one that does not read: nothing to stamp
        return
    bump(root)
