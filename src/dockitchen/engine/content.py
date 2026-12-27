"""The workspace's content folders: templates, personas and destinations, in layers.

    content_dirs(kind) the folders holding `kind`, first wins: the workspace's own folder (its `<kind>:` key, else
                       <workspace root>/<kind>), then the org pack's <pack root>/<kind> (Settings.layers). A test
                       sandbox ($WRITER_DOCS) is exclusive; $WRITER_DOCS naming the workspace's own documents root
                       (the template-plugin host) goes first and keeps the layers after it.
    content_dir(kind)  the first of them: where a new file goes.
    find(kind, rel)    the first layer holding `rel`, else content_dir(kind) / rel, so a missing file still hashes as
                       missing and its error names the workspace's folder.
    listing(kind, pattern)  the files matching `pattern` in every layer; a name in an earlier layer hides the same name
                       in a later one.
    owner(path)        "pack" for a file under the pack root, else "workspace".
    writable(path)     the path to write: a pack file only in a local override clone of the pack (the user config's
                       `orgs.<name>.path`); otherwise orgpack.PackFileError (design call 5).

Every reader of a content folder goes through here, so a workspace may keep them anywhere it names and an org pack can
supply the shared ones. References stay the same strings (`_shared/x.md`, `reviewers/skeptic`): only where they are
found changes, so no recorded hash moves. The imports stay inside the functions: the plugin host imports engine
modules bare, without the dockitchen package.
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
    return settings().layers(kind)[0]


def content_dir(kind: Kind) -> Path:
    """The first folder holding `kind`: $WRITER_DOCS/<kind> when $WRITER_DOCS is set, else the workspace's folder."""
    _check(kind)
    env = os.environ.get("WRITER_DOCS")
    if env:
        p = Path(env) / kind
        if p.is_dir():
            return p
        s = _settings_or_none(True)
        if s is not None and Path(env).resolve() == Path(s.docs).resolve():
            return s.layers(kind)[0]       # the workspace's own documents root with no such folder: its first layer
        return p
    return workspace_dir(kind)


def _settings_or_none(sandboxed: bool):
    """The workspace's settings. In a sandbox with no workspace, None (the sandbox is the only layer); an org pack that
    can't load still stops (no silent fallback, design call 6)."""
    from dockitchen.orgpack import OrgError
    from dockitchen.workspace import WorkspaceError, settings
    try:
        return settings()
    except OrgError:
        raise
    except WorkspaceError:
        if not sandboxed:
            raise
        return None


def content_dirs(kind: Kind) -> tuple[Path, ...]:
    """The folders holding `kind`, first wins.

    No $WRITER_DOCS: the workspace's own folder, then the org pack's (Settings.layers).
    $WRITER_DOCS naming the workspace's own documents root (the template-plugin host, runner.py): the sandbox's
    folder, then the workspace's, then the pack's, without repeats; with no such folder there, the layers as without
    $WRITER_DOCS (so content_dir and the first of these agree).
    Any other $WRITER_DOCS (a test sandbox) is exclusive, as before layers: only $WRITER_DOCS/<kind>. A sandbox with no
    templates/ or destinations/ folder of its own reads the workspace's layers for that kind (templates_root did)."""
    _check(kind)
    env = os.environ.get("WRITER_DOCS")
    if not env:
        return _settings_or_none(False).layers(kind)
    sandbox = Path(env) / kind
    s = _settings_or_none(True)
    if s is None:
        return (sandbox,)
    if Path(env).resolve() == Path(s.docs).resolve():
        if not sandbox.is_dir():        # no such folder there: the layers in the order without $WRITER_DOCS
            return s.layers(kind)
        return (sandbox, *[d for d in s.layers(kind) if d.resolve() != sandbox.resolve()])
    if kind != "personas" and not sandbox.is_dir():
        return s.layers(kind)
    return (sandbox,)


def find(kind: Kind, rel: str | Path) -> Path:
    """The first layer's `rel` that exists, else the first layer's path (missing stays missing). A pack name
    (`seo:reviewers/x.md`) is never in a layer: it is the document's snapshot or the installed pack's file
    (dockitchen.packs.file)."""
    if isinstance(rel, str) and ":" in rel:
        from dockitchen import packs
        from dockitchen.packs import names
        if names.pack_of(rel):
            return packs.file(kind, rel)
    dirs = content_dirs(kind)
    for d in dirs:
        p = d / rel
        if p.exists():
            return p
    return _new_path(kind, rel, dirs)


def _new_path(kind: str, rel: str | Path, dirs: tuple[Path, ...]) -> Path:
    """Where a file that exists nowhere goes: the first layer's. Except a shared part (`_shared/...`) of a path pack
    whose workspace has a templates folder but no `_shared/` in it: that goes to the pack's templates/_shared. Whole
    templates stay in the workspace."""
    first = dirs[0] / rel
    if kind != "templates" or Path(rel).parts[:1] != ("_shared",):
        return first
    s = _settings_or_none(True)
    if s is None or not s._pack_in_workspace() or s.org_root is None:
        return first
    pack = Path(s.org_root) / "templates"
    own = s.layers("templates")
    mine = next((d for d in own if d != pack), None)
    if pack in dirs and mine is not None and not (mine / "_shared").is_dir():
        return pack / rel
    return first


def listing(kind: Kind, pattern: str) -> list[Path]:
    """Every file or folder matching `pattern` (a glob relative to the content folder) in any layer, sorted by its
    path relative to its layer; the earliest layer's wins when two layers hold the same relative path."""
    seen: dict[str, Path] = {}
    for d in content_dirs(kind):
        if not d.is_dir():
            continue
        for p in d.glob(pattern):
            seen.setdefault(p.relative_to(d).as_posix(), p)
    return [seen[k] for k in sorted(seen)]


def _pack_rel(path: Path):
    """(settings, the path relative to the pack root) for a file under the pack, else (settings or None, None)."""
    s = _settings_or_none(True)
    if s is None or s.org_root is None:
        return s, None
    from dockitchen import orgpack
    if s.org.path is not None and not orgpack.is_override(s):
        return s, None                                 # a pack inside the workspace is ordinary workspace content
    path, root = Path(path), Path(s.org_root)
    for p in (path, path.resolve()):
        if p.is_relative_to(root):
            return s, p.relative_to(root)
    return s, None


def owner(path: str | Path) -> Literal["workspace", "pack"]:
    """"pack" when `path` is under the org pack's root (the cache checkout or the local override), else "workspace"
    (a pack folder inside the workspace counts as workspace: it is committed with it)."""
    return "workspace" if _pack_rel(Path(path))[1] is None else "pack"


def writable(path: str | Path) -> Path:
    """`path` when dockitchen may write it: a workspace file, or a pack file in a local override clone. A pack file
    from the cache raises orgpack.PackFileError, which says to edit it in the pack repo."""
    path = Path(path)
    s, rel = _pack_rel(path)
    if rel is None:
        return path
    from dockitchen import orgpack
    if orgpack.is_override(s):
        return path
    raise orgpack.PackFileError(f"{rel.as_posix()} belongs to the {s.org.name} pack; edit it in the pack repo and run "
                                "`dockitchen org update`")


def override_note(path: str | Path) -> str:
    """What to tell the user after writing a pack file in the local override clone."""
    s, rel = _pack_rel(Path(path))
    return (f"{rel.as_posix()} is in your local {s.org.name} pack clone at {s.org_root}; commit and push it there, "
            "then run `dockitchen org update`")
