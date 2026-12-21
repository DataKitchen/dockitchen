"""Publish to the website from a server (0.5.2): a website publish commits what it wrote into the server's own site
clone and pushes it, so the live site deploys with no person in between.

The server's configuration turns it on (`publish: {site_repo: <clone>, push: main}`, server/config.py). The server
hands both to itself and its workers as $DOCKITCHEN_SITE_REPO and $DOCKITCHEN_SITE_PUSH (backends/env.py TUNING);
the first also replaces the workspace file's `site_repo` (workspace.settings). Pushing happens only inside a server
(`DOCKITCHEN_SERVER=1`), only for a publisher the workspace or its org pack defines (`publishers:`, the ones that
write into `site_repo`), and only when the push branch is set: everywhere else a publish runs as it always did.

One publish, under the clone's publish lock (two publishes never interleave in the clone):

1. A website repo with a `package.json` needs `node` and its packages (`npm ci` run in the clone). The clone must be
   on the push branch with no uncommitted changes to tracked files and no commits that are not on the remote. Then
   it is synced: `fetch`, then `rebase --autostash` onto the remote branch.
2. The destination writes its files.
3. Only the files that changed in the clone during step 2 are staged (the post, its images, what a site script it
   ran made); nothing else in the clone is ever staged. They are committed as "Publish <doc> to <target> (requested
   by <name>)", authored by the requester ($GIT_AUTHOR_NAME/EMAIL, which a server job sets) and committed by the
   clone's own identity.
4. The commit is pushed to the branch. A push the remote refuses because it moved gets one fetch, rebase and push
   more. Never `--force`.

Any failure after step 1 puts the clone back exactly as it was before the publish (`reset --hard` to where step 1
left it, and the files step 2 added removed) and raises PushError, so the publish fails and records nothing. A sync
or push failure's message starts with MARK, which the publish job's result carries as `site_sync_failed` so the
server raises its `git_sync_failed` alert.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from dockitchen import portable
from dockitchen.workspace import ENV_SITE_REPO as ENV_REPO
ENV_PUSH = "DOCKITCHEN_SITE_PUSH"
ENV_TARGET = "DOCKITCHEN_PUBLISH_TARGET"     # the destination's name, for the commit message (publish_queue sets it)
LOCK_FILE = "dockitchen-publish.lock"
BRANCH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
MARK = "website push failed: "
DEPLOYS = "the site deploys in a few minutes"


class PushError(ValueError):
    """A website publish that could not be committed or pushed; the clone is as it was before the publish."""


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
    with portable.file_lock(Path(gd.stdout.strip()) / LOCK_FILE):
        yield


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


def restore(repo: Path, head: str, before: dict[str, str], paths: list[str]) -> None:
    """Put the clone back: HEAD and tracked files at `head`, and the files in `paths` that `before` did not list
    removed (they are what the publish added)."""
    _git(repo, "reset", "-q", "--hard", head)
    for rel in paths:
        if rel in before:
            continue
        f = repo / rel
        if f.is_file() and _git(repo, "ls-files", "--error-unmatch", "--", rel).returncode != 0:
            f.unlink()


def requester_name() -> str:
    """Who asked, as the commit message names them: $GIT_AUTHOR_NAME (a server job's requester), else the user."""
    name = (os.environ.get("GIT_AUTHOR_NAME") or "").strip()
    if name:
        return name
    from dockitchen import identity
    return identity.user()


def commit_and_push(repo: Path, name: str, paths: list[str], message: str, head: str) -> str:
    """Commit exactly `paths` and push to `name`; the new commit's sha. One rebase and push more when the remote
    moved. PushError after putting HEAD back at `head` when the commit, the rebase or the push fails."""
    a = _git(repo, "add", "-A", "--", *paths)
    c = _git(repo, "commit", "-q", "-m", message, "--", *paths) if a.returncode == 0 else a
    if c.returncode != 0:
        _git(repo, "reset", "-q", head)
        raise PushError(f"{MARK}git commit failed in {repo}: {_err(c)}. Nothing was published")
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
    with lock(repo):
        head = sync(repo, name)
        before = snapshot(repo)
        changed: list[str] = []
        try:
            result = dest.publish(doc, settings)
            changed = written(repo, before)
            if not changed:
                record = {**result.record, "pushed": False, "note": "nothing changed in the website; nothing to push"}
                return type(result)(result.target, record)
            message = f"Publish {doc_name} to {target} (requested by {requester_name()})"
            sha = commit_and_push(repo, name, changed, message, head)
        except BaseException:
            restore(repo, head, before, changed or written(repo, before))
            raise
    record = {**result.record, "pushed": True, "site_commit": sha, "branch": name, "files": changed,
              "note": f"pushed to {name}; {DEPLOYS}"}
    url = page_url(result.record, settings, target)
    if url:
        record["url"] = url
    return type(result)(result.target, record)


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


def _reported(repo: Path, record: dict) -> list[str]:
    """The clone-relative path of the file a destination's record names as `path` (absolute, or relative to the
    clone), or [] when it names none inside the clone."""
    value = str(record.get("path") or "")
    if not value:
        return []
    f = Path(value)
    f = f if f.is_absolute() else repo / f
    try:
        return [f.resolve().relative_to(repo.resolve()).as_posix()]
    except ValueError:
        return []


def unpublish(dest, doc, settings: dict, record: dict, *, publisher: str, doc_name: str, target: str):
    """`dest.unpublish(doc, settings, record)` around the same lock, sync, commit and push as `publish` (0.5.2). Only
    the file the unpublish reports (its record's `path`, the post it marked as a draft) is staged and committed, as
    "Unpublish <doc> from <target> (requested by <name>)"; anything else it changed in the clone is put back. With no
    push configured, or a destination that does not write into the clone, it only runs the destination."""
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
    with lock(repo):
        head = sync(repo, name)
        before = snapshot(repo)
        changed: list[str] = []
        try:
            result = dest.unpublish(doc, settings, record)
            now = written(repo, before)
            changed = [p for p in _reported(repo, result.record) if p in now]
            others = [p for p in now if p not in changed]
            for rel in others:          # put back what it changed beyond the post: only the post is unpublished
                if _git(repo, "ls-files", "--error-unmatch", "--", rel).returncode == 0:
                    _git(repo, "checkout", "-q", "HEAD", "--", rel)
                elif rel not in before and (repo / rel).is_file():
                    (repo / rel).unlink()
            if not changed:
                record_out = {**result.record, "pushed": False, "note": "nothing changed in the website; nothing to push"}
                return type(result)(result.target, record_out)
            message = f"Unpublish {doc_name} from {target} (requested by {requester_name()})"
            sha = commit_and_push(repo, name, changed, message, head)
        except BaseException:
            restore(repo, head, before, changed or written(repo, before))
            raise
    out = {**result.record, "pushed": True, "site_commit": sha, "branch": name, "files": changed,
           "note": f"pushed to {name}; {DEPLOYS}"}
    return type(result)(result.target, out)
