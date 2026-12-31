"""Step-making commands (Step 2.4, Design call 3): every command that changes a document's steps ends, on exit 0 or 1,
with one line `step <id>: <folder>`, the document's current step after the command and its folder, relative to the
workspace root (`<docs>/<doc>/build/<id>`, `<docs>/<doc>/recipe` for seed; absolute when the documents folder is
outside the root). Under `--json` the object carries `doc`, `step` and `path` instead of a link. While
`dockitchen serve --single-user` runs on the workspace (app.applink.app_link), one line
`open: <app>/docs/<doc>/steps/<id>` comes just before the step line and `--json` adds `url`; with no server the output
is unchanged (Step 2.5, Task 11).

engine/cli.main calls `before` and `finish` around the command for every name in STEP_MAKING, and `after` between the
command and `finish`. A command run inside another one in the same process (batch runs new, add and run) prints no
line of its own and does not sync: only the outermost does.

Auto-sync (Design call 9): when the documents' `git.sync` is `auto` (gitsync.sync_mode of their folder, so a documents
folder outside the workspace stays manual; $DOCKITCHEN_SYNC=manual forces manual), the outermost command refuses to
start when its own paths have uncommitted changes, pulls (gitsync.before_change) before anything else, and on exit 0
or 1 commits only its own paths (`own_paths`: the documents' folders, less their `comments/` folders, plus a publish
record's files inside the repo) and pushes them (gitsync.after_commit). The check and pull, and the commit and push,
each hold the clone's sync lock (gitsync.lock); the command's run in between does not. Never `git add -A` on the tree, never `--force`. `publish --pending` commits
each request itself and is left alone.
"""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Callable

from dockitchen import jsonout

_DOC: Callable[[argparse.Namespace], list[str]] = lambda a: [a.doc]     # noqa: E731

# engine command -> the documents it changes
STEP_MAKING: dict[str, Callable[[argparse.Namespace], list[str]]] = {
    **{name: _DOC for name in ("new", "set-inputs", "add", "add-image", "make-image", "remove-image", "remove-slot",
                               "revert",
                               "run", "replay", "improve", "loop",
                               "branch", "checkout", "drop", "keep-edit", "retarget", "edit-to-revise", "prune", "delete")},
    "again": lambda a: [a.new_doc],
    "batch": lambda a: list(getattr(a, "created", None) or []),      # batch.cmd_batch sets args.created
    "publish": lambda a: [] if a.pending else [a.doc],
    "unpublish": _DOC,      # writes the document's published.json (0.5.2)
    # a reviewer's answer writes a human-review step (0.7); cancel and move change only the request's comment file
    "human-review": lambda a: [a.doc] if a.answer in ("accept", "changes") else [],
    # `template adopt` writes the document's template snapshot (Task 48c: the Notes view's Switch runs it on a server,
    # where only a step-making command is committed and pushed); its --plan writes nothing
    "template adopt": lambda a: [] if a.plan else [a.doc],
    # `template backfill --apply` adopts each row of its CSV the same way (0.5.3): the same refusal of a team document
    # and the same commit; its --plan writes only the CSV, outside any document
    "template backfill": lambda a: [] if a.plan else _backfill_docs(a),
}


def _backfill_docs(args: argparse.Namespace) -> list[str]:
    from dockitchen.engine import template_cli
    return template_cli.backfill_docs(args)


def command_name(args: argparse.Namespace) -> str:
    """The STEP_MAKING key of a parsed command: `template adopt` for that subcommand, else the command's name."""
    if args.cmd == "template" and getattr(args, "tcmd", None) in ("adopt", "backfill"):
        return f"template {args.tcmd}"
    return args.cmd

_depth = 0      # step-making commands running in this process (an in-process chain: batch -> new/add/run)
_sync: tuple[Path, str] | None = None     # (git top, sync mode) of the outermost command when it syncs (auto)


def step_folder(doc: str, step: str) -> str:
    """The step's folder, `/` separated: relative to the workspace root, absolute when it is outside the root."""
    from dockitchen.engine.config import doc_paths
    from dockitchen.engine.graph import SEED
    from dockitchen.workspace import current
    p = doc_paths(doc)
    folder = (p.recipe if step == SEED else p.build / step).resolve()
    ws = current()
    if ws is not None:
        try:
            return folder.relative_to(Path(ws.root).resolve()).as_posix()
        except ValueError:
            pass
    return folder.as_posix()


_warned: set[str] = set()     # claim warnings given in this in-process chain (said once each)


def before(cmd: str, args: argparse.Namespace) -> None:
    """Before a step-making command writes anything: for the outermost one under auto-sync, the refusal of its own
    dirty paths and the pull (`_start_sync`); then, for each document it changes, a claim someone else holds
    (claims.check, the local `.claims/` folder only) is a warning, or with `--respect-claims`
    ($DOCKITCHEN_RESPECT_CLAIMS) BadInput, exit 2. A command run inside another one checks its own documents too
    (batch's are known only then)."""
    global _depth
    from dockitchen import claims, onlywriter
    for doc in STEP_MAKING[cmd](args):      # a team document is the server's: refuse before anything is written,
        onlywriter.refuse_local(doc)        # at every depth (batch's nested new/add/run each check their own)
    if _depth == 0:
        _warned.clear()
        _start_sync(cmd, args)
    for doc in STEP_MAKING[cmd](args):
        msg = claims.check(doc) if doc else None
        if msg is None:
            continue
        if claims.respected():
            from dockitchen.engine.cli import BadInput
            raise BadInput(msg + "; see dockitchen claims")
        if msg not in _warned:
            _warned.add(msg)
            jsonout.warn(msg)
    _depth += 1


def _docs_folder() -> Path:
    from dockitchen.engine.config import docs_root
    return Path(docs_root())


def _git_top(folder: Path) -> Path | None:
    """The git top of `folder` (or of its nearest existing parent), resolved; None outside any git repo."""
    from dockitchen import gitsync
    d = folder
    while not d.is_dir() and d != d.parent:
        d = d.parent
    p = gitsync._run(d, "rev-parse", "--show-toplevel")
    return Path(p.stdout.strip()).resolve() if p.returncode == 0 and p.stdout.strip() else None


def _syncs(cmd: str, args: argparse.Namespace) -> bool:
    """`publish --pending` commits and pushes each request itself (publish_queue.process_pending); a `publish --dry-run`
    writes nothing, so it neither pulls nor commits (the app checks a destination with one before every Publish)."""
    if cmd in ("template adopt", "template backfill") and args.plan:
        return False
    return not (cmd == "publish" and (getattr(args, "pending", False) or getattr(args, "dry_run", False)))


def own_paths(cmd: str, args: argparse.Namespace, docs: list[str], top: Path | None = None) -> list[Path]:
    """What the command may commit: each document's folder, plus, after a publish (`publish <doc> <step>` or
    `--to`), the record's `path` and copied files that are inside the documents' repo, not ignored and not in a repo
    of their own (publish_queue._commit_paths, in `top`: the documents' git top unless given). Absolute paths."""
    from dockitchen.engine.config import doc_paths
    out = [doc_paths(d).root.resolve() for d in docs if d]
    rec = getattr(args, "publish_record", None)
    if cmd == "publish" and isinstance(rec, dict) and len(docs) == 1:
        top = top or _git_top(_docs_folder())
        if top is not None:
            from dockitchen import publish_queue
            for rel in publish_queue._commit_paths(top, docs[0], rec):
                f = (top / rel).resolve()
                if f not in out:
                    out.append(f)
    return out


def _rel(top: Path, paths: list[Path]) -> list[str]:
    out = []
    for f in paths:
        try:
            out.append(f.resolve().relative_to(top).as_posix())
        except ValueError:
            continue                    # outside the repo: someone else's to commit
    return out


def _specs(cmd: str, top: Path, own: list[Path], docs: list[str]) -> list[str]:
    """The pathspecs a step command checks and commits: its own paths (_rel), less each document's `comments/`
    folder (a comment commits itself; a step commit must not sweep one up or refuse on one), except for `delete`,
    whose commit takes the comments' removal with the rest of the document."""
    out = _rel(top, own)
    if cmd == "delete":
        return out
    from dockitchen.comments import DIR
    from dockitchen.engine.config import doc_paths
    for rel in _rel(top, [doc_paths(d).root / DIR for d in docs if d]):
        out.append(f":(exclude){rel}")
    return out


def _viewers(top: Path) -> set[str]:
    """The documents' canvas pages (library.viewers), as git names them from `top`."""
    from dockitchen import library
    return set(_rel(top, library.viewers()))


def _start_sync(cmd: str, args: argparse.Namespace) -> None:
    """The outermost command under auto-sync: refuse (BadInput, nothing run) when its own paths already have
    uncommitted changes, then pull. Sets `_sync` for `after`; manual, nested or outside git: `_sync` stays None."""
    global _sync
    from dockitchen import gitsync
    _sync = None
    if not _syncs(cmd, args):
        return
    folder = _docs_folder()
    if gitsync.sync_mode(folder) != "auto":
        return
    top = _git_top(folder)
    if top is None:
        return
    from dockitchen.engine.cli import BadInput
    docs = STEP_MAKING[cmd](args)
    own = own_paths(cmd, args, docs, top)
    with gitsync.lock(top):         # the check and the pull only: the lock is never held across the command's run
        pages = _viewers(top)       # the engine rewrote them (after an upgrade: all of them); this commit takes them
        dirty = [f for f in gitsync.changed(top, _specs(cmd, top, own, docs)) if f not in pages]
        if dirty:
            raise BadInput(_dirty_message(dirty, own, top))
        try:
            gitsync.before_change(top, mode="auto")
        except gitsync.SyncError as e:
            raise BadInput(str(e)) from None
    _sync = (top, "auto")


def _dirty_message(dirty: list[str], own: list[Path], top: Path) -> str:
    """`<files> are not committed; commit them (dockitchen commit -m "<msg>" <folders>) or remove them if they are
    junk`: up to 5 files named; the folders as paths from the current folder when they are below it, else absolute."""
    one = len(dirty) == 1
    shown = ", ".join(dirty[:5]) + (f" and {len(dirty) - 5} more" if len(dirty) > 5 else "")
    folders = []
    for f in own:
        try:
            rel = f.resolve().relative_to(top)
        except ValueError:
            continue
        if any(d == rel.as_posix() or d.startswith(rel.as_posix() + "/") for d in dirty):
            try:
                shown_f = f.resolve().relative_to(Path.cwd().resolve()).as_posix() or "."
            except ValueError:
                shown_f = f.resolve().as_posix()
            folders.append(shown_f)
    it, they = ("it", "is") if one else ("them", "are")
    return (f"{shown} {they} not committed; commit {it} (dockitchen commit -m \"<msg>\" {' '.join(folders)}) or "
            f"remove {it} if {'it is' if one else 'they are'} junk")


def after(cmd: str, args: argparse.Namespace, code: int) -> None:
    """After the outermost step-making command, before `finish`, under auto-sync: on exit 0 or 1 commit its own paths
    when they changed (`DocKitchen: <cmd> <doc> (step <step>)`) and push; on exit 2 say `not committed (the command
    failed)` on stderr. A commit that fails is a warning (the paths are left uncommitted and unstaged), never a
    change of the command's exit code."""
    global _sync
    if _depth != 1 or _sync is None:
        return
    top, mode = _sync
    _sync = None
    import sys
    from dockitchen import gitsync
    if code not in (0, 1):
        print("not committed (the command failed)", file=sys.stderr)
        return
    docs = [d for d in STEP_MAKING[cmd](args) if d]
    own = _specs(cmd, top, own_paths(cmd, args, docs, top), docs)
    with gitsync.lock(top):
        try:
            if not gitsync.changed(top, own):
                return
            sha = gitsync.commit(top, own, _message(cmd, docs))
        except gitsync.SyncError as e:
            jsonout.warn(f"not committed: {e}; the next step command on {', '.join(docs)} will refuse until these "
                         f"are committed (dockitchen commit)")
            return
        print(f"committed {sha[:7]}")
        jsonout.put(commit=sha)
        if gitsync.after_commit(top, sha, mode=mode):       # a rejected push rebased it: say the commit that landed
            landed = gitsync._run(top, "rev-parse", "HEAD").stdout.strip()
            if landed and landed != sha:
                jsonout.put(commit=landed)


def _message(cmd: str, docs: list[str]) -> str:
    if len(docs) != 1:
        return f"DocKitchen: {cmd} {', '.join(docs)}"
    doc = docs[0]
    from dockitchen.engine.config import doc_paths
    if not doc_paths(doc).state_file.exists():
        return f"DocKitchen: {cmd} {doc}"
    from dockitchen.engine.steps import get_current
    try:
        return f"DocKitchen: {cmd} {doc} (step {get_current(doc)})"
    except Exception:  # noqa: BLE001 - a state file that no longer reads: the message goes without the step
        return f"DocKitchen: {cmd} {doc}"


def finish(cmd: str, args: argparse.Namespace, code: int) -> None:
    """After a step-making command (always called, also when it raised: then `code` is 2). On exit 0 or 1, for the
    outermost command, when it changed exactly one document that still exists: print its step line last and put
    `doc`, `step`, `path`. `delete` puts `deleted` (batch puts `created` itself). The command's work is done by now:
    a failure here is a warning, never a change of its exit code."""
    global _depth
    _depth -= 1
    if _depth > 0 or code not in (0, 1):
        return
    try:
        _link(cmd, args)
    except Exception as e:  # noqa: BLE001 - e.g. a state file that no longer reads
        jsonout.warn(f"no step line: {type(e).__name__}: {e}")


def _link(cmd: str, args: argparse.Namespace) -> None:
    from dockitchen.engine.config import doc_paths
    from dockitchen.engine.steps import get_current
    docs = STEP_MAKING[cmd](args)
    if len(docs) != 1:
        return
    doc = docs[0]
    gone = not doc_paths(doc).state_file.exists()
    if cmd == "delete":
        jsonout.put(doc=doc, deleted=gone)
    if gone:
        return
    step = get_current(doc)
    path = step_folder(doc, step)
    url = step_url(doc, step)
    if url:
        print(f"open: {url}")
    print(f"step {step}: {path}")
    jsonout.put(doc=doc, step=step, path=path)
    if url:
        jsonout.put(url=url)


def step_url(doc: str, step: str) -> str | None:
    """The step's page in the single-user server running on this workspace (`<base>/docs/<doc>/steps/<step>`), or None
    when none runs (Step 2.5, Task 11: then the command's output stays as it was, byte for byte)."""
    from urllib.parse import quote
    try:
        from dockitchen.app.applink import app_link
        from dockitchen.workspace import current
        ws = current()
        base = app_link(Path(ws.root)) if ws is not None else None
    except Exception:  # noqa: BLE001 - the link is extra: nothing here may cost the step line
        return None
    if not base:
        return None
    return f"{base}/docs/{quote(doc, safe='')}/steps/{quote(step, safe='')}"
