"""`dockitchen migrate [--dry-run] [--no-commit] [--message M] [<doc>...]`: bring documents to the 0.0.6 format.

`STEPS` run in order on each document. A step takes the document's name and returns whether it changed (or, in a dry
run, would change) anything; it never changes what is already in the new format, so a second run changes nothing.

- `to_state_yaml`: `writer.yaml` becomes `state.yaml` (the same bytes). A document with neither gets an empty
  `state.yaml` (`_require_doc` looks for it). A document holding both is refused by name; the others go on.
- `add_lock`: writes `recipe/lock.yaml` when it is missing. Nothing else under `recipe/` or `build/` is touched, and
  `recipe/locks.yaml` never is.
- `split_heads_and_user_state`: the state file's `current` becomes `main` in `heads.yaml` (the latest step when it has
  none, so `main` is pinned) and its `heads:` move there too; `current_md_sha` moves to the migrating person's
  `.state/<user>.yaml` (never committed: it is theirs); `last_step_id` is dropped; every other key stays. A
  `heads.yaml` a 0.0.6 command already wrote wins: the state file only loses the old keys.
- `untrack_generated`: `git rm --cached` on `current.md`, `current.html`, `current.files.json` and `graph.md` (each
  person's working copy, engine/current.py). The files stay on disk; the workspace's `.gitignore` should name them
  (`<docs>/*/current.*`, `<docs>/*/graph.md`, `<docs>/*/.state/`), or the next `git add -A` tracks them again.

The changes go into one commit through `gitsync.commit` (with `--message`, for example to add a trailer; none with
`--no-commit`, so the caller commits; the removals stay staged then). With removals to commit, other staged changes
refuse the commit (exit 2): the commit takes the whole index. `migrate` never pushes.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable

from dockitchen import jsonout
from dockitchen.engine.config import OLD_STATE, STATE, docs_root

MESSAGE = "Migrate to DocKitchen 0.0.6 document format"
OK, BAD = 0, 2


class Refused(Exception):
    """This document cannot be migrated as it is; the message says why and what to do."""


# What one run is doing: whether it is a dry run, every path it wrote or removed (for the commit), and every path it
# took out of the index only (`git rm --cached`: still on disk, committed as a removal).
_dry = False
_touched: list[Path] = []
_removed: list[Path] = []


def _root(doc: str) -> Path:
    return docs_root() / doc


def _touch(p: Path, index_only: bool = False) -> None:
    (_removed if index_only else _touched).append(p)


def check(doc: str) -> None:
    root = _root(doc)
    if (root / OLD_STATE).exists() and (root / STATE).exists():
        raise Refused(f"holds both {OLD_STATE} and {STATE}; keep one (merge what you need into {STATE}, "
                      f"delete {OLD_STATE}), then run migrate again")


def to_state_yaml(doc: str) -> bool:
    check(doc)
    root = _root(doc)
    old, new = root / OLD_STATE, root / STATE
    if new.exists():
        return False
    if _dry:
        return True
    new.write_bytes(old.read_bytes() if old.exists() else b"")
    _touch(new)
    if old.exists():
        old.unlink()
        _touch(old)
    return True


def add_lock(doc: str) -> bool:
    from dockitchen.engine import lockfile
    if lockfile.path(doc).exists():
        return False
    if not _dry:
        _touch(lockfile.write(doc))
    return True


SPLIT = ("current", "heads", "current_md_sha", "last_step_id")     # what leaves the state file


def split_heads_and_user_state(doc: str) -> bool:
    import yaml

    from dockitchen import identity
    from dockitchen.engine import heads
    from dockitchen.engine.config import state_file_for, write_state
    root = _root(doc)
    sf = state_file_for(root)
    state = (yaml.safe_load(sf.read_text()) or {}) if sf.is_file() else {}
    hp = heads.path(root)
    if hp.exists() and not any(k in state for k in SPLIT):
        return False
    if _dry:
        return True
    if not hp.exists():
        _touch(heads.write(root, {"main": state.get("current") or heads.main(root), "heads": state.get("heads")}))
    sha = state.get("current_md_sha")
    user = identity.user()
    mine = heads.user_state(root, user)
    if sha and not mine.get("current_md_sha"):
        heads.save_user_state(root, {**mine, "current_md_sha": sha}, user)     # not _touch-ed: never committed
    rest = {k: v for k, v in state.items() if k not in SPLIT}
    if rest != state:
        _touch(write_state(sf, yaml.safe_dump(rest, sort_keys=False) if rest else ""))
    return True


def untrack_generated(doc: str) -> bool:
    """Take the person's working copy (engine/current.py) out of git; the files stay on disk. A file the last commit
    still holds counts even when it already left the index (a run whose commit was refused), so a rerun commits it."""
    from dockitchen.engine.current import GENERATED
    root = _root(doc)
    if not root.is_dir():
        return False
    names = [n for n in GENERATED if _git(root, "ls-tree", "--name-only", "HEAD", "--", n).stdout.strip()
             or _git(root, "ls-files", "--error-unmatch", "--", n).returncode == 0]
    if not names:
        return False
    if _dry:
        return True
    indexed = [n for n in names if _git(root, "ls-files", "--error-unmatch", "--", n).returncode == 0]
    r = _git(root, "rm", "--cached", "-q", "--", *indexed) if indexed else None
    if r is not None and r.returncode != 0:
        raise Refused(f"git rm --cached failed: {r.stderr.strip()[-300:]}")
    for n in names:
        _touch(root / n, index_only=True)
    return True


STEPS: list[Callable[[str], bool]] = [to_state_yaml, add_lock, split_heads_and_user_state, untrack_generated]


def documents(root: Path) -> list[str]:
    """Every document folder: a recipe/seed.md, whatever state file it holds (or none)."""
    from dockitchen.engine.templates_lib import RESERVED
    if not root.is_dir():
        return []
    return sorted(d.name for d in root.iterdir() if d.is_dir() and d.name not in RESERVED
                  and not d.name.startswith((".", "_")) and (d / "recipe" / "seed.md").is_file())


def migrate_doc(doc: str) -> list[str]:
    """The names of the steps that changed this document (would change, in a dry run). Raises Refused."""
    check(doc)
    return [step.__name__ for step in STEPS if step(doc)]


def _git(root: Path, *args: str):
    from dockitchen import gitsync
    return gitsync._run(root, *args)


def _commit_paths(root: Path) -> list[str]:
    """The touched paths git can commit: present ones, and removed ones git tracks. Relative to `root`."""
    out = []
    for p in dict.fromkeys(p for p in _touched if p not in _removed):
        rel = p.relative_to(root).as_posix()
        if p.exists() or _git(root, "ls-files", "--", rel).stdout.strip():
            out.append(rel)
    return out


def _refuse_other_staged(root: Path, names: list[str]) -> None:
    """Before anything is written: when a document's working copy would leave git, the commit takes the whole index
    (gitsync.commit), so changes already staged refuse the run here, while nothing has changed yet and a rerun after
    unstaging does everything again."""
    global _dry
    from dockitchen.engine.cli import BadInput
    staged = [f for f in _git(root, "diff", "--cached", "--name-only").stdout.split("\n") if f]
    if not staged:
        return
    _dry = True
    try:
        untrack = any(untrack_generated(d) for d in names)
    finally:
        _dry = False
    if untrack:
        raise BadInput(f"other changes are staged ({', '.join(staged[:5])}); commit or unstage them, "
                       f"then run migrate again (nothing was changed)")


def cmd_migrate(args) -> int:
    global _dry, _touched, _removed
    from dockitchen import gitsync
    from dockitchen.engine.cli import BadInput
    root = docs_root()
    known = documents(root)
    names = list(dict.fromkeys(args.docs)) if args.docs else known
    unknown = [n for n in names if n not in known]
    if unknown:
        raise BadInput(f"no document {', '.join(map(repr, unknown))} under {root}")
    in_git = _git(root, "rev-parse", "--is-inside-work-tree").stdout.strip() == "true"
    if not args.dry_run and in_git:
        try:
            gitsync.before_change(root)
        except gitsync.SyncError as e:
            raise BadInput(str(e))
    if not args.dry_run and not args.no_commit and in_git:
        _refuse_other_staged(root, names)
    _dry, _touched, _removed = args.dry_run, [], []
    changed, refused = [], []
    try:
        for doc in names:
            try:
                did = migrate_doc(doc)
            except Refused as e:
                refused.append(doc)
                print(f"refused {doc}: {e}")
                continue
            if did:
                changed.append(doc)
                print(f"{doc}: {', '.join(did)}")
        touched = _commit_paths(root) if in_git and not args.dry_run else []
        removed = [p.relative_to(root).as_posix() for p in dict.fromkeys(_removed)]
    finally:
        _dry = False
    if args.dry_run:
        print(f"{len(changed)} documents would change; nothing written (dry run)")
    else:
        print(f"{len(changed)} documents changed")
        if (touched or removed) and args.no_commit:
            print("not committed (--no-commit)")
        elif touched or removed:
            try:
                sha = gitsync.commit(root, touched, args.message or MESSAGE, removed=removed)
            except gitsync.SyncError as e:
                raise BadInput(str(e))
            print(f"committed {sha[:7]}; not pushed (migrate never pushes)")
        if changed and not in_git:
            print(f"{root} is not in a git repo; nothing committed")
    jsonout.put(changed=changed, refused=refused, dry_run=bool(args.dry_run))
    if refused:
        print(f"{len(refused)} refused: {', '.join(refused)}", file=sys.stderr)
        return BAD
    return OK


def add_parser(sub) -> None:
    p = sub.add_parser("migrate", help="bring documents to the 0.0.6 format (state.yaml, recipe/lock.yaml, heads.yaml, "
                       "current.* and graph.md out of git); one commit")
    p.add_argument("docs", nargs="*", metavar="doc", help="only these documents (default: every document)")
    p.add_argument("--dry-run", action="store_true", help="say what would change; write nothing")
    p.add_argument("--no-commit", action="store_true", help="change the files but leave the commit to you")
    p.add_argument("--message", "-m", help=f"the commit message (default: {MESSAGE!r})")
    p.set_defaults(fn=cmd_migrate)
