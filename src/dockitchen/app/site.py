"""The workspace's web site, previewed by `dockitchen serve` (Step 2.5, Design call 12; Step 2.6 Task 33).

When the workspace has `site/`, the server (single-user or team) builds it with `dockitchen site build --out
<tmp>/dockitchen-app-XXXX/site` (a child process; the output is outside the workspace, in a private 0700 folder from
`tempfile.mkdtemp`) and serves the result at `/preview/` on its own port, behind the login and under a sandbox CSP
(`server/web.py`, `server/middleware.py`). There is no second listener. Task 11 rebuilds it after a publish and on
`site/` changes (`build` again: into a fresh folder beside it, swapped in under a lock, so a reader never finds it
missing or half-written).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from dockitchen import portable

SITE = "site"

_previews: set[Path] = set()        # the build folders this process's server previews at /preview/
_built: dict[Path, Path] = {}       # workspace root -> the folder its site was last built into (`build`)


def make_root() -> Path:
    """A new private folder (mode 0700, a name nobody can predict) for one app's site build, outside every workspace.
    The app builds into `<root>/site` and removes only this folder when it stops."""
    return Path(tempfile.mkdtemp(prefix="dockitchen-app-"))


class _BuildFailed(Exception):
    pass


def build(root: Path, out: Path) -> bool:
    """Build the workspace's site into `out` (a child process). It builds into a fresh folder beside `out` and swaps
    it in under a lock (`local_site.swap_in`, as a `local-site` publish's rebuild does), so the preview a reader looks
    at is never missing or half-written and two builds never collide; a build that fails leaves `out` as it was.
    False when the workspace has no `site/` or the build failed (one stderr line)."""
    from dockitchen.publishers.local_site import swap_in
    root = Path(root)
    if not (root / SITE).is_dir():
        return False
    out = Path(out)
    env = {**os.environ, "DOCKITCHEN_WORKSPACE": str(root)}

    def make(new: Path) -> None:
        p = subprocess.run(portable.dockitchen_cmd("site", "build", "--out", str(new)), cwd=root,
                           env=portable.dockitchen_env(env),
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                           encoding="utf-8", errors="replace")
        if p.returncode != 0:
            last = (p.stderr.strip().splitlines() or [""])[-1][:300]
            raise _BuildFailed(f"exit {p.returncode}: {last}")

    _built[root.resolve()] = out
    try:
        swap_in(out, make)
    except (_BuildFailed, OSError) as e:
        print(f"dockitchen serve: the site did not build ({e})", file=sys.stderr, flush=True)
        return False
    return True


def served_out(root: Path) -> Path | None:
    """The folder this process's preview serves for workspace `root` (Task 11 rebuilds into it), or None when no
    preview serves that workspace's site."""
    out = _built.get(Path(root).resolve())
    return out if out is not None and out in _previews else None


def preview(out: Path) -> None:
    """Mark `out` (a folder `build` built into) as served at `/preview/` by this process's server, so `served_out`
    names it and a publish or a `site/` change builds it again."""
    _previews.add(Path(out))


def stop(out: Path | None, root: Path | None = None) -> None:
    """Stop previewing `out` (when given), and remove `root`, the folder `make_root` made."""
    if out is not None:
        _previews.discard(Path(out))
    if root is not None:
        shutil.rmtree(Path(root), ignore_errors=True)
