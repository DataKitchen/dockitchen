"""How DocKitchen commits, pulls and pushes a workspace's git repo.

The workspace file's `git: {sync: manual|auto}` decides (default manual). The file that counts is the nearest
`dockitchen.workspace.yaml` at or above the repo's folder; with none, sync is manual.

- `before_change(root)`: with `auto` and an upstream, `git pull --ff-only` before a change is written.
- `commit(root, paths, message)`: commits exactly these paths with the user's own git identity. When
  `$DOCKITCHEN_REQUESTED_BY` is set (or `requested_by` is given), the message ends with `Requested-by: <value>`.
- `after_commit(root, sha)`: with `auto`, pushes, but only when the one commit ahead of the upstream is `sha`. Other
  local commits are never pushed for the user. A rejected push gets a fetch, one `pull --rebase --autostash` (refused
  when the incoming commits change a file with uncommitted changes, or anything is staged) and one more push; never
  `--force`. With no upstream it prints `no upstream; not pushed` and does not fail.
- `drop_generated(root)`: the engine's generated Library files go back to HEAD before a pull (and, for those the
  incoming commits change, before that rebase); the next step command rebuilds them.
- `DOCKITCHEN_SYNC=manual` in the environment makes the mode manual whatever the workspace file says: it is set for
  every `dockitchen` process another one starts (publish --pending's add/publish/drop, `ci`'s replay, `test --live`),
  so only the outermost command syncs.
- `changed(root, paths)`: the paths among these with uncommitted changes (staged, unstaged or untracked).
- `pull_ff(root)` and `push_head(root)`: the pull before and the one push after a batch of commits (`dockitchen
  publish --pending`). Both raise SyncError naming the repo; a rejected push gets one `pull --rebase` and one more
  push, never `--force`.
- `lock(root)`: one lock per clone (`<git dir>/dockitchen-sync.lock`), held around each pull and each commit+push
  of a step command, a comment, a claim and a publish request, never across a model run, so two of them in one clone
  (an MCP comment while a job's step runs) never meet in git's index. It is re-entrant in a process, and a process
  started while its parent holds it ($DOCKITCHEN_GIT_LOCK names the lock file) does not wait for it.
"""
from __future__ import annotations

import contextlib
import os
import re
import subprocess
from pathlib import Path

from dockitchen import portable

ENV_REQUESTED_BY = "DOCKITCHEN_REQUESTED_BY"
ENV_SYNC = "DOCKITCHEN_SYNC"        # `manual` forces manual (nested dockitchen processes)
NO_UPSTREAM = "no upstream; not pushed"
ENV_LOCK = "DOCKITCHEN_GIT_LOCK"    # the lock file a parent process holds (lock); its children do not wait for it
LOCK_FILE = "dockitchen-sync.lock"
_held: dict[str, int] = {}          # lock file -> how deep this process holds it


class SyncError(RuntimeError):
    """A pull or commit failed; the message says where and what to do."""


def _run(root: Path | str, *args: str) -> subprocess.CompletedProcess:
    """git in `root`. Tests wrap this to see every git command gitsync runs."""
    return subprocess.run([portable.exe("git"), "-C", str(root), *args], capture_output=True, text=True)


def _err(p: subprocess.CompletedProcess) -> str:
    """git's message on one line: hints dropped, the last 300 characters, secrets scrubbed (a remote URL may carry a
    token, and this text reaches warnings, MCP results and job logs)."""
    from dockitchen import jsonout
    lines = [ln.strip() for ln in (p.stderr or p.stdout).splitlines() if ln.strip() and not ln.startswith("hint:")]
    return jsonout.scrub(" ".join(lines))[-300:]


@contextlib.contextmanager
def lock(root: Path | str | None):
    """Hold the clone's sync lock (`<git dir>/dockitchen-sync.lock`) for the `with` block; waits for another holder.
    Outside a git repo (or `root` None) it holds nothing. Re-entrant: a process that holds it, or one started by a
    process that holds it ($DOCKITCHEN_GIT_LOCK), goes straight in. Never hold it across a model run."""
    gd = _run(root, "rev-parse", "--absolute-git-dir") if root is not None and Path(root).is_dir() else None
    if gd is None or gd.returncode != 0 or not gd.stdout.strip():
        yield
        return
    f = str(Path(gd.stdout.strip()) / LOCK_FILE)
    if _held.get(f) or os.environ.get(ENV_LOCK) == f:
        _held[f] = _held.get(f, 0) + 1
        try:
            yield
        finally:
            _held[f] -= 1
        return
    with portable.file_lock(Path(f)):
        _held[f] = 1
        before = os.environ.get(ENV_LOCK)
        os.environ[ENV_LOCK] = f
        try:
            yield
        finally:
            _held[f] = 0
            if before is None:
                os.environ.pop(ENV_LOCK, None)
            else:
                os.environ[ENV_LOCK] = before


def sync_mode(root: Path | str) -> str:
    """`manual` or `auto`: the `git.sync` of the nearest workspace file at or above `root` (manual when none, or when
    $DOCKITCHEN_SYNC is `manual`). Pass a document's folder to get that document's mode (Design call 9)."""
    if os.environ.get(ENV_SYNC, "").strip().lower() == "manual":
        return "manual"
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


def changed(root: Path | str, paths: list) -> list[str]:
    """The paths among `paths` (and under them) with uncommitted changes, as git names them from `root`: staged,
    unstaged or untracked, ignored files left out. [] when none."""
    if not paths:
        return []
    p = _run(root, "status", "--porcelain", "-z", "--untracked-files=all", "--", *[str(x) for x in paths])
    if p.returncode != 0:
        raise SyncError(f"git status failed: {_err(p)}")
    out, parts = [], p.stdout.split("\0")
    i = 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        out.append(entry[3:])
        if entry[0] in "RC":        # a rename or copy: the next field is its old name
            i += 1
    return out


def _generated(root) -> list[str]:
    """The engine's generated files (library.generated: the Library page, its data.json and files.json) that are
    tracked in `root`'s repo, as paths from its top. [] outside a workspace or when there are none."""
    try:
        from dockitchen import library
        paths = library.generated()
    except Exception:  # noqa: BLE001 - no workspace, no Library: nothing generated to put back
        return []
    top = _run(root, "rev-parse", "--show-toplevel").stdout.strip()
    if not top:
        return []
    out = []
    for f in paths:
        try:
            rel = (Path(f).parent.resolve() / Path(f).name).relative_to(Path(top).resolve()).as_posix()
        except ValueError:
            continue
        if _run(root, "ls-files", "--error-unmatch", "--", rel).returncode == 0:
            out.append(rel)
    return out


def drop_generated(root: Path | str, only: set[str] | None = None) -> list[str]:
    """Put the engine's generated files (_generated) that have local changes back to HEAD, so they never block a
    pull or a rebase: the next step command writes them again. `only`: just these (the ones the incoming commits
    change). Never touches any other file. The paths put back."""
    out = []
    for rel in _generated(root):
        if only is not None and rel not in only:
            continue
        if _run(root, "diff", "--quiet", "HEAD", "--", rel).returncode != 0:
            if _run(root, "checkout", "HEAD", "--", rel).returncode == 0:
                out.append(rel)
    return out


def before_change(root: Path | str, mode: str | None = None) -> None:
    """With sync `auto` (`mode`, else sync_mode(root)), bring the checkout up to date (`pull --ff-only`) before
    writing; SyncError when it fails. The engine's generated Library files are put back to HEAD first
    (drop_generated): the command rebuilds them, and a stale local copy must not block the pull."""
    if (mode or sync_mode(root)) != "auto" or _upstream(root) is None:     # no upstream: nothing to pull from
        return
    drop_generated(root)
    p = _run(root, "pull", "--ff-only")
    if p.returncode != 0:
        raise SyncError(f"pull failed: {_err(p)}; resolve it in {root} (git status; when the branch has diverged, "
                        f"git pull --rebase --autostash, then git push), then retry")


def commit(root: Path | str, paths: list, message: str, requested_by: str | None = None,
           removed: list | tuple = ()) -> str:
    """Commit exactly `paths` (added first, so new files count) and return the new commit's full sha.
    `removed`: paths already taken out of the index (`git rm --cached`) that stay on disk. A path commit would add
    them back, so with any, the commit takes the whole index, and other staged changes refuse it (SyncError)."""
    who = requested_by if requested_by is not None else os.environ.get(ENV_REQUESTED_BY)
    if who and re.search(r"[\x00-\x1f\x7f]", who):
        raise ValueError("the requested-by value holds a control character")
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
    staged = _index(root, rels) if rels else None
    if rels:
        a = _run(root, "add", "-A", "--", *rels)
        if a.returncode != 0:
            _restore_index(root, rels, staged)
            raise SyncError(f"git add failed: {_err(a)}")
    if gone:
        c = _run(root, "commit", "-m", message)
    else:
        c = _run(root, "commit", "-m", message, "--", *rels)
    if c.returncode != 0:          # e.g. a pre-commit hook refused it: our paths are staged as they were before
        if rels:
            _restore_index(root, rels, staged)
        raise SyncError(f"git commit failed: {_err(c)}")
    return _run(root, "rev-parse", "HEAD").stdout.strip()


def _index(root, rels: list[str]) -> list[str] | None:
    """The index entries under `rels` (`git ls-files -s` lines), or None when git cannot list them."""
    p = _run(root, "ls-files", "-s", "-z", "--", *rels)
    return [e for e in p.stdout.split("\0") if e] if p.returncode == 0 else None


def _restore_index(root, rels: list[str], entries: list[str] | None) -> None:
    """Put the index entries under `rels` back as `entries` (from _index before `git add`): a failed commit leaves
    nothing of ours staged that was not staged before. The working tree is not touched."""
    if entries is None:
        return
    now = _index(root, rels) or []
    before = {e.split("\t", 1)[1] for e in entries}
    for e in now:
        name = e.split("\t", 1)[1]
        if name not in before:
            _run(root, "update-index", "--force-remove", "--", name)
    if entries:
        subprocess.run([portable.exe("git"), "-C", str(root), "update-index", "-z", "--index-info"],
                       input="\0".join(entries) + "\0", capture_output=True, text=True)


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
        problem = _rebase_for_retry(root, remote)
        if problem:
            return {"pushed": False, "push_error": problem}
        p = _run(root, "push", remote, f"HEAD:{merge}")
    if p.returncode != 0:
        return {"pushed": False, "push_error": f"push rejected twice: {_err(p)}; the commit is local. Push it from "
                                               f"{root} (git pull --rebase --autostash, then git push)"}
    return {"pushed": True}


def _rebase_for_retry(root, remote: str) -> str | None:
    """After a rejected push: fetch, put back generated files the incoming commits change (drop_generated), then
    `pull --rebase --autostash`, so other uncommitted changes (the Library a step rebuilt, a person's own edits)
    neither stop the rebase nor get lost. It refuses before rebasing when the incoming commits change a file that
    has uncommitted changes here, or when anything is staged (autostash would unstage it). Never `--force`. None when the branch is rebased; else why not (the commit stays
    local, the working tree as it was)."""
    f = _run(root, "fetch", remote)
    if f.returncode != 0:
        return f"push rejected and fetch failed: {_err(f)}; the commit is local. Resolve it in {root}, then push"
    incoming = set(_lines(_run(root, "diff", "--name-only", "HEAD...@{u}")))
    drop_generated(root, only=incoming)
    clash = sorted(set(_lines(_run(root, "diff", "--name-only", "HEAD"))) & incoming)
    if clash:
        return (f"push rejected, and the new commits there change files that have uncommitted changes in {root} "
                f"({', '.join(clash[:5])}); nothing was rebased and the commit is local. Commit or set those changes "
                f"aside, then git pull --rebase --autostash and git push")
    staged = _lines(_run(root, "diff", "--cached", "--name-only"))
    if staged:          # --autostash would put them back unstaged: leave the person's staging exactly as it is
        return (f"push rejected, and other changes are staged in {root} ({', '.join(staged[:5])}); nothing was "
                f"rebased and the commit is local. Commit or unstage them, then git pull --rebase --autostash and git "
                f"push")
    stash = _run(root, "rev-parse", "-q", "--verify", "refs/stash").stdout.strip()
    r = _run(root, "pull", "--rebase", "--autostash")
    if r.returncode != 0:
        _run(root, "rebase", "--abort")
        return (f"push rejected and pull --rebase failed: {_err(r)}; the commit is local. Resolve it in {root} "
                f"(git status), then push")
    unmerged = _lines(_run(root, "diff", "--name-only", "--diff-filter=U"))
    left = _run(root, "rev-parse", "-q", "--verify", "refs/stash").stdout.strip()
    if unmerged or left != stash:
        where = f" ({', '.join(unmerged[:5])} now have conflicts)" if unmerged else ""
        kept = f"; they are kept in the stash entry {left[:12]} (git stash list)" if left and left != stash else ""
        return (f"push rejected; after pull --rebase in {root} the uncommitted changes could not be put back{where}"
                f"{kept}. Nothing was pushed and the commit is local. Resolve the conflicts, then push")
    return None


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


def after_commit(root: Path | str, sha: str, explicit: bool = False, mode: str | None = None) -> bool:
    """After `commit`: push it when sync is `auto` (`mode`, else sync_mode(root)) or `explicit` (`dockitchen commit
    --push`). Prints `pushed <sha7>` or the reason it did not push (under --json also a warning); puts `pushed`;
    returns whether it pushed."""
    from dockitchen import jsonout
    if not explicit and (mode or sync_mode(root)) != "auto":
        jsonout.put(pushed=False)
        return False
    out = push_own(root, sha)
    said(out)
    if out["pushed"]:
        print(f"pushed {sha[:7]}")
    jsonout.put(pushed=out["pushed"])
    return out["pushed"]


def said(out: dict) -> None:
    """push_own's reason for not pushing: one line, and under --json a warning too (the command still exits 0)."""
    from dockitchen import jsonout
    if out["pushed"]:
        return
    print(out["push_error"])
    if jsonout.active():
        jsonout.warn(out["push_error"])
