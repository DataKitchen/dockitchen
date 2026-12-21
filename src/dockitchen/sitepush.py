"""Publish to the website from a server (0.5.2): a website publish commits what it wrote into the server's own site
clone and pushes it, so the live site deploys with no person in between.

The server's configuration turns it on (`publish: {site_repo: <clone>, push: main}`, server/config.py). The server
hands both to itself and its workers as $DOCKITCHEN_SITE_REPO and $DOCKITCHEN_SITE_PUSH (backends/env.py TUNING);
the first also replaces the workspace file's `site_repo` (workspace.settings). Pushing happens only inside a server
(`DOCKITCHEN_SERVER=1`), only for a publisher the workspace or its org pack defines (`publishers:`, the ones that
write into `site_repo`), and only when the push branch is set: everywhere else a publish runs as it always did.

One publish, under the clone's publish lock (two publishes never interleave in the clone):

0. A publish that was cancelled or killed part way leaves a marker in the git dir; the next publish cleans up after
   it first (`recover`): it aborts a rebase left in progress, removes a stale `index.lock`, drops that publish's own
   unpushed commit and the files it added, and puts tracked files back. It never discards a commit this tool did not
   make: a clone with someone else's unpushed commits fails plainly instead.
1. A website repo with a `package.json` needs `node` and its packages (`npm ci` run in the clone). The clone must be
   on the push branch with no uncommitted changes to tracked files and no commits that are not on the remote. Then
   it is synced: `fetch`, then `rebase --autostash` onto the remote branch.
2. The destination writes its files and says which (`reported`: its record's `path`, `images_copied` / `images`,
   and any `written` list), and the WebP and -400/-800 copies the site's image script makes beside each image.
3. Only those files are staged; nothing else in the clone is ever committed. Any other file that appears in the clone
   meanwhile (another program's temp file, say) is left alone, unstaged. A tracked file outside that set that changed
   fails the publish, naming it. The files are committed as "Publish <doc> to <target> (requested by <name>)",
   authored by the requester ($GIT_AUTHOR_NAME/EMAIL, which a server job sets) and committed by the clone's own
   identity, with a `DocKitchen-Publish:` trailer that marks it as this tool's commit.
4. The commit is pushed to the branch. A push the remote refuses because it moved gets one fetch, rebase and push
   more. Never `--force`.

Any failure after step 1, and a SIGTERM (a cancelled job), puts the clone back as it was before the publish
(`reset --hard` to where step 1 left it, and the files the publish added removed) and raises PushError, so the
publish fails and records nothing. A sync or push failure's message starts with MARK, which the publish job's result
carries as `site_sync_failed` so the server raises its `git_sync_failed` alert.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from dockitchen import portable
from dockitchen.workspace import ENV_SITE_REPO as ENV_REPO
ENV_PUSH = "DOCKITCHEN_SITE_PUSH"
ENV_TARGET = "DOCKITCHEN_PUBLISH_TARGET"     # the destination's name, for the commit message (publish_queue sets it)
LOCK_FILE = "dockitchen-publish.lock"
MARKER = "dockitchen-publish.marker"     # in the git dir while a publish runs (recover)
TRAILER = "DocKitchen-Publish"              # marks a publish commit as this tool's own
STALE_INDEX_LOCK_S = 60
BRANCH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
MARK = "website push failed: "
DEPLOYS = "the site deploys in a few minutes"


class PushError(ValueError):
    """A website publish that could not be committed or pushed; the clone is as it was before the publish."""


class Cancelled(PushError):
    """The publish job was cancelled (SIGTERM) while it held the clone; the clone was put back first."""


@dataclass(frozen=True)
class Pushed:
    commit: str
    branch: str
    paths: tuple[str, ...]


def branch() -> str | None:
    """The branch a server pushes website publishes to, or None (no push: the default, and always outside a server)."""
    if os.environ.get("DOCKITCHEN_SERVER") != "1":
        return None
    value = (os.environ.get(ENV_PUSH) or "").strip()
    return value if value and value != "off" and BRANCH_RE.fullmatch(value) else None


def site_repo() -> Path | None:
    """The server's site clone ($DOCKITCHEN_SITE_REPO), or None."""
    value = (os.environ.get(ENV_REPO) or "").strip()
    return Path(value).expanduser() if value else None


def writes_site(publisher: str) -> bool:
    """Does `publisher` write into `site_repo`? The publishers the workspace or its org pack defines (`publishers:`)
    do; the bundled ones (file, command, webhook, website) never do."""
    from dockitchen.workspace import current
    s = current()
    return s is not None and publisher in s.publishers


def _git(repo: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([portable.exe("git"), "-C", str(repo), *args], capture_output=True, text=True,
                          env=env)


def _err(p: subprocess.CompletedProcess) -> str:
    """git's message on one line, URLs scrubbed, at most 300 characters. For a refused push that is what the remote
    said (its `remote:` lines, such as a host's push rule), without git's own "To <url>" and "failed to push" lines."""
    from dockitchen import jsonout
    lines = [ln.strip() for ln in (p.stderr or p.stdout or "").splitlines() if ln.strip()]
    lines = [ln for ln in lines if not ln.startswith(("hint:", "To ", "error: failed to push"))]
    said = [ln.removeprefix("remote:").strip() for ln in lines if ln.startswith("remote:")]
    said = [ln for ln in said if ln]
    text = jsonout.scrub(" ".join(said or lines))
    return text[:300] or f"git exited {p.returncode}"


def _lines(p: subprocess.CompletedProcess) -> list[str]:
    return [ln for ln in p.stdout.split("\n") if ln.strip()] if p.returncode == 0 else []


@contextlib.contextmanager
def lock(repo: Path):
    """Hold the site clone's publish lock (`<git dir>/dockitchen-publish.lock`) for the block; waits for another."""
    gd = _git(repo, "rev-parse", "--absolute-git-dir")
    if gd.returncode != 0 or not gd.stdout.strip():
        raise PushError(f"{MARK}{repo} is not a git clone. Nothing was published")
    git_dir = Path(gd.stdout.strip())
    with portable.file_lock(git_dir / LOCK_FILE):
        yield git_dir


def _remote(repo: Path, name: str) -> str:
    return _git(repo, "config", f"branch.{name}.remote").stdout.strip() or "origin"


def sync(repo: Path, name: str) -> str:
    """Bring the clone up to the remote's `name` branch (fetch, then rebase --autostash onto it) and return HEAD.
    PushError, with the clone left as it was, when it is on another branch, has changes to tracked files, has
    commits the remote lacks, or the fetch or rebase fails (a rebase that conflicts is aborted)."""
    cur = _git(repo, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()
    if cur != name:
        raise PushError(f"{MARK}the website clone at {repo} is on {cur or 'a detached HEAD'}, not {name}. "
                        f"Nothing was published; check out {name} there")
    dirty = _lines(_git(repo, "status", "--porcelain", "--untracked-files=no"))
    if dirty:
        raise PushError(f"{MARK}the website clone at {repo} has changes nobody committed "
                        f"({', '.join(d[3:] for d in dirty[:5])}). Nothing was published; commit or discard them there")
    remote = _remote(repo, name)
    f = _git(repo, "fetch", remote, name)
    if f.returncode != 0:
        raise PushError(f"{MARK}fetch from {remote} failed in {repo}: {_err(f)}. Nothing was published")
    upstream = f"refs/remotes/{remote}/{name}"
    if _git(repo, "rev-parse", "-q", "--verify", upstream).returncode != 0:
        upstream = "FETCH_HEAD"
    ahead = _lines(_git(repo, "rev-list", f"{upstream}..HEAD"))
    if ahead:
        raise PushError(f"{MARK}the website clone at {repo} has {len(ahead)} commits that are not on {remote}/{name}. "
                        f"Nothing was published; push or drop them there")
    _rebase(repo, upstream, before=_head(repo))
    return _head(repo)


def _head(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _rebase(repo: Path, upstream: str, before: str) -> None:
    """`rebase --autostash <upstream>`; on a failure abort it, put the clone back at `before`, raise PushError
    naming the conflicting files."""
    r = _git(repo, "rebase", "--autostash", upstream)
    if r.returncode == 0:
        return
    conflicts = _lines(_git(repo, "diff", "--name-only", "--diff-filter=U"))
    _git(repo, "rebase", "--abort")
    _git(repo, "reset", "-q", "--hard", before)
    why = f"its new commits conflict with this publish in {', '.join(conflicts[:5])}" if conflicts else _err(r)
    raise PushError(f"{MARK}rebasing onto {upstream.removeprefix('refs/remotes/')} failed in {repo}: {why}. "
                    f"Nothing was published")


def snapshot(repo: Path) -> dict[str, str]:
    """{path: a hash of its bytes} for every path `git status` lists (tracked changes and untracked files)."""
    p = _git(repo, "status", "--porcelain", "-z", "--untracked-files=all")
    out: dict[str, str] = {}
    items = p.stdout.split("\0") if p.returncode == 0 else []
    i = 0
    while i < len(items):
        entry = items[i]
        i += 1
        if len(entry) < 4:
            continue
        if entry[0] in "RC":        # a rename's source follows it
            i += 1
        rel = entry[3:]
        f = repo / rel
        out[rel] = hashlib.sha256(f.read_bytes()).hexdigest() if f.is_file() else "-"
    return out


def written(repo: Path, before: dict[str, str]) -> list[str]:
    """The paths that changed in the clone since `before` (snapshot)."""
    now = snapshot(repo)
    return sorted(p for p, h in now.items() if before.get(p) != h)


IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")


def _rel(repo: Path, value) -> str | None:
    """`value` (a path a destination reported, absolute or relative to the clone) as a path inside the clone, or None
    when it is not in it."""
    root = repo.resolve()
    p = Path(str(value)).expanduser()
    full = p if p.is_absolute() else root / p
    try:
        return (full.parent.resolve() / full.name).relative_to(root).as_posix()
    except (ValueError, OSError):
        return None


def reported(repo: Path, record: dict) -> set[str] | None:
    """The clone paths a destination says it wrote: its record's `path`, `images_copied`, `images` and `written`, plus
    the WebP and -400/-800 copies the site's image script makes beside each image (`<stem>.webp`,
    `<stem>-400.webp`, `<stem>-800.webp`). None when the record names no file at all."""
    if not any(k in record for k in ("path", "images_copied", "images", "written")):
        return None
    raw = [record.get("path")] if record.get("path") else []
    for key in ("images_copied", "images", "written"):
        raw += [v for v in (record.get(key) or []) if v]
    out: set[str] = set()
    for value in raw:
        rel = _rel(repo, value)
        if rel is None:
            continue
        out.add(rel)
        r = Path(rel)
        if r.suffix.lower() in IMAGE_EXT:
            for name in (f"{r.stem}.webp", f"{r.stem}-400.webp", f"{r.stem}-800.webp"):
                out.add((r.parent / name).as_posix())
    return out


def _tracked(repo: Path, paths: list[str]) -> list[str]:
    if not paths:
        return []
    p = _git(repo, "ls-files", "-z", "--", *paths)
    return sorted(x for x in p.stdout.split("\0") if x) if p.returncode == 0 else []


def _added(repo: Path, before, files) -> list[str]:
    """The untracked files the publish added: of `files` (what it reported) when known, else every untracked file
    that `before` did not list, except dotfiles (no destination writes one; another program's temp file might be)."""
    now = snapshot(repo)
    seen = set(before or ())
    pool = [p for p in (files if files is not None else now) if p in now and p not in seen]
    if files is None:
        pool = [p for p in pool if not Path(p).name.startswith(".")]
    return sorted(set(pool) - set(_tracked(repo, pool)))


def restore(repo: Path, head: str, before, files=None) -> None:
    """Put the clone back: HEAD and tracked files at `head`, and the untracked files the publish added removed
    (`_added`: of `files` when known)."""
    added = _added(repo, before, files)
    _git(repo, "reset", "-q", "--hard", head)
    for rel in added:
        f = repo / rel
        if f.is_file():
            f.unlink()


def requester_name() -> str:
    """Who asked, as the commit message names them: $GIT_AUTHOR_NAME (a server job's requester), else the user."""
    name = (os.environ.get("GIT_AUTHOR_NAME") or "").strip()
    if name:
        return name
    from dockitchen import identity
    return identity.user()


def commit_and_push(repo: Path, name: str, paths: list[str], message: str, head: str, marker=None) -> str:
    """Commit exactly `paths` and push to `name`; the new commit's sha. One rebase and push more when the remote
    moved. PushError after putting HEAD back at `head` when the commit, the rebase or the push fails."""
    a = _git(repo, "add", "-A", "--", *paths)
    c = _git(repo, "commit", "-q", "-m", message, "--", *paths) if a.returncode == 0 else a
    if c.returncode != 0:
        _git(repo, "reset", "-q", head)
        raise PushError(f"{MARK}git commit failed in {repo}: {_err(c)}. Nothing was published")
    if marker is not None:
        marker.update(commit=_head(repo))
    remote = _remote(repo, name)
    p = _git(repo, "push", remote, f"HEAD:refs/heads/{name}")
    if p.returncode != 0:
        f = _git(repo, "fetch", remote, name)
        moved = f.returncode == 0 and _git(repo, "merge-base", "--is-ancestor", "FETCH_HEAD", "HEAD").returncode != 0
        if not moved:           # refused for another reason (a push rule, no access): say what the remote said
            raise PushError(f"{MARK}the push to {remote} was refused: {_err(p)}. Nothing was published; publish "
                            f"again once that is fixed")
        _rebase(repo, "FETCH_HEAD", before=head)
        p = _git(repo, "push", remote, f"HEAD:refs/heads/{name}")
        if p.returncode != 0:
            raise PushError(f"{MARK}the push to {remote} was refused twice: {_err(p)}. Nothing was published; "
                            f"publish again")
    return _head(repo)


class Marker:
    """`<git dir>/dockitchen-publish.marker`: present while a publish holds the clone, gone when it ends cleanly
    (pushed, or failed and put back). One left behind means a publish was killed part way; `recover` reads it."""

    def __init__(self, git_dir: Path):
        self.path = git_dir / MARKER
        self.data: dict = {}

    def read(self) -> dict | None:
        if not self.path.exists():
            return None
        try:
            got = json.loads(self.path.read_text())
            return got if isinstance(got, dict) else {}
        except (OSError, ValueError):
            return {}

    def update(self, **values) -> None:
        self.data.update(values)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.data, sort_keys=True))
        os.replace(tmp, self.path)

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)
        self.data = {}


RECOVERY = ("To recover by hand on the server, in {repo}: `git rebase --abort` if a rebase is in progress, "
            "`git status` and `git log {remote}/{name}..HEAD` to see what is there, keep or push anything that is "
            "not a DocKitchen publish, then `git reset --hard {remote}/{name}` and remove {marker}")


def _own(repo: Path, sha: str) -> bool:
    body = _git(repo, "log", "-1", "--format=%B", sha).stdout
    return any(ln.startswith(f"{TRAILER}:") for ln in body.splitlines())


def recover(repo: Path, git_dir: Path, name: str) -> bool:
    """Clean up after a publish that was cancelled or killed part way (its marker is still in the git dir), or after
    a rebase or `index.lock` it left behind. True when there was something to clean. PushError, with the recovery
    steps, when the clone holds a commit this tool did not make (never discarded) or cannot be put right."""
    marker = Marker(git_dir)
    left = marker.read()
    rebasing = (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists()
    index_lock = git_dir / "index.lock"
    stale_lock = index_lock.exists() and (left is not None or time.time() - index_lock.stat().st_mtime
                                          > STALE_INDEX_LOCK_S)
    if left is None and not rebasing and not stale_lock:
        return False
    remote = _remote(repo, name)
    steps = RECOVERY.format(repo=repo, remote=remote, name=name, marker=marker.path)

    def fail(why: str):
        raise PushError(f"{MARK}the website clone at {repo} was left part way by an earlier publish and {why}. "
                        f"Nothing was published. {steps}")
    if stale_lock:
        index_lock.unlink(missing_ok=True)
    if rebasing:
        if _git(repo, "rebase", "--abort").returncode != 0:
            _git(repo, "rebase", "--quit")
    if left is None:            # no publish of ours was cut short: sync's own checks refuse anything else
        return True
    cur = _git(repo, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()
    if cur != name:
        fail(f"is on {cur or 'a detached HEAD'}, not {name}")
    f = _git(repo, "fetch", remote, name)
    if f.returncode != 0:
        fail(f"the fetch from {remote} failed ({_err(f)})")
    upstream = f"refs/remotes/{remote}/{name}"
    if _git(repo, "rev-parse", "-q", "--verify", upstream).returncode != 0:
        upstream = "FETCH_HEAD"
    ahead = _lines(_git(repo, "rev-list", f"{upstream}..HEAD"))
    foreign = [c for c in ahead if not _own(repo, c)]
    if foreign:
        fail(f"has {len(foreign)} commits that are not DocKitchen publishes and are not on {remote}/{name}")
    # Killed before the destination ran (no `before`), nothing was written; else the files it added go too.
    added = _added(repo, left["before"], left.get("files")) if "before" in left else []
    target = upstream if ahead else "HEAD"
    if _git(repo, "reset", "-q", "--hard", target).returncode != 0:
        fail("git reset failed")
    for rel in added:
        p = repo / rel
        if p.is_file():
            p.unlink()
    marker.clear()
    return True


@contextlib.contextmanager
def _term_raises():
    """Turn SIGTERM (how a job is cancelled) into Cancelled for the block, so the clone is put back before the
    process ends; a second SIGTERM is ignored while that happens. Only in the main thread (where signals land)."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def handler(signum, frame):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise Cancelled("the publish was cancelled; the website clone was put back and nothing was published")
    old = signal.signal(signal.SIGTERM, handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, old)


def publish(dest, doc, settings: dict, *, publisher: str, doc_name: str, target: str):
    """`dest.publish(doc, settings)` around a sync, commit and push of the site clone (module docstring). Returns
    the destination's PublishResult with `pushed`, `site_commit`, `branch` and, when known, `url` added to its record.
    With no push configured, or a destination that does not write into the clone, it only runs the destination."""
    name = branch()
    repo = site_repo()
    site = writes_site(publisher)
    if repo is not None and site:
        settings = {**settings, "site_repo": str(repo)}     # the server's clone, whatever a destination file named
    if name is None or repo is None or not site:
        return dest.publish(doc, settings)
    if not repo.is_dir():
        raise PushError(f"{MARK}the website clone {repo} is not there (clone the website repo there first). "
                        f"Nothing was published")
    check_tools(repo)
    message = f"Publish {doc_name} to {target} (requested by {requester_name()})\n\n{TRAILER}: {target}"
    result, stage, sha = _change(repo, name, doc_name, lambda: dest.publish(doc, settings), message)
    if sha is None:
        return type(result)(result.target, {**result.record, "pushed": False,
                                            "note": "nothing changed in the website; nothing to push"})
    record = {**result.record, "pushed": True, "site_commit": sha, "branch": name, "files": stage,
              "note": f"pushed to {name}; {DEPLOYS}"}
    url = page_url(result.record, settings, target)
    if url:
        record["url"] = url
    return type(result)(result.target, record)


def _change(repo: Path, name: str, doc_name: str, run, message: str):
    """Under the clone's lock: recover, sync, `run()` the destination, stage only the files it reports (module
    docstring), commit with `message` and push. (result, the staged paths, the new sha or None when nothing changed).
    Any failure puts the clone back and raises."""
    with lock(repo) as git_dir, _term_raises():
        recover(repo, git_dir, name)
        marker = Marker(git_dir)
        marker.update(pid=os.getpid(), doc=doc_name, branch=name, head=_head(repo), phase="sync")
        try:
            head = sync(repo, name)
        except PushError as e:
            if not isinstance(e, Cancelled):
                marker.clear()      # sync put the clone back itself
            raise                   # cancelled part way: the marker stays and the next publish cleans up
        before = snapshot(repo)
        marker.update(head=head, before=sorted(before), phase="write")
        files: set[str] | None = None
        try:
            result = run()
            files = reported(repo, result.record)
            changed = written(repo, before)
            if files is None:
                if changed:
                    raise PushError(f"{MARK}the destination did not say which files it wrote, so none were "
                                    f"committed. Nothing was published")
                files = set()
            marker.update(files=sorted(files), phase="commit")
            strays = [p for p in changed if p not in files]
            touched = _tracked(repo, strays)
            if touched:
                raise PushError(f"{MARK}files this publish did not write changed in the website clone at {repo} "
                                f"while it ran ({', '.join(touched[:5])}). Nothing was published; find out what "
                                f"writes there and publish again")
            now = snapshot(repo)
            stage = sorted(p for p in files if p in now)    # differs from HEAD: new, changed or deleted
            if not stage:
                marker.clear()
                return result, [], None
            sha = commit_and_push(repo, name, stage, message, head, marker)
        except BaseException:
            restore(repo, head, before, sorted(files) if files is not None else None)
            marker.clear()
            raise
        marker.clear()
    return result, stage, sha


def check_tools(repo: Path) -> None:
    """A website repo with a `package.json` runs Node scripts (an image converter, a hero image script): PushError,
    before anything is written, when `node` is not on PATH or the clone has no `node_modules` (`npm ci` not run)."""
    import shutil
    if not (repo / "package.json").is_file():
        return
    if shutil.which("node") is None:
        raise PushError(f"the website repo at {repo} runs Node scripts and node is not installed for this "
                        f"account. Nothing was published; install node, then run npm ci in {repo}")
    if not (repo / "node_modules").is_dir():
        raise PushError(f"the website repo at {repo} runs Node scripts and its packages are not installed. "
                        f"Nothing was published; run npm ci in {repo}")


def page_url(record: dict, settings: dict, target: str | None = None) -> str | None:
    """The page's address: the record's `url` when the destination gives one, else the `page_url` setting with
    `{slug}` filled in (the destination file's as it is now, so a document made before the setting was added gets it
    too, else the publish's own), else None."""
    if record.get("url"):
        return str(record["url"])
    pattern = None
    if target:
        try:
            from dockitchen.engine import templates_lib as tl
            pattern = (tl.load_destination(target).get("settings") or {}).get("page_url")
        except Exception:       # noqa: BLE001 - no destination file of that name: the publish's own setting
            pattern = None
    pattern = pattern or settings.get("page_url")
    if not pattern:
        return None
    slug = str(record.get("slug") or settings.get("slug") or "")
    return str(pattern).replace("{slug}", slug)


def unpublish(dest, doc, settings: dict, record: dict, *, publisher: str, doc_name: str, target: str):
    """`dest.unpublish(doc, settings, record)` around the same lock, recovery, sync, commit and push as `publish`
    (0.5.2). The destination reports the post it marked as a draft (`path`, or `written`), and only that is staged and
    committed, as "Unpublish <doc> from <target> (requested by <name>)" with the same trailer. With no push
    configured, or a destination that does not write into the clone, it only runs the destination."""
    name = branch()
    repo = site_repo()
    site = writes_site(publisher)
    if repo is not None and site:
        settings = {**settings, "site_repo": str(repo)}
    if name is None or repo is None or not site:
        return dest.unpublish(doc, settings, record)
    if not repo.is_dir():
        raise PushError(f"{MARK}the website clone {repo} is not there (clone the website repo there first). "
                        f"Nothing was unpublished")
    message = f"Unpublish {doc_name} from {target} (requested by {requester_name()})\n\n{TRAILER}: {target}"
    result, stage, sha = _change(repo, name, doc_name, lambda: dest.unpublish(doc, settings, record), message)
    if sha is None:
        return type(result)(result.target, {**result.record, "pushed": False,
                                            "note": "nothing changed in the website; nothing to push"})
    return type(result)(result.target, {**result.record, "pushed": True, "site_commit": sha, "branch": name,
                                        "files": stage, "note": f"pushed to {name}; {DEPLOYS}"})
