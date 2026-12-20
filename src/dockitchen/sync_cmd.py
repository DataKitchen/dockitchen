"""`dockitchen sync [--pull | --push]`: bring the workspace's repo level with its remote (Step 2.5, Task 6).

Pull is `gitsync.before_change`: fast-forward, or when the branch has diverged, its local commits rebased onto the
upstream (a rebase that conflicts is undone and names the files); it never makes a merge commit. Push runs only when the
branch is ahead of its upstream and never forces (`gitsync.push_head`: a rejected push gets one rebase and one more
push). With neither flag it pulls, then pushes. Prints `pulled <n> commits` or `up to date`, then `pushed <n> commits`
or `nothing to push`. A workspace with no git remote, or a branch with no upstream, exits 2.

`--json` adds `branch`, `pulled`, `pushed` (commits moved by this run), `ahead` and `behind` (what is left after it,
against the last fetched upstream).
"""
from __future__ import annotations

import argparse
from pathlib import Path

from dockitchen import gitsync, jsonout
from dockitchen.workspace import WorkspaceError, workspace_root


def _count(root: Path, rng: str) -> int:
    p = gitsync._run(root, "rev-list", "--count", rng)
    return int(p.stdout.strip() or 0) if p.returncode == 0 else 0


def _plural(n: int) -> str:
    return f"{n} commit" + ("" if n == 1 else "s")


def _drift(root: Path) -> tuple[int, int]:
    """(ahead, behind) of HEAD against its upstream."""
    return _count(root, "@{u}..HEAD"), _count(root, "HEAD..@{u}")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen sync", description="Pull (rebasing local commits when the branch "
                                 "has diverged) and push the workspace's repo. With neither flag, both.")
    ap.add_argument("--pull", action="store_true", help="only pull")
    ap.add_argument("--push", action="store_true", help="only push (never forces)")
    a = ap.parse_args(argv)
    do_pull, do_push = a.pull or not a.push, a.push or not a.pull
    root = workspace_root()
    if gitsync._run(root, "rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
        raise WorkspaceError(f"{root} is not in a git repo: no remote; run dockitchen connect git")
    if not gitsync._run(root, "remote").stdout.split():
        raise WorkspaceError("no remote; connect one with dockitchen connect git")
    if gitsync._upstream(root) is None:
        raise WorkspaceError("no remote branch to follow: this branch has no upstream; "
                             "run git push -u <remote> <branch> once")
    branch = gitsync._run(root, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip() or "detached"
    pulled = pushed = 0
    try:
        if do_pull:
            before = gitsync._run(root, "rev-parse", "@{u}").stdout.strip()     # a rebase rewrites HEAD: count theirs
            gitsync.before_change(root, mode="auto", push=False)     # --push (or both) pushes below
            pulled = _count(root, before + "..@{u}") if before else 0
            print(f"pulled {_plural(pulled)}" if pulled else "up to date")
        if do_push:
            ahead, _ = _drift(root)
            if ahead:
                gitsync.push_head(root)
                pushed = ahead
                print(f"pushed {_plural(pushed)}")
            else:
                print("nothing to push")
    except gitsync.SyncError as e:
        raise WorkspaceError(jsonout.scrub(str(e))) from None
    ahead, behind = _drift(root)
    jsonout.put(branch=branch, pulled=pulled, pushed=pushed, ahead=ahead, behind=behind)
    return 0
