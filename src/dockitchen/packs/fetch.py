"""Safe fetch: a pack at a repo and ref, as plain files, never checked out.

    fetch(source, ref, name)  -> Fetched(name, source, ref, commit, root)

1. A throwaway bare repo fetches only that ref: `--depth 1 --filter=blob:limit=<MAX_FILE>`, no tags, no submodules,
   and only the one protocol the source needs (https, ssh, or file for a local path; never http, git or ext).
2. The tree is listed with `git ls-tree -r -z`; sizes come from `git cat-file --batch-check` with lazy fetch off, so a
   blob the filter left out is "missing" and counts as too big.
3. Before any blob is read, the pack is refused for: a symlink (mode 120000), a submodule (160000), a path that is not
   a plain relative portable name, names that collide when case is ignored, and the size and file-count limits.
   Paths with a part starting with a dot are skipped, never read.
4. Then each blob is read with `git cat-file blob`, an LFS pointer is refused, and the allowlist (check.check_files)
   runs on the whole set. Only a pack with no problem is written, file by file, into the cache:
   `<cache>/packs/<name>/<commit>/`, with a marker written last. The cache is keyed by commit, so a cached commit needs
   no git at all.

No hook can run (nothing is checked out; `core.hooksPath` points at an empty folder) and nothing is executed.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import PackError, check

MARKER = ".dockitchen-pack"
LFS = b"version https://git-lfs.github.com/spec/"
_SHA = re.compile(r"\A[0-9a-f]{40}\Z")
_REF = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._/+-]{0,199}\Z")
_SCP = re.compile(r"\A[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[^\s]+\Z")    # git@github.com:owner/repo.git
TIMEOUT = 120


class NameMismatch(PackError):
    """The pack at the source names itself `declared`, not the name asked for (`pack add` then uses its own name)."""

    def __init__(self, message: str, declared):
        super().__init__(message)
        self.declared = declared


@dataclass(frozen=True)
class Fetched:
    name: str
    source: str
    ref: str
    commit: str
    root: Path


def rmtree(d: str | Path) -> None:
    """Remove a folder that may hold git's read-only object files (Windows refuses to delete those until they are
    made writable again); never raises."""
    import stat

    def again(func, path, _exc):
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError:
            pass
    if sys.version_info >= (3, 12):
        shutil.rmtree(d, onexc=again)
    else:
        shutil.rmtree(d, onerror=again)


def cache_root() -> Path:
    from dockitchen.orgpack import cache_base
    return cache_base() / "packs"


def cache_dir(name: str, commit: str) -> Path:
    return cache_root() / name / commit


def cached(name: str, commit: str) -> Path | None:
    """The finished cache folder of a pack at a commit, or None."""
    d = cache_dir(name, commit)
    return d if (d / MARKER).is_file() else None


def protocol(source: str) -> tuple[str, str]:
    """(the git protocol to allow, the URL to fetch) for a pack's source; PackError for anything else."""
    s = str(source).strip()
    if s.startswith("-") or any(c in s for c in "\n\r\x00"):
        raise PackError(f"source {source!r}: not a repo URL")
    if s.startswith("https://"):
        return "https", s
    if s.startswith("ssh://") or _SCP.match(s):
        return "ssh", s
    if s.startswith("file://"):
        return "file", s
    p = Path(s).expanduser()
    if p.is_absolute() and p.exists():
        return "file", p.resolve().as_uri()
    raise PackError(f"source {source!r}: use an https:// or ssh git URL, or a local folder's full path")


def _env(tmp: Path) -> dict[str, str]:
    from dockitchen.orgpack import _git_env
    env = _git_env()
    env.update({"GIT_NO_LAZY_FETCH": "1", "GIT_LFS_SKIP_SMUDGE": "1", "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_TERMINAL_PROMPT": "0"})
    return env


def _git(tmp: Path, proto: str, *args: str, input: bytes | None = None) -> subprocess.CompletedProcess:
    hooks = tmp / "no-hooks"
    hooks.mkdir(exist_ok=True)
    cfg = ["-c", "protocol.allow=never", "-c", f"protocol.{proto}.allow=always", "-c", f"core.hooksPath={hooks}",
           "-c", "submodule.recurse=false", "-c", "fetch.recurseSubmodules=false", "-c", "core.fsmonitor=false",
           "-c", "uploadpack.packObjectsHook=", "-c", "credential.interactive=never"]
    return subprocess.run(["git", *cfg, f"--git-dir={tmp / 'repo.git'}", *args], capture_output=True, input=input,
                          env=_env(tmp), timeout=TIMEOUT)


def _tail(p: subprocess.CompletedProcess) -> str:
    text = (p.stderr or p.stdout or b"").decode("utf-8", "replace")
    return " ".join(ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("hint:"))[-300:]


def ref_problem(ref: str) -> str | None:
    """Why `ref` can't be asked for at all, before the repo is read: only a tag or branch name (`v1.2.0`, `main`,
    `refs/tags/v1`, `refs/heads/main`), `HEAD` or a full commit id. `pull/...`, `refs/pull/...` and every other
    namespace are refused (0.7: a fork network's refs)."""
    r = str(ref)
    if not _REF.match(r) or ".." in r or r.endswith((".lock", "/")) or "//" in r:
        return f"ref {ref!r}: a tag, branch or commit"
    if r.startswith("refs/") and not r.startswith(("refs/tags/", "refs/heads/")):
        return f"ref {ref!r}: only a tag (refs/tags/...) or a branch (refs/heads/...) of the repo"
    if r.startswith(("pull/", "merge-requests/", "remotes/")):
        return f"ref {ref!r}: only a tag or a branch of the repo, never a pull request's ref"
    return None


def wanted(ref: str, refs: dict[str, str]) -> str:
    """What to fetch for `ref`, given the repo's advertised tags and heads (`pull.remote_refs`): the full name of the
    tag or branch it names (a tag first), `HEAD`, or a commit id that one of those tags or heads points to. PackError
    for anything else: a ref outside refs/tags and refs/heads, or a commit no tag or branch of the repo names (a fork's
    commit reached through the same object store)."""
    r = str(ref)
    if why := ref_problem(r):
        raise PackError(why)
    if r == "HEAD":
        if "HEAD" in refs:
            return "HEAD"
        raise PackError("the repo has no default branch (HEAD)")
    if _SHA.match(r):
        if r in refs.values():
            return r
        raise PackError(f"commit {r[:12]} is not what any tag or branch of the repo points to; ask for a tag or a "
                        "branch, or a commit one of them names")
    if r.startswith(("refs/tags/", "refs/heads/")):
        if r[len("refs/"):] in refs:
            return r
        raise PackError(f"the repo has no {r}")
    for kind in ("tags", "heads"):
        if f"{kind}/{r}" in refs:
            return f"refs/{kind}/{r}"
    raise PackError(f"the repo has no tag or branch {r!r}")


def fetch(source: str, ref: str, name: str, expect: str | None = None, *, pinned: bool = False,
          refs: dict[str, str] | None = None) -> Fetched:
    """The pack `name` at `ref` (a tag, branch or full commit) of `source`, in the cache; PackError with every
    problem when it can't be fetched or any file is refused. `expect`: the commit `ref` must name (a lock's pin): a
    tag that moved is refused. A lock's commit (`expect`) already in the cache runs no git.

    Before anything is fetched, the repo's tags and branches are listed (`git ls-remote`, or `refs` when the caller
    has just listed them) and `ref` must be one of them, or a commit one of them points to (`wanted`); only then may a
    cached copy of that commit stand in. `pinned`: `ref` is the commit a person already approved (packs.lock's, when
    its tag moved or was deleted, or a commit pin): fetched by its id, and kept only when one of the repo's advertised
    tags or branches reaches it (`_reachable`), so a fork's commit served through the parent repo is refused."""
    from . import names
    if why := names.problem(name):
        raise PackError(why)
    if why := ref_problem(ref):
        raise PackError(why)
    if pinned and not (_SHA.match(str(ref)) and ref == expect):
        raise PackError("a pinned fetch names the approved commit itself")
    if expect and (d := cached(name, expect)) is not None:
        return Fetched(name, source, ref, expect, d)
    proto, url = protocol(source)
    if refs is None:
        from .pull import remote_refs
        refs = remote_refs(source)
    want = ref if pinned else wanted(ref, refs)
    if _SHA.match(want) and (d := cached(name, want)) is not None:
        return Fetched(name, source, ref, want, d)
    base = cache_root() / name
    base.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=base, prefix=".fetch-"))
    try:
        try:
            files, commit = _read(tmp, proto, url, want, source)
        except subprocess.TimeoutExpired:
            raise PackError(f"{name}: git timed out fetching {ref} from {source}") from None
        if expect and commit != expect:
            raise PackError(f"{name}: {ref} at {source} now names {commit[:12]}, not the pinned {expect[:12]}; "
                            "update the pack to take the new commit")
        if pinned and commit not in refs.values() and not _reachable(tmp, proto, url, commit):
            raise PackError(f"{name}: commit {commit[:12]} is on no tag or branch of {source} (a fork's or a pull "
                            "request's commit?); ask for a tag or a branch of the repo")
        if (d := cached(name, commit)) is not None:
            return Fetched(name, source, ref, commit, d)
        from dockitchen import __version__
        problems = check.check_files(files, __version__)
        if problems:
            raise PackError(f"{name} at {ref} is refused: " + "; ".join(problems))
        from . import manifest
        declared = manifest.parse(files[manifest.FILE].decode("utf-8"))[0] or {}
        if declared.get("name") != name:
            raise NameMismatch(f"{name}: the pack at {source} names itself {declared.get('name')!r}",
                               declared.get("name"))
        return Fetched(name, source, ref, commit, _write(name, commit, files, tmp))
    finally:
        rmtree(tmp)


def _read(tmp: Path, proto: str, url: str, ref: str, source: str) -> tuple[dict[str, bytes], str]:
    """({path: bytes} of the files at the fetched commit, skipping dot paths; the commit)."""
    p = subprocess.run(["git", "init", "--bare", "--quiet", str(tmp / "repo.git")], capture_output=True,
                       env=_env(tmp), timeout=TIMEOUT)
    if p.returncode != 0:
        raise PackError(f"git init failed: {_tail(p)}")
    p = _git(tmp, proto, "fetch", "--quiet", "--depth=1", f"--filter=blob:limit={check.MAX_FILE}", "--no-tags",
             "--no-recurse-submodules", "--no-write-fetch-head", "--", url, f"+{ref}:refs/dockitchen/pack")
    if p.returncode != 0 and _SHA.match(ref):         # a server that refuses a commit in a want, or a shallow fetch
        p = _git(tmp, proto, "fetch", "--quiet", f"--filter=blob:limit={check.MAX_FILE}", "--no-tags",
                 "--no-recurse-submodules", "--no-write-fetch-head", "--", url, f"+{ref}:refs/dockitchen/pack")
    if p.returncode != 0:
        raise PackError(f"can't fetch {ref} from {source}: {_tail(p)}")
    p = _git(tmp, proto, "rev-parse", "--verify", "--quiet", "refs/dockitchen/pack^{commit}")
    commit = p.stdout.decode().strip()
    if p.returncode != 0 or not _SHA.match(commit):
        raise PackError(f"{ref} at {source} is not a commit")
    if _SHA.match(ref) and commit != ref:
        raise PackError(f"{ref} at {source} names {commit}")
    p = _git(tmp, proto, "ls-tree", "-r", "-z", "--full-tree", commit)
    if p.returncode != 0:
        raise PackError(f"can't list {commit[:12]}: {_tail(p)}")
    entries = []
    problems = []
    for rec in p.stdout.decode("utf-8", "replace").split("\0"):
        if not rec:
            continue
        meta, path = rec.split("\t", 1)
        mode, kind, sha = meta.split()
        if check.ignored(path):
            if mode == "160000":
                problems.append(f"{path}: a submodule; a pack holds plain files only")
            continue
        if mode == "120000":
            problems.append(f"{path}: a symlink; a pack holds plain files only")
        elif mode == "160000" or kind != "blob":
            problems.append(f"{path}: a submodule; a pack holds plain files only")
        elif (why := check.path_problem(path)) is not None:
            problems.append(f"{path}: {why}")
        else:
            entries.append((path, sha))
    problems += check.case_problems([e[0] for e in entries])
    sizes = _sizes(tmp, proto, [sha for _, sha in entries])
    over = {path: (sizes.get(sha) if sizes.get(sha) is not None else check.MAX_FILE + 1) for path, sha in entries}
    problems += check.limit_problems(over)
    if problems:
        raise PackError(f"{ref} at {source} is refused: " + "; ".join(problems))
    files = {}
    for path, sha in entries:
        b = _git(tmp, proto, "cat-file", "blob", sha)
        if b.returncode != 0:
            raise PackError(f"{path}: can't read it ({_tail(b)})")
        if b.stdout.startswith(LFS):
            problems.append(f"{path}: a Git LFS pointer; a pack holds plain files only")
        files[path] = b.stdout
    if problems:
        raise PackError(f"{ref} at {source} is refused: " + "; ".join(problems))
    return files, commit


def _reachable(tmp: Path, proto: str, url: str, commit: str) -> bool:
    """Whether one of the repo's advertised tags or branches has `commit` in its history: their commits only
    (`--filter=tree:0`, no trees or files) are fetched beside it, and `git for-each-ref --contains` says. A pull
    request's ref (refs/pull/...) never counts: GitHub serves a fork's commits through the parent repo that way."""
    p = _git(tmp, proto, "fetch", "--quiet", "--filter=tree:0", "--no-tags", "--no-recurse-submodules",
             "--no-write-fetch-head", "--", url, "+refs/heads/*:refs/dockitchen/heads/*",
             "+refs/tags/*:refs/dockitchen/tags/*")
    if p.returncode != 0:
        raise PackError(f"can't list the history of {url} to check commit {commit[:12]}: {_tail(p)}")
    p = _git(tmp, proto, "for-each-ref", "--count=1", "--format=%(refname)", "--contains", commit,
             "refs/dockitchen/heads/", "refs/dockitchen/tags/")
    return p.returncode == 0 and bool(p.stdout.strip())


def _sizes(tmp: Path, proto: str, shas: list[str]) -> dict[str, int | None]:
    """{sha: size}; None for a blob that is not there (the filter left it out: too big)."""
    if not shas:
        return {}
    p = _git(tmp, proto, "cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)",
             input=("\n".join(shas) + "\n").encode())
    out: dict[str, int | None] = {}
    for line in p.stdout.decode().splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[1] == "blob":
            out[parts[0]] = int(parts[2])
        elif parts:
            out[parts[0]] = None
    return out


def _write(name: str, commit: str, files: dict[str, bytes], tmp: Path) -> Path:
    """Write the checked files into the cache (via a temp folder, marker last) and return the folder."""
    d = cache_dir(name, commit)
    stage = tmp / "files"
    for rel, data in files.items():
        if check.ignored(rel):
            continue
        f = stage.joinpath(*rel.split("/"))
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
    stage.mkdir(exist_ok=True)
    (stage / MARKER).write_text(commit + "\n")
    try:
        os.replace(stage, d)
    except OSError:
        if cached(name, commit) is None:          # not another process finishing first
            if d.exists():
                rmtree(d)
                os.replace(stage, d)
            else:
                raise
    return d
