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

The changes go into one commit through `gitsync.commit` (with `--message`, for example to add a trailer; none with
`--no-commit`, so the caller commits). `migrate` never pushes.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable

from dockitchen.engine.config import OLD_STATE, STATE, docs_root

MESSAGE = "Migrate to DocKitchen 0.0.6 document format"
OK, BAD = 0, 2


class Refused(Exception):
    """This document cannot be migrated as it is; the message says why and what to do."""


# What one run is doing: whether it is a dry run, and every path it wrote or removed (for the commit).
_dry = False
_touched: list[Path] = []


def _root(doc: str) -> Path:
    return docs_root() / doc


def _touch(p: Path) -> None:
    _touched.append(p)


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


STEPS: list[Callable[[str], bool]] = [to_state_yaml, add_lock, split_heads_and_user_state]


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
    for p in dict.fromkeys(_touched):
        rel = p.relative_to(root).as_posix()
        if p.exists() or _git(root, "ls-files", "--", rel).stdout.strip():
            out.append(rel)
    return out


def cmd_migrate(args) -> int:
    global _dry, _touched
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
    _dry, _touched = args.dry_run, []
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
    finally:
        _dry = False
    if args.dry_run:
        print(f"{len(changed)} documents would change; nothing written (dry run)")
    else:
        print(f"{len(changed)} documents changed")
        if touched and args.no_commit:
            print("not committed (--no-commit)")
        elif touched:
            try:
                sha = gitsync.commit(root, touched, args.message or MESSAGE)
            except gitsync.SyncError as e:
                raise BadInput(str(e))
            print(f"committed {sha[:7]}; not pushed (migrate never pushes)")
        if changed and not in_git:
            print(f"{root} is not in a git repo; nothing committed")
    if refused:
        print(f"{len(refused)} refused: {', '.join(refused)}", file=sys.stderr)
        return BAD
    return OK


def add_parser(sub) -> None:
    p = sub.add_parser("migrate", help="bring documents to the 0.0.6 format (state.yaml, recipe/lock.yaml, heads.yaml); one commit")
    p.add_argument("docs", nargs="*", metavar="doc", help="only these documents (default: every document)")
    p.add_argument("--dry-run", action="store_true", help="say what would change; write nothing")
    p.add_argument("--no-commit", action="store_true", help="change the files but leave the commit to you")
    p.add_argument("--message", "-m", help=f"the commit message (default: {MESSAGE!r})")
    p.set_defaults(fn=cmd_migrate)
