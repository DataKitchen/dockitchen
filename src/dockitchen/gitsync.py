"""How DocKitchen commits, pulls and pushes a workspace's git repo.

The workspace file's `git: {sync: manual|auto}` decides (default manual). The file that counts is the nearest
`dockitchen.workspace.yaml` at or above the repo's folder; with none, sync is manual.

- `before_change(root)`: with `auto` and an upstream, `git pull --ff-only` before a change is written.
- `commit(root, paths, message)`: commits exactly these paths with the user's own git identity. When
  `$DOCKITCHEN_REQUESTED_BY` is set (or `requested_by` is given), the message ends with `Requested-by: <value>`.
- `after_commit(root, sha)`: with `auto`, pushes, but only when the one commit ahead of the upstream is `sha`. Other
  local commits are never pushed for the user. A rejected push gets one `pull --rebase` and one more push; never
  `--force`. With no upstream it prints `no upstream; not pushed` and does not fail.
- `pull_ff(root)` and `push_head(root)`: the pull before and the one push after a batch of commits (`dockitchen
  publish --pending`). Both raise SyncError naming the repo; a rejected push gets one `pull --rebase` and one more
  push, never `--force`.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from dockitchen import portable

ENV_REQUESTED_BY = "DOCKITCHEN_REQUESTED_BY"
NO_UPSTREAM = "no upstream; not pushed"


class SyncError(RuntimeError):
    """A pull or commit failed; the message says where and what to do."""


def _run(root: Path | str, *args: str) -> subprocess.CompletedProcess:
    """git in `root`. Tests wrap this to see every git command gitsync runs."""
    return subprocess.run([portable.exe("git"), "-C", str(root), *args], capture_output=True, text=True)


def _err(p: subprocess.CompletedProcess) -> str:
    """git's message on one line: hints dropped, the last 300 characters."""
    lines = [ln.strip() for ln in (p.stderr or p.stdout).splitlines() if ln.strip() and not ln.startswith("hint:")]
    return " ".join(lines)[-300:]


def sync_mode(root: Path | str) -> str:
    """`manual` or `auto`: the `git.sync` of the nearest workspace file at or above `root` (manual when none)."""
    import yaml
    from dockitchen.workspace import FILE, WorkspaceError, _git
    start = Path(root).resolve()
    for d in (start, *start.parents):
        f = d / FILE
        if f.is_file():
            try:
                data = yaml.safe_load(f.read_text()) or {}
            except (OSError, yaml.YAMLError) as e:
                raise WorkspaceError(f"{f}: {e}") from None
            return _git(data if isinstance(data, dict) else {})["sync"]
    return "manual"


def before_change(root: Path | str) -> None:
    """With sync `auto`, bring the checkout up to date (`pull --ff-only`) before writing; SyncError when it fails."""
    if sync_mode(root) != "auto" or _upstream(root) is None:     # no upstream: nothing to pull from
        return
    p = _run(root, "pull", "--ff-only")
    if p.returncode != 0:
        raise SyncError(f"pull failed: {_err(p)}; resolve it in {root} (git status), then retry")


def commit(root: Path | str, paths: list, message: str, requested_by: str | None = None,
           removed: list | tuple = ()) -> str:
    """Commit exactly `paths` (added first, so new files count) and return the new commit's full sha.
    `removed`: paths already taken out of the index (`git rm --cached`) that stay on disk. A path commit would add
    them back, so with any, the commit takes the whole index, and other staged changes refuse it (SyncError)."""
    who = requested_by if requested_by is not None else os.environ.get(ENV_REQUESTED_BY)
    if who and who.strip():
        message = message.rstrip("\n") + f"\n\nRequested-by: {who.strip()}"
    rels = [str(p) for p in paths]
    gone = [str(p) for p in removed]
    if not rels and not gone:
        raise SyncError("nothing to commit: no paths given")
    if gone:      # checked before staging anything of ours, so a refused commit leaves the index as it was
        prefix = _run(root, "rev-parse", "--show-prefix").stdout.strip()
        mine = {prefix + r.rstrip("/") for r in rels + gone}
        staged = _run(root, "diff", "--cached", "--name-only").stdout.split("\n")
        other = sorted(f for f in staged if f and f not in mine and not any(f.startswith(m + "/") for m in mine))
        if other:
            raise SyncError(f"other changes are staged ({', '.join(other[:5])}); commit or unstage them, then retry")
    if rels:
        a = _run(root, "add", "-A", "--", *rels)
        if a.returncode != 0:
            raise SyncError(f"git add failed: {_err(a)}")
    if gone:
        c = _run(root, "commit", "-m", message)
    else:
        c = _run(root, "commit", "-m", message, "--", *rels)
    if c.returncode != 0:
        raise SyncError(f"git commit failed: {_err(c)}")
    return _run(root, "rev-parse", "HEAD").stdout.strip()


def _upstream(root) -> tuple[str, str] | None:
    """(remote, branch ref) the current branch tracks, or None."""
    branch = _run(root, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()
    if not branch:
        return None
    remote = _run(root, "config", f"branch.{branch}.remote").stdout.strip()
    merge = _run(root, "config", f"branch.{branch}.merge").stdout.strip()
    if not remote or not merge or _run(root, "rev-parse", "-q", "--verify", "@{u}").returncode != 0:
        return None
    return remote, merge


def push_own(root: Path | str, sha: str) -> dict:
    """Push `sha` when it is the only commit ahead of the upstream. {"pushed": bool[, "push_error": text]}; prints
    nothing (callers whose stdout is JSON use this)."""
    up = _upstream(root)
    if up is None:
        return {"pushed": False, "push_error": NO_UPSTREAM}
    remote, merge = up
    ahead = _run(root, "rev-list", "@{u}..HEAD")
    shas = ahead.stdout.split() if ahead.returncode == 0 else None
    full = _run(root, "rev-parse", sha).stdout.strip() or sha
    if shas != [full]:
        others = len([s for s in shas or [] if s != full])
        return {"pushed": False, "push_error": f"not pushed: {others} other commits are waiting; push them yourself"}
    p = _run(root, "push", remote, f"HEAD:{merge}")
    if p.returncode != 0:                          # rejected: someone pushed first. Rebase once, push once more.
        if _run(root, "pull", "--rebase").returncode != 0:
            _run(root, "rebase", "--abort")
            return {"pushed": False, "push_error": f"push rejected and pull --rebase failed: {_err(p)}; "
                                                   f"resolve it in {root} (git status), then push"}
        p = _run(root, "push", remote, f"HEAD:{merge}")
    if p.returncode != 0:
        return {"pushed": False, "push_error": _err(p)}
    return {"pushed": True}


def pull_ff(root: Path | str) -> None:
    """`git pull --ff-only` (no upstream: nothing to pull, no-op). SyncError naming the repo when it fails: the
    branch has diverged from the remote, or local changes are in the way."""
    if _upstream(root) is None:
        return
    p = _run(root, "pull", "--ff-only")
    if p.returncode != 0:
        raise SyncError(f"pull --ff-only failed in {root}: {_err(p)}; the branch has diverged from its upstream or "
                        f"local changes are in the way. Resolve it there (git status), then retry")


def _lines(p: subprocess.CompletedProcess) -> list[str]:
    return [ln for ln in p.stdout.split("\n") if ln.strip()] if p.returncode == 0 else []


def push_head(root: Path | str) -> str:
    """Push the current branch to its upstream: `"pushed"`, or NO_UPSTREAM when it has none. A rejected push gets
    one `pull --rebase` and one more push; never `--force`. Uncommitted changes are stashed for the rebase and put
    back (`--autostash`), but only when the incoming commits touch none of the files they change: otherwise it
    refuses before rebasing, so the repo is never left half-merged. SyncError naming the repo when the retry cannot
    be made or fails: the commits stay local."""
    up = _upstream(root)
    if up is None:
        return NO_UPSTREAM
    remote, merge = up
    p = _run(root, "push", remote, f"HEAD:{merge}")
    if p.returncode == 0:
        return "pushed"
    f = _run(root, "fetch", remote)
    if f.returncode != 0:
        raise SyncError(f"push to {remote} was rejected and fetch failed in {root}: {_err(f)}; the commits are local")
    dirty = set(_lines(_run(root, "diff", "--name-only", "HEAD")))
    clash = sorted(dirty & set(_lines(_run(root, "diff", "--name-only", "HEAD...@{u}"))))
    if clash:
        raise SyncError(f"push to {remote} was rejected, and the new commits there change files that have uncommitted "
                        f"changes in {root} ({', '.join(clash[:5])}); nothing was rebased and the commits are local. "
                        f"Commit or set those changes aside, then git pull --rebase and git push")
    stash = _run(root, "rev-parse", "-q", "--verify", "refs/stash").stdout.strip()
    r = _run(root, "pull", "--rebase", "--autostash")
    if r.returncode != 0:
        _run(root, "rebase", "--abort")
        raise SyncError(f"push to {remote} was rejected and pull --rebase failed in {root}: {_err(r)}; the commits "
                        f"are local. Resolve it there (git status), then push")
    unmerged = _lines(_run(root, "diff", "--name-only", "--diff-filter=U"))
    left = _run(root, "rev-parse", "-q", "--verify", "refs/stash").stdout.strip()
    if unmerged or left != stash:
        where = f" ({', '.join(unmerged[:5])} now have conflicts)" if unmerged else ""
        kept = f"; they are kept in the stash entry {left[:12]} (git stash list)" if left and left != stash else ""
        raise SyncError(f"push to {remote} was rejected; after pull --rebase in {root} the uncommitted changes could "
                        f"not be put back{where}{kept}. Nothing was pushed and the commits are local. Resolve the "
                        f"conflicts, drop that stash entry once its changes are back, then push")
    p = _run(root, "push", remote, f"HEAD:{merge}")
    if p.returncode != 0:
        raise SyncError(f"push to {remote} was rejected twice in {root}: {_err(p)}; the commits are local. Push "
                        f"them from there (git pull --rebase, then git push)")
    return "pushed"


def after_commit(root: Path | str, sha: str, explicit: bool = False) -> bool:
    """After `commit`: push it when sync is `auto` (or `explicit`, for `dockitchen commit --push`). Prints one line
    when it does not push; returns whether it pushed."""
    if not explicit and sync_mode(root) != "auto":
        return False
    out = push_own(root, sha)
    print(f"pushed {sha[:7]}" if out["pushed"] else out["push_error"])
    return out["pushed"]
