"""Live updates from the workspace folder (Step 2.5, Task 11; Design calls 6 and 12).

Registers the watcher's scanners (`watch.register`). Each scan is a cheap signature of names, sizes and mtimes: it
never opens a file. What changed becomes an event on `GET /api/events`:

    <docs>/*/ state.yaml, heads.yaml, published.json, recipe/, comments/, .state/attribution/, and
    .claims/<doc>.yaml                              -> `doc {doc}` per changed document, `docs` when the set changes
    <docs>/*/build/*/ and build/*/runs/* (every 3 s)  -> `doc {doc}`
    templates/ and the org pack's templates/        -> `templates`
    dockitchen.workspace.yaml, .git/HEAD, .git/refs -> `settings` and `docs`
    site/ (or a document's published.json)          -> the site is built again (Design call 12), then `site`

So a step run from the CLI, a teammate's `git pull` or a job's worker shows in the open page without a reload.

The folders to watch (the documents folder, the template layers, the git folders) come from the workspace's settings,
read once into `_layout` and again only when `dockitchen.workspace.yaml` or the app's root changes: a scan itself
reads no file. The site is rebuilt on a thread of its own, so the other scanners never wait for a build. Only a site
the server previews is rebuilt: a `site/` folder that appears after the server started is previewed (at `/preview/`)
after the next start, since the preview's build folder belongs to the server's start-up.
"""
from __future__ import annotations

import os
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

from dockitchen.app import bridge, events, site, watch
from dockitchen.engine.config import OLD_STATE, STATE, is_doc

DOC_FILES = (STATE, OLD_STATE, "heads.yaml", "published.json")
DOC_TREES = ("recipe", "comments", ".state/attribution")     # the last: paid attribution's results (0.6.2)
EVERY = 1.0         # seconds between scans (Design call 6)
RUNS_EVERY = 3.0    # seconds between scans of build/*/runs (larger, and a run's end also changes state files)


@dataclass(frozen=True)
class Layout:
    root: Path
    docs: Path
    templates: tuple[Path, ...]
    git_dir: Path | None            # HEAD lives here
    git_common: Path | None         # refs/ and packed-refs live here (a linked worktree has both)


_layout: Layout | None = None
_layout_lock = threading.Lock()


def _git_dirs(root: Path) -> tuple[Path | None, Path | None]:
    try:
        p = subprocess.run(["git", "--no-optional-locks", "rev-parse", "--absolute-git-dir", "--git-common-dir"],
                           cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=30, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    except (OSError, subprocess.SubprocessError):
        return None, None
    lines = p.stdout.splitlines()
    if p.returncode != 0 or len(lines) < 2:
        return None, None
    git_dir = Path(lines[0])
    common = Path(lines[1])
    return git_dir, (common if common.is_absolute() else (root / common)).resolve()


def _read_layout(root: Path) -> Layout:
    """The folders to watch, from the workspace's settings (this reads dockitchen.workspace.yaml)."""
    from dockitchen import workspace
    with bridge.reads():
        try:
            s = workspace.settings(root)
            env = os.environ.get("WRITER_DOCS")
            docs = Path(env) if env else Path(s.docs)
            templates = tuple(Path(p) for p in s.layers("templates"))
        except Exception:  # noqa: BLE001 - a workspace file that does not parse: watch the defaults until it does
            docs, templates = root / "docs", (root / "templates",)
    git_dir, common = _git_dirs(root)
    return Layout(root, docs, templates, git_dir, common)


def layout(refresh: bool = False) -> Layout:
    """The watched folders for the app's root (read again when `refresh`, or when the root is a new one)."""
    global _layout
    root = bridge.root()
    with _layout_lock:
        if refresh or _layout is None or _layout.root != root:
            _layout = _read_layout(root)
        return _layout


# ---------- signatures: names, sizes, mtimes; never a file's contents ----------

def _stat(p: Path) -> tuple | None:
    try:
        s = p.stat()
    except OSError:
        return None
    return (s.st_size, s.st_mtime_ns)


def _tree(p: Path) -> tuple:
    """Every entry under `p` (recursive): (relative path, size, mtime), sorted. () when `p` is not a folder."""
    out: list[tuple] = []

    def walk(d: str, rel: str) -> None:
        try:
            with os.scandir(d) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            return
        for e in entries:
            name = f"{rel}{e.name}"
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            out.append((name, st.st_size, st.st_mtime_ns))
            if e.is_dir(follow_symlinks=False):
                walk(e.path, name + "/")
    walk(str(p), "")
    return tuple(out)


def _build(p: Path) -> tuple:
    """`build/<step>/`: each step folder's own entries, and its `runs/*` entries (one level each)."""
    out: list[tuple] = []
    try:
        with os.scandir(p) as it:
            steps = sorted((e for e in it if e.is_dir(follow_symlinks=False)), key=lambda e: e.name)
    except OSError:
        return ()
    for e in steps:
        out.append((e.name, _level(Path(e.path)), _level(Path(e.path) / "runs")))
    return tuple(out)


def _level(p: Path) -> tuple:
    try:
        with os.scandir(p) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError:
        return ()
    out = []
    for e in entries:
        try:
            st = e.stat(follow_symlinks=False)
        except OSError:
            continue
        out.append((e.name, st.st_size, st.st_mtime_ns))
    return tuple(out)


def doc_signature(folder: Path, claims: Path) -> tuple:
    """The light part of a document's signature: its state files, recipe/, comments/ and claim (`build/` is
    `scan_runs`', on a slower clock)."""
    return (tuple(_stat(folder / n) for n in DOC_FILES), tuple(_tree(folder / t) for t in DOC_TREES),
            _stat(claims / f"{folder.name}.yaml"))


def _doc_folders() -> list[Path]:
    try:
        with os.scandir(layout().docs) as it:
            folders = [Path(e.path) for e in it if e.is_dir(follow_symlinks=False) and not e.name.startswith(".")]
    except OSError:
        return []
    return [f for f in sorted(folders) if is_doc(f)]


def scan_docs() -> dict:
    """{document: signature} for every document folder (one holding state.yaml or writer.yaml)."""
    claims = layout().root / ".claims"
    return {f.name: doc_signature(f, claims) for f in _doc_folders()}


def scan_runs() -> dict:
    """{document: its build/<step>/ and build/<step>/runs/* entries}: the heavier part, scanned every RUNS_EVERY."""
    return {f.name: _build(f / "build") for f in _doc_folders()}


def runs_changed(old: dict, new: dict) -> list[tuple[str, dict]]:
    return [("doc", {"doc": d}) for d in sorted(set(old) & set(new)) if old[d] != new[d]]


def docs_changed(old: dict, new: dict) -> list[tuple[str, dict]]:
    changed = [d for d in sorted(set(old) | set(new)) if old.get(d) != new.get(d)]
    out: list[tuple[str, dict]] = [("doc", {"doc": d}) for d in changed]
    if set(old) != set(new):
        out.append(("docs", {}))
    if _site_out() is not None and any(_published(old.get(d)) != _published(new.get(d)) for d in changed):
        rebuild_site()          # a publish finished (Design call 12)
    return out


def _published(sig: tuple | None):
    return sig[0][DOC_FILES.index("published.json")] if sig else None


def scan_templates() -> tuple:
    return tuple((str(d), _tree(d)) for d in layout().templates)


def scan_settings() -> tuple:
    lay = layout()
    git = ()
    if lay.git_dir is not None and lay.git_common is not None:
        git = (_stat(lay.git_dir / "HEAD"), _tree(lay.git_common / "refs"), _stat(lay.git_common / "packed-refs"))
    return (_stat(lay.root / "dockitchen.workspace.yaml"), git)


def settings_changed(old: tuple, new: tuple) -> list[tuple[str, dict]]:
    if old[0] != new[0]:
        layout(refresh=True)        # the documents or templates folders may have moved
    return [("settings", {}), ("docs", {})]


def scan_site() -> tuple:
    return _tree(layout().root / site.SITE)


def site_changed(old: tuple, new: tuple) -> list[tuple[str, dict]]:
    rebuild_site()
    return []


# ---------- the site: built again on a thread of its own, then `site` ----------

_site_lock = threading.Lock()
_site_due = False
_site_thread: threading.Thread | None = None


def _site_out(root: Path | None = None) -> Path | None:
    """The folder the server's `/preview/` serves for this workspace, or None when it previews no site."""
    return site.served_out(root or bridge.root())


def _site_worker(root: Path) -> None:
    global _site_due, _site_thread
    while True:
        with _site_lock:
            if not _site_due:
                _site_thread = None
                return
            _site_due = False
        out = _site_out(root)
        if out is not None:
            site.build(root, out)
        events.publish("site")


def rebuild_site() -> None:
    """Build the site again (when the server previews one) and then send `site`; changes that come while a build runs
    make one more build after it."""
    global _site_due, _site_thread
    with _site_lock:
        _site_due = True
        if _site_thread is not None:
            return
        _site_thread = threading.Thread(target=_site_worker, args=(bridge.root(),), name="dockitchen-app-site",
                                        daemon=True)
        _site_thread.start()


def _rooted(scan, on_change):
    """The scanner as registered: its signature also carries the app's root and the thread that scans (each app runs
    its own watcher thread), so a new app or a new root starts from a new baseline instead of sending what changed
    while nothing watched."""
    def rooted_scan():
        return (bridge.root(), threading.current_thread(), scan())

    def rooted_change(old, new):
        return on_change(old[2], new[2]) if old[:2] == new[:2] else []
    return rooted_scan, rooted_change


watch.register("live-docs", *_rooted(scan_docs, docs_changed), every=EVERY)
watch.register("live-runs", *_rooted(scan_runs, runs_changed), every=RUNS_EVERY)
watch.register("live-templates", *_rooted(scan_templates, lambda old, new: [("templates", {})]), every=EVERY)
watch.register("live-settings", *_rooted(scan_settings, settings_changed), every=EVERY)
watch.register("live-site", *_rooted(scan_site, site_changed), every=EVERY)
