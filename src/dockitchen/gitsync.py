"""How DocKitchen commits, pulls and pushes a workspace's git repo.

The workspace file's `git: {sync: manual|auto}` decides (default manual). The file that counts is the nearest
`dockitchen.workspace.yaml` at or above the repo's folder; with none, sync is manual.

- `before_change(root)`: with `auto` and an upstream, `git fetch` then `merge --ff-only` before a change is
  written (a fetch that fails stops there). When that stops because the branch has diverged (the remote has commits
  this clone lacks, and this clone has commits the remote lacks), the local commits are rebased onto the upstream
  (`--autostash`) and the command goes on. A rebase that conflicts is undone (the clone exactly as it was) and fails
  naming the conflicting paths. On a server ($DOCKITCHEN_SERVER) the commits the upstream lacks are then pushed, so a
  clone that fell behind catches up.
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
- `pull_ff(root)` and `push_head(root)`: the pull before (rebasing a diverged branch as before_change does) and the
  one push after a batch of commits (`dockitchen publish --pending`). Both raise SyncError naming the repo; a rejected push gets one `pull --rebase` and one more
  push, never `--force`.
- `lock(root)`: one lock per clone (`<git dir>/dockitchen-sync.lock`), held around each pull and each commit+push
  of a step command, a comment, a claim and a publish request, never across a model run, so two of them in one clone
  (an MCP comment while a job's step runs) never meet in git's index. A thread holds it, not a process: another
  thread of the same server waits for it like another process does. It is re-entrant in the thread that holds it,
  and a process that thread starts with portable.dockitchen_env (child_env: $DOCKITCHEN_GIT_LOCK names the lock
  file in that child's own environment) does not wait for it. os.environ is never changed.
- `failures(root)`: on a server, a push that was refused and a pull that could not be rebased are written to
  `<git dir>/dockitchen-sync-failed.json` ({"push"|"pull": the reason}); the next success of the same kind takes its
  entry out. The server reads it to send `git_sync_failed` once per distinct failure.
"""
from __future__ import annotations

import contextlib
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from dockitchen import portable

ENV_REQUESTED_BY = "DOCKITCHEN_REQUESTED_BY"
ENV_SYNC = "DOCKITCHEN_SYNC"        # `manual` forces manual (nested dockitchen processes)
NO_UPSTREAM = "no upstream; not pushed"
ENV_LOCK = "DOCKITCHEN_GIT_LOCK"    # the lock files a parent's thread holds (lock; os.pathsep between them)
LOCK_FILE = "dockitchen-sync.lock"
FAILED_FILE = "dockitchen-sync-failed.json"     # in the git dir: the server's push and pull failures (failures)
ENV_SERVER = "DOCKITCHEN_SERVER"    # `1` in a server and in the workers it starts
_local = threading.local()          # .held: lock file -> how deep this thread holds it
_guard = threading.Lock()
_in_process: dict[str, threading.Lock] = {}    # lock file -> the lock the threads of this process take first


class SyncError(RuntimeError):
    """A pull or commit failed; the message says where and what to do."""


def _run(root: Path | str, *args: str) -> subprocess.CompletedProcess:
    """git in `root`. Tests wrap this to see every git command gitsync runs. A command that makes commits gets an
    identity when git has none (identity.commit_env)."""
    from dockitchen import identity
    return subprocess.run([portable.exe("git"), "-C", str(root), *args], capture_output=True, text=True,
                          env=identity.git_env(root, args))


def _err(p: subprocess.CompletedProcess) -> str:
    """git's message on one line: hints dropped, the last 300 characters, secrets scrubbed (a remote URL may carry a
    token, and this text reaches warnings, MCP results and job logs)."""
    from dockitchen import jsonout
    lines = [ln.strip() for ln in (p.stderr or p.stdout).splitlines() if ln.strip() and not ln.startswith("hint:")]
    return jsonout.scrub(" ".join(lines))[-300:]


def _first(p: subprocess.CompletedProcess) -> str:
    """git's first line of error for an alert (secrets scrubbed): for a refused push, the remote's own reason (its
    `remote:` lines). git's own `To <remote url>`, `error: failed to push` and `hint:` lines are never it: they
    carry the remote's address and no reason (sitepush._err keeps the same rule)."""
    from dockitchen import jsonout
    lines = [ln.strip() for ln in (p.stderr or p.stdout).splitlines() if ln.strip()]
    lines = [ln for ln in lines if not ln.startswith(("hint:", "To ", "error: failed to push"))]
    said = [x for x in (ln.removeprefix("remote:").strip() for ln in lines if ln.startswith("remote:")) if x]
    pick = " ".join(said) if said else (lines[0] if lines else "")
    return jsonout.scrub(pick)[:300]


def _depths() -> dict[str, int]:
    held = getattr(_local, "held", None)
    if held is None:
        held = _local.held = {}
    return held


def _inherited(f: str) -> bool:
    """Was this process started by a thread that holds `f` ($DOCKITCHEN_GIT_LOCK in its environment from the start:
    lock never sets it in os.environ)?"""
    return f in os.environ.get(ENV_LOCK, "").split(os.pathsep)


def held(f: str) -> bool:
    """Does this thread hold lock file `f` (or did the process that started this one lend it)?"""
    return bool(_depths().get(f)) or _inherited(f)


def child_env(env: dict) -> dict:
    """`env` for a process this thread starts: $DOCKITCHEN_GIT_LOCK names the lock files this thread holds (plus
    any this process was lent), so the child goes straight in; with none it is taken out, so a child of a thread
    that holds nothing waits like any other process. portable.dockitchen_env applies it to every dockitchen child."""
    files = [f for f, n in _depths().items() if n > 0]
    files += [f for f in os.environ.get(ENV_LOCK, "").split(os.pathsep) if f and f not in files]
    out = dict(env)
    if files:
        out[ENV_LOCK] = os.pathsep.join(files)
    else:
        out.pop(ENV_LOCK, None)
    return out


def lock_file(root: Path | str | None) -> str | None:
    """The clone's sync lock file (`<git dir>/dockitchen-sync.lock`); None outside a git repo (or `root` None)."""
    gd = _run(root, "rev-parse", "--absolute-git-dir") if root is not None and Path(root).is_dir() else None
    if gd is None or gd.returncode != 0 or not gd.stdout.strip():
        return None
    return str(Path(gd.stdout.strip()) / LOCK_FILE)


@contextlib.contextmanager
def hold(f: str, wait: float | None = None):
    """Hold lock file `f` for the `with` block, waiting for another thread of this process first, then for another
    process (the file lock); yields True once held. With `wait` (seconds), gives up after it and yields False.
    Re-entrant in the thread that holds it, and in a process lent it ($DOCKITCHEN_GIT_LOCK)."""
    depths = _depths()
    if held(f):
        depths[f] = depths.get(f, 0) + 1
        try:
            yield True
        finally:
            depths[f] -= 1
        return
    end = None if wait is None else time.monotonic() + wait
    with _guard:
        mine = _in_process.setdefault(f, threading.Lock())
    if not mine.acquire(timeout=-1 if end is None else max(0.0, end - time.monotonic())):
        yield False
        return
    try:
        with contextlib.ExitStack() as stack:
            if end is None:
                stack.enter_context(portable.file_lock(Path(f)))
            else:
                fh = stack.enter_context(Path(f).open("a+b"))      # closing it gives the file lock back
                got = portable._lock_nb(fh)
                while not got and time.monotonic() < end:
                    time.sleep(0.05)
                    got = portable._lock_nb(fh)
                if not got:
                    yield False
                    return
            depths[f] = 1
            try:
                yield True
            finally:
                depths[f] = 0
    finally:
        mine.release()


@contextlib.contextmanager
def lock(root: Path | str | None):
    """Hold the clone's sync lock (`<git dir>/dockitchen-sync.lock`) for the `with` block; waits for another holder,
    another thread of this process included. Outside a git repo (or `root` None) it holds nothing. Re-entrant in the
    thread that holds it; a process that thread starts with child_env (portable.dockitchen_env) goes straight in.
    Never hold it across a model run."""
    f = lock_file(root)
    if f is None:
        yield
        return
    with hold(f):
        yield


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


def _generated(root, only: set[str] | None = None) -> list[str]:
    """The engine's generated files (library.generated: the Library page, its data.json and files.json) that are
    tracked in `root`'s repo, as paths from its top. With `only`, those of them and of the documents' canvas pages
    (library.viewers) that it names. [] outside a workspace or when there are none."""
    try:
        from dockitchen import library
        paths = library.generated() + (library.viewers() if only is not None else [])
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
        if only is not None and rel not in only:
            continue
        if _run(root, "ls-files", "--error-unmatch", "--", rel).returncode == 0:
            out.append(rel)
    return out


def drop_generated(root: Path | str, only: set[str] | None = None) -> list[str]:
    """Put the engine's generated files (_generated) that have local changes back to HEAD, so they never block a
    pull or a rebase: the next step command writes them again. `only`: just these (the ones the incoming commits
    change), canvas pages included; without it those stay as they are, since a page put back to an old version would
    look new (canvas_status goes by its date). Never touches any other file. The paths put back."""
    out = []
    for rel in _generated(root, only):
        if _run(root, "diff", "--quiet", "HEAD", "--", rel).returncode != 0:
            if _run(root, "checkout", "HEAD", "--", rel).returncode == 0:
                out.append(rel)
    return out


def before_change(root: Path | str, mode: str | None = None, push: bool = True) -> None:
    """With sync `auto` (`mode`, else sync_mode(root)), bring the checkout up to date before writing: `pull
    --ff-only`, and when the branch has diverged, rebase its local commits onto the upstream (_rebase_onto_upstream).
    SyncError when it fails. The engine's generated Library files are put back to HEAD first (drop_generated): the
    command rebuilds them, and a stale local copy must not block the pull. On a server the commits the upstream lacks
    are pushed after (_server_push_ahead), unless `push` is False (`dockitchen sync`, which pushes on its own)."""
    if (mode or sync_mode(root)) != "auto":
        return
    _no_rebase_left(root)
    if _upstream(root) is None:     # no upstream: nothing to pull from
        return
    drop_generated(root)
    _pull(root, lambda p: f"pull failed: {_err(p)}; resolve it in {root} (git status), then retry")
    if push:
        _server_push_ahead(root)


def _no_rebase_left(root) -> None:
    """SyncError (recorded for the alert) when a rebase is in progress: one a killed command left behind leaves the
    branch detached, and committing there would never be pushed or noticed."""
    gd = _run(root, "rev-parse", "--absolute-git-dir").stdout.strip()
    if gd and ((Path(gd) / "rebase-merge").exists() or (Path(gd) / "rebase-apply").exists()):
        msg = (f"a rebase is in progress in {root} (perhaps left by a command that was stopped); nothing was written. "
               f"Finish it or run git rebase --abort there, then retry")
        _note(root, "pull", msg)
        raise SyncError(msg)


def _pull(root, failed) -> None:
    """`fetch`, then `merge --ff-only @{u}`; when that stops because the branch has diverged, _rebase_onto_upstream.
    A fetch that fails raises SyncError(failed(its process)) before anything else, so a stale upstream is never
    rebased onto or counted as a pull that worked; so does any other failure. A pull that ends up to date takes back
    a recorded pull failure."""
    up = _upstream(root)
    f = _run(root, "fetch", up[0]) if up else _run(root, "fetch")
    if f.returncode != 0:
        raise SyncError(failed(f))
    drop_generated(root, only=set(_lines(_run(root, "diff", "--name-only", "HEAD...@{u}"))))
    p = _run(root, "merge", "--ff-only", "@{u}")
    if p.returncode != 0:
        if not _diverged(root):
            raise SyncError(failed(p))
        _rebase_onto_upstream(root)
    _note(root, "pull", None)


def _count(root, revs: str) -> int:
    p = _run(root, "rev-list", "--count", revs)
    return int(p.stdout.strip() or 0) if p.returncode == 0 else 0


def _diverged(root) -> bool:
    """Both sides have commits the other lacks (a pull has just fetched the upstream)."""
    return _count(root, "HEAD..@{u}") > 0 and _count(root, "@{u}..HEAD") > 0


def _rebase_onto_upstream(root) -> None:
    """Rebase the local commits onto the upstream (`rebase --autostash @{u}`), so the clone catches up instead of
    refusing every write. Refused before rebasing when the incoming commits change a file that has uncommitted changes
    here, or anything is staged. When the rebase conflicts it is aborted, so the clone is exactly as it was, and
    SyncError names the conflicting paths. Every refusal is recorded for the server's alert (_note)."""
    def fail(msg: str) -> None:
        _note(root, "pull", msg)
        raise SyncError(msg)
    mine = _count(root, "@{u}..HEAD")
    incoming = set(_lines(_run(root, "diff", "--name-only", "HEAD...@{u}")))
    drop_generated(root, only=incoming)
    clash = sorted(set(_lines(_run(root, "diff", "--name-only", "HEAD"))) & incoming)
    if clash:
        fail(f"pull stopped in {root}: the branch has diverged from its upstream, and the new commits there change "
             f"files that have uncommitted changes here ({', '.join(clash[:5])}); nothing was rebased. Commit or set "
             f"those changes aside, then retry")
    staged = _lines(_run(root, "diff", "--cached", "--name-only"))
    if staged:
        fail(f"pull stopped in {root}: the branch has diverged from its upstream, and changes are staged here "
             f"({', '.join(staged[:5])}); nothing was rebased. Commit or unstage them, then retry")
    stash = _run(root, "rev-parse", "-q", "--verify", "refs/stash").stdout.strip()
    r = _run(root, "rebase", "--autostash", "@{u}")
    if r.returncode != 0:
        conflicts = _lines(_run(root, "diff", "--name-only", "--diff-filter=U"))
        why = _err(r)
        _run(root, "rebase", "--abort")
        where = f"conflicts in {', '.join(conflicts[:5])}" if conflicts else f"failed: {why}"
        fail(f"pull stopped in {root}: the branch has diverged from its upstream, and rebasing its {mine} local "
             f"commits onto it {where}. The rebase was undone; nothing changed. Resolve it there (git pull --rebase, "
             f"fix those files, git push), then retry")
    left = _run(root, "rev-parse", "-q", "--verify", "refs/stash").stdout.strip()
    if left != stash:
        fail(f"pull in {root} rebased the branch, but the uncommitted changes could not be put back; they are kept in "
             f"the stash entry {left[:12]} (git stash list). Put them back, then retry")


def _server_push_ahead(root) -> None:
    """On a server only: push the commits the upstream lacks (push_head), so a clone whose earlier pushes failed, or
    whose commits were just rebased, catches up. Never raised: a refused push is a warning (and recorded for the
    alert), and the command goes on. Off a server, other local commits are never pushed for the user."""
    if os.environ.get(ENV_SERVER) != "1" or _count(root, "@{u}..HEAD") == 0:
        return
    from dockitchen import jsonout
    try:
        push_head(root)
    except SyncError as e:
        jsonout.warn(str(e))


_GIT_DIRS: dict[str, Path] = {}      # resolved root -> its absolute git dir: asked of git once per process


def _failed_path(root) -> Path | None:
    key = str(Path(root).resolve())
    gd_path = _GIT_DIRS.get(key)
    if gd_path is None:
        gd = _run(root, "rev-parse", "--absolute-git-dir")
        if gd.returncode != 0 or not gd.stdout.strip():
            return None
        gd_path = _GIT_DIRS[key] = Path(gd.stdout.strip())
    return gd_path / FAILED_FILE


def failures(root: Path | str) -> dict[str, str]:
    """The recorded sync failures of `root`'s clone: {"push"|"pull": reason}; {} when none (or unreadable)."""
    import json
    f = _failed_path(root)
    try:
        data = json.loads(f.read_text()) if f is not None and f.is_file() else {}
    except (OSError, ValueError):
        return {}
    return {k: str(v) for k, v in data.items() if k in ("push", "pull") and v} if isinstance(data, dict) else {}


def _note(root, kind: str, reason: str | None) -> None:
    """On a server, record (`reason`) or take back (None) the failure of a push or a pull. Never raised."""
    if os.environ.get(ENV_SERVER) != "1":
        return
    import json
    try:
        f = _failed_path(root)
        if f is None:
            return
        now = failures(root)
        if reason is None and kind not in now:
            return
        if reason is None:
            now.pop(kind, None)
        else:
            now[kind] = " ".join(reason.split())[:400]
        if not now:
            f.unlink(missing_ok=True)
            return
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(now, sort_keys=True))
        os.replace(tmp, f)
    except OSError:
        pass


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
            _note(root, "push", problem)
            return {"pushed": False, "push_error": problem}
        p = _run(root, "push", remote, f"HEAD:{merge}")
    if p.returncode != 0:
        _note(root, "push", _first(p) or _err(p))
        return {"pushed": False, "push_error": f"push rejected twice: {_err(p)}; the commit is local. Push it from "
                                               f"{root} (git pull --rebase --autostash, then git push)"}
    _note(root, "push", None)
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
    """`git pull --ff-only`, rebasing a diverged branch's local commits onto the upstream as before_change does (no
    upstream: nothing to pull, no-op). SyncError naming the repo when it fails: the rebase conflicts, or local changes
    are in the way."""
    if _upstream(root) is None:
        return
    _pull(root, lambda p: f"pull --ff-only failed in {root}: {_err(p)}; local changes are in the way or the remote "
                          f"cannot be reached. Resolve it there (git status), then retry")


def _lines(p: subprocess.CompletedProcess) -> list[str]:
    return [ln for ln in p.stdout.split("\n") if ln.strip()] if p.returncode == 0 else []


def push_head(root: Path | str) -> str:
    """_push_head, its outcome recorded for the server's alert (_note): a success takes back a recorded push failure."""
    try:
        out = _push_head(root)
    except SyncError as e:
        _note(root, "push", getattr(e, "first", None) or str(e))
        raise
    if out == "pushed":
        _note(root, "push", None)
    return out


def _push_head(root: Path | str) -> str:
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
        err = SyncError(f"push to {remote} was rejected twice in {root}: {_err(p)}; the commits are local. Push "
                        f"them from there (git pull --rebase, then git push)")
        err.first = _first(p)
        raise err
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
