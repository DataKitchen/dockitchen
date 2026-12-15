"""Organization packs: the `org:` key of the workspace file.

    org: {name: acme, repo: git@example.com:acme/dockitchen-acme.git, rev: <commit sha>}

A pack is a git repo pinned by commit (or, with `org: {name, path}`, a folder inside the workspace: no cache, no
fetch, no pin; the workspace's own commit pins it). Its root holds `dockitchen.org.yaml` (the keys an organization shares: actions,
agent rules, procedures, defaults, labels, publishers...) and the content folders `templates/`, `personas/` and
`destinations/`, which sit under the workspace's own (Settings.layers).

Where the pack comes from, first that applies:

1. The user config's `orgs.<name>.path` (userconfig.py): a local clone, used as it is, whatever its commit. `org
   status` and `doctor` warn when its HEAD is not the pin.
2. The cache, `$DOCKITCHEN_CACHE/orgs/<name>/<rev>/` (default `$XDG_CACHE_HOME/dockitchen`, else
   `~/.cache/dockitchen`). A checkout counts only when it holds the marker file written after it finished, so reading
   a cached pack costs one stat and no git call.
3. A fresh checkout into the cache: `git clone --no-checkout <repo>` and `git checkout --detach <rev>`.

When none works (offline with no cache, a rev the repo no longer has), OrgError names `dockitchen org fetch`. Nothing
falls back to the product's defaults: that would publish different output.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from dockitchen.workspace import (FILE, WorkspaceError, _defaults, _mapping, _opt_str, _path, _path_map, _paths,
                                  _rel_paths, _str_map)
from dockitchen.engine import memo

PACK_FILE = "dockitchen.org.yaml"
MARKER = ".dockitchen-checkout"           # written last: a checkout without it is unfinished and never trusted
CACHE_ENV = "DOCKITCHEN_CACHE"
NAME = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
REV = re.compile(r"\A[0-9a-f]{7,40}\Z")
# The keys a pack may set (call 4), besides `name`. `venvs` and `site_repo` are paths on one machine: never pack keys.
PATH_KEYS = ("actions", "agent_rules", "instructions")
LIST_KEYS = ("plugin_deps", "plugin_pythonpath")
MAP_KEYS = ("defaults", "audiences", "legacy_kinds")
STR_MAP_KEYS = ("publish_labels", "reviewer_labels", "title_words", "include_labels", "publisher_kinds")
PATH_MAP_KEYS = ("procedures", "publishers", "plugins")
STR_KEYS = ("site_repo_url", "kind_accent", "site_hero_script", "library_title")
REL_LIST_KEYS = ("voice_references",)     # relative paths kept as written (not against the pack root)
PACK_KEYS = ("name", *PATH_KEYS, *LIST_KEYS, *MAP_KEYS, *STR_MAP_KEYS, *PATH_MAP_KEYS, *STR_KEYS, *REL_LIST_KEYS)
MACHINE_KEYS = ("venvs", "site_repo")


class OrgError(WorkspaceError):
    """The org pack can't be checked out or read; the message says what to do. A WorkspaceError, so every command
    prints it as one line."""


class PackFileError(WorkspaceError):
    """A command or page would write a file that comes from the org pack's cache checkout (design call 5): pack files
    are read-only through dockitchen. A WorkspaceError, so every command prints it as one line."""


@dataclass(frozen=True)
class OrgSpec:
    """A pack by git repo and rev, or (`path`) a folder inside the workspace; `rel` is that folder as written."""
    name: str
    repo: str | None = None
    rev: str | None = None
    path: Path | None = None          # in-workspace pack: the resolved folder
    rel: str | None = None


@dataclass(frozen=True)
class PackSettings:
    """The pack file's keys, its paths resolved against the pack root."""
    name: str
    root: Path
    actions: Path | None = None
    agent_rules: Path | None = None
    instructions: Path | None = None
    plugin_deps: tuple[Path, ...] = ()
    plugin_pythonpath: tuple[Path, ...] = ()
    defaults: dict = field(default_factory=dict)
    audiences: dict = field(default_factory=dict)
    legacy_kinds: dict = field(default_factory=dict)
    publish_labels: dict[str, str] = field(default_factory=dict)
    reviewer_labels: dict[str, str] = field(default_factory=dict)
    title_words: dict[str, str] = field(default_factory=dict)
    include_labels: dict[str, str] = field(default_factory=dict)
    publisher_kinds: dict[str, str] = field(default_factory=dict)
    procedures: dict[str, Path] = field(default_factory=dict)
    publishers: dict[str, Path] = field(default_factory=dict)
    plugins: dict[str, Path] = field(default_factory=dict)
    site_repo_url: str | None = None
    kind_accent: str | None = None
    site_hero_script: str | None = None
    library_title: str | None = None
    voice_references: tuple[str, ...] = ()
    extra: dict = field(default_factory=dict)     # keys this version does not read


def _is_url(repo: str) -> bool:
    """A git URL (`scheme://...` or scp-like `user@host:path`), not a local path."""
    return "://" in repo or bool(re.match(r"\A[^/]+@[^/]+:", repo))


def spec_from(value, root: Path) -> OrgSpec:
    """The workspace file's `org:` value as an OrgSpec. A local repo path resolves against the workspace root."""
    if not isinstance(value, dict):
        raise OrgError(f"{FILE}: org must be a mapping {{name, repo, rev}} or {{name, path}}, got {value!r}")
    name, repo, rev = (value.get(k) for k in ("name", "repo", "rev"))
    if not isinstance(name, str) or not NAME.match(name):
        raise OrgError(f"{FILE}: org.name must be letters, digits, '-', '_' or '.', got {name!r}")
    if value.get("path") is not None:
        if repo is not None or rev is not None:
            raise OrgError(f"{FILE}: org.path (a pack inside the workspace) can't be combined with org.repo or "
                           "org.rev; keep path, or keep repo and rev")
        return _path_spec(name, value["path"], Path(root))
    if not isinstance(repo, str) or not repo.strip():
        raise OrgError(f"{FILE}: org.repo must be a git URL or path, got {repo!r}")
    if not isinstance(rev, str) or not REV.match(rev):
        raise OrgError(f"{FILE}: org.rev must be a commit sha (7 to 40 hex digits), got {rev!r}; "
                       "set it with dockitchen org update")
    if not _is_url(repo) and not Path(repo).expanduser().is_absolute():
        repo = os.path.normpath(Path(root) / repo)
    return OrgSpec(name, repo, rev)


def _path_spec(name: str, path, root: Path) -> OrgSpec:
    bad = OrgError(f"{FILE}: org.path must be a folder inside the workspace, given relative to it, got {path!r}")
    if not isinstance(path, str) or not path.strip() or Path(path).expanduser().is_absolute() or path.startswith("~"):
        raise bad
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root.resolve()) or resolved == root.resolve():
        raise bad
    return OrgSpec(name, path=resolved, rel=Path(os.path.normpath(path)).as_posix())


def workspace_spec(root: Path) -> OrgSpec | None:
    """The `org:` of the workspace file in `root`, read without loading the pack (the `org` commands use it when the
    pack does not load)."""
    import yaml
    f = Path(root) / FILE
    try:
        data = memo.safe_load(f.read_text()) or {}
    except (OSError, yaml.YAMLError) as e:
        raise WorkspaceError(f"{f}: {e}") from None
    value = data.get("org") if isinstance(data, dict) else None
    return None if value is None else spec_from(value, Path(root))


def cache_base() -> Path:
    env = os.environ.get(CACHE_ENV)
    if env:
        return Path(env).expanduser().resolve()
    xdg = os.environ.get("XDG_CACHE_HOME")
    return ((Path(xdg).expanduser() if xdg else Path.home() / ".cache") / "dockitchen").resolve()


def cache_dir(spec: OrgSpec) -> Path:
    return cache_base() / "orgs" / spec.name / spec.rev


# Variables a git hook (or any caller inside a repo) sets that would point our git at another repo.
GIT_REPO_VARS = ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_PREFIX")
GIT_TIMEOUT = 120


def _git_env() -> dict[str, str]:
    """The environment for git: no repo-redirecting variables, and never a prompt (credentials, SSH host key or
    passphrase), so a server job fails fast instead of hanging."""
    env = {k: v for k, v in os.environ.items() if k not in GIT_REPO_VARS}
    env["GIT_TERMINAL_PROMPT"] = "0"
    if "GIT_SSH_COMMAND" not in env and not _configured_ssh_command(env):
        env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"   # the env beats git config, so only when the user set neither
    return env


def _configured_ssh_command(env: dict[str, str]) -> bool:
    """True when the user's global/system git config sets core.sshCommand."""
    try:
        p = subprocess.run(["git", "config", "--get", "core.sshCommand"], capture_output=True, text=True, env=env,
                           timeout=GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return p.returncode == 0 and bool(p.stdout.strip())


def _git(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    """git in `cwd` (see _git_env). Tests replace this to prove a cached pack runs no git."""
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=_git_env(),
                          timeout=GIT_TIMEOUT)


def _finished(d: Path) -> bool:
    """A checkout counts only once its marker is written (the last step of fetch)."""
    return (d / MARKER).is_file()


def _discard(d: Path) -> bool:
    """Remove an unfinished checkout. Another process may finish one into `d` at any moment, so check again just
    before, and move it aside atomically before deleting; a finished one moved aside by that race is put back.
    True when `d` turned out to be finished (use it)."""
    if _finished(d):
        return True
    trash = d.parent / f".trash-{d.name}-{os.getpid()}-{os.urandom(4).hex()}"
    try:
        d.rename(trash)
    except FileNotFoundError:
        return _finished(d)
    if _finished(trash):                               # finished between the check and the move: put it back
        try:
            trash.rename(d)
            return True
        except OSError:
            pass
    shutil.rmtree(trash, ignore_errors=True)
    return _finished(d)


def _tail(p: subprocess.CompletedProcess) -> str:
    lines = [ln.strip() for ln in (p.stderr or p.stdout).splitlines() if ln.strip() and not ln.startswith("hint:")]
    return " ".join(lines)[-300:]


def _fetch_error(spec: OrgSpec, why: str) -> OrgError:
    return OrgError(f"org {spec.name}: can't check out {spec.rev} from {spec.repo} ({why}); "
                    "run `dockitchen org fetch` where the repo is reachable, or pin another rev with "
                    "`dockitchen org update`")


def fetch(spec: OrgSpec) -> Path:
    """The cached checkout of the pin, made now when it is missing or unfinished."""
    d = cache_dir(spec)
    if _finished(d):
        return d
    d.parent.mkdir(parents=True, exist_ok=True)
    if d.exists() and _discard(d):                     # an interrupted checkout: start over, unless another
        return d                                       # process just finished it
    tmp = Path(tempfile.mkdtemp(dir=d.parent, prefix=f".{spec.rev}-"))
    try:
        p = _git("clone", "--quiet", "--no-checkout", "--", spec.repo, str(tmp))
        if p.returncode != 0:
            raise _fetch_error(spec, _tail(p))
        p = _git("checkout", "--quiet", "--detach", spec.rev, cwd=tmp)
        if p.returncode != 0:
            raise _fetch_error(spec, _tail(p))
        head = _git("rev-parse", "HEAD", cwd=tmp).stdout.strip()
        if not head.startswith(spec.rev):
            raise _fetch_error(spec, f"{spec.rev} names {head}, not a commit")
        (tmp / MARKER).write_text(head + "\n")
        try:
            tmp.rename(d)
        except OSError:                                # another process finished first
            if not _finished(d):
                raise
    except subprocess.TimeoutExpired:
        raise _fetch_error(spec, "git timed out") from None
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
    return d


def checkout(spec: OrgSpec) -> Path:
    """The pack root: the user config's local clone, else the in-workspace folder (`path`), else the cached checkout
    of the pin (made when missing)."""
    from dockitchen import userconfig
    local = userconfig.org_override(spec.name)
    if local is not None:
        if not (local / PACK_FILE).is_file():
            raise OrgError(f"org {spec.name}: the user config ({userconfig.path()}) points it at {local}, which has "
                           f"no {PACK_FILE}; fix or remove orgs.{spec.name}.path in the user config")
        return local.resolve()
    if spec.path is not None:
        if not (spec.path / PACK_FILE).is_file():
            raise OrgError(f"org {spec.name}: the pack folder {spec.rel} has no {PACK_FILE}; add that file there or "
                           f"fix org.path in {FILE}")
        return spec.path
    return fetch(spec)


def is_override(settings) -> bool:
    """True when the workspace's pack root is the user config's local clone (`orgs.<name>.path`), where dockitchen
    may write pack files; False without a pack or with the cache checkout."""
    if settings.org is None or settings.org_root is None:
        return False
    from dockitchen import userconfig
    local = userconfig.org_override(settings.org.name)
    return local is not None and local.resolve() == Path(settings.org_root).resolve()


def read(name: str, root: Path) -> PackSettings:
    """The pack file in `root`, its paths resolved against `root`."""
    import yaml
    f = root / PACK_FILE
    try:
        data = memo.safe_load(f.read_text())
    except (OSError, yaml.YAMLError) as e:
        raise OrgError(f"{f}: {e}") from None
    data = {} if data is None else data
    if not isinstance(data, dict):
        raise OrgError(f"{f}: expected a mapping of keys to values")
    machine = [k for k in MACHINE_KEYS if k in data]
    if machine:
        raise OrgError(f"{f}: {', '.join(machine)} name paths on one machine; set them in the workspace file, "
                       "not the org pack")
    if data.get("name") is not None and data["name"] != name:
        raise OrgError(f"{f}: this pack is named {data['name']!r}, but the workspace's org.name is {name!r}; fix "
                       f"`name:` in the pack or `org.name` in {FILE}")
    src = str(f)
    try:
        pack = PackSettings(
            name=name, root=root,
            **{k: None if data.get(k) is None else _path(root, data[k], k, src) for k in PATH_KEYS},
            **{k: _paths(root, data.get(k), k, src) for k in LIST_KEYS},
            **{k: (_defaults if k == "defaults" else _mapping)(data, k, src) for k in MAP_KEYS},
            **{k: _str_map(data, k, src) for k in STR_MAP_KEYS},
            **{k: _path_map(root, data, k, src) for k in PATH_MAP_KEYS},
            **{k: _opt_str(data, k, src) for k in STR_KEYS},
            **{k: _rel_paths(data, k, src) for k in REL_LIST_KEYS},
            extra={k: v for k, v in data.items() if k not in PACK_KEYS})
    except OrgError:
        raise
    except WorkspaceError as e:
        raise OrgError(str(e)) from None
    _check_inside(pack, f)
    return pack


def _check_inside(pack: PackSettings, f: Path) -> None:
    """Every path the pack file names stays inside the pack root (no absolute path, no `..` out of it)."""
    found = [(k, getattr(pack, k)) for k in PATH_KEYS]
    found += [(k, p) for k in LIST_KEYS for p in getattr(pack, k)]
    found += [(f"{k}.{n}", p) for k in PATH_MAP_KEYS for n, p in getattr(pack, k).items()]
    for key, p in found:
        if p is not None and not p.is_relative_to(pack.root):
            raise OrgError(f"{f}: {key} points outside the pack ({p}); use a path relative to the pack root, "
                           "inside it")


def load(spec: OrgSpec) -> PackSettings:
    """Check the pack out (checkout) and read its `dockitchen.org.yaml`."""
    root = checkout(spec)
    return read(spec.name, root)


def status(spec: OrgSpec, settings=None) -> dict:
    """{"name", "repo", "rev", "root", "override", "head", "warning", "error", "shadowed"}. `warning`: the local
    override is at another commit than the pin. `error`: the OrgError text when the pack does not load. `shadowed`:
    the pack's content files the workspace has its own copy of (given the workspace's settings)."""
    from dockitchen import userconfig
    out = {"name": spec.name, "repo": spec.repo, "rev": spec.rev, "path": spec.rel, "root": None, "override": None, "head": None,
           "warning": None, "error": None, "shadowed": []}
    local = userconfig.org_override(spec.name)
    if local is not None:
        out["override"] = str(local.resolve())
    try:
        root = checkout(spec)
    except OrgError as e:
        out["error"] = str(e)
        return out
    out["root"] = str(root)
    if spec.path is not None:
        # the workspace's own commit pins it: no head, no drift
        if local is not None:
            out["warning"] = (f"warning: user config orgs.{spec.name}.path overrides the pack in this workspace at "
                              f"{spec.rel}; remove it to use the workspace's pack")
    elif local is not None:
        head = _git("rev-parse", "HEAD", cwd=root).stdout.strip() or None
        out["head"] = head
        if not head or not head.startswith(spec.rev):
            out["warning"] = (f"using local pack at {root} ({(head or 'no commit')[:7]}), "
                              f"workspace pins {spec.rev[:7]}")
    else:
        marker = root / MARKER
        out["head"] = marker.read_text().strip() if marker.is_file() else None
    if settings is not None:
        out["shadowed"] = shadowed(settings, root)
    return out


def shadowed(settings, pack_root: Path) -> list[str]:
    """The pack's content files (`<kind>/<path>`) the workspace's own content folders also hold: the workspace's win."""
    out = []
    for kind in ("templates", "personas", "destinations"):
        base = pack_root / kind
        # the workspace layer: the first layer that is not the pack's own folder (a path pack with no folder of its
        # own for this kind lists the pack first, and the workspace's absent folder second)
        own = next((d for d in settings.layers(kind) if d.resolve() != base.resolve()), None)
        if own is None or not base.is_dir():
            continue
        for f in sorted(base.rglob("*")):
            rel = f.relative_to(base)
            if f.is_file() and (own / rel).is_file():
                out.append(f"{kind}/{rel.as_posix()}")
    return out


def remote_main(spec: OrgSpec) -> str:
    """The sha of the pack repo's `main` branch."""
    p = _git("ls-remote", "--", spec.repo, "refs/heads/main")
    sha = p.stdout.split()[0] if p.returncode == 0 and p.stdout.split() else None
    if not sha:
        raise OrgError(f"org {spec.name}: can't read main from {spec.repo} ({_tail(p) or 'no main branch'})")
    return sha


def rewrite_rev(text: str, old: str, new: str) -> str:
    """The workspace file's text with `rev: <old>` (in `org:`) changed to `rev: <new>`; everything else unchanged."""
    pattern = re.compile(r"(\brev:\s*['\"]?)" + re.escape(old) + r"(?![0-9a-f])")
    out, n = pattern.subn(lambda m: m.group(1) + new, text)
    if n != 1:
        raise OrgError(f"{FILE}: found `rev: {old}` {n} times, expected once; edit org.rev by hand")
    return out
