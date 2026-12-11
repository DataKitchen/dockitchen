"""Organization packs: the `org:` key of the workspace file.

    org: {name: acme, repo: git@example.com:acme/dockitchen-acme.git, rev: <commit sha>}

A pack is a git repo pinned by commit. Its root holds `dockitchen.org.yaml` (the keys an organization shares: actions,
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

from dockitchen.workspace import (FILE, WorkspaceError, _mapping, _opt_str, _path, _path_map, _paths, _str_map)

PACK_FILE = "dockitchen.org.yaml"
MARKER = ".dockitchen-checkout"           # written last: a checkout without it is unfinished and never trusted
CACHE_ENV = "DOCKITCHEN_CACHE"
NAME = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
REV = re.compile(r"\A[0-9a-f]{7,40}\Z")
# The keys a pack may set (call 4), besides `name`. `venvs` and `site_repo` are paths on one machine: never pack keys.
PATH_KEYS = ("actions", "agent_rules", "instructions")
LIST_KEYS = ("plugin_deps", "plugin_pythonpath")
MAP_KEYS = ("defaults", "audiences", "legacy_kinds")
STR_MAP_KEYS = ("publish_labels", "reviewer_labels", "title_words", "include_labels")
PATH_MAP_KEYS = ("procedures", "publishers")
STR_KEYS = ("site_repo_url", "kind_accent")
PACK_KEYS = ("name", *PATH_KEYS, *LIST_KEYS, *MAP_KEYS, *STR_MAP_KEYS, *PATH_MAP_KEYS, *STR_KEYS)
MACHINE_KEYS = ("venvs", "site_repo")


class OrgError(WorkspaceError):
    """The org pack can't be checked out or read; the message says what to do. A WorkspaceError, so every command
    prints it as one line."""


@dataclass(frozen=True)
class OrgSpec:
    name: str
    repo: str
    rev: str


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
    procedures: dict[str, Path] = field(default_factory=dict)
    publishers: dict[str, Path] = field(default_factory=dict)
    site_repo_url: str | None = None
    kind_accent: str | None = None
    extra: dict = field(default_factory=dict)     # keys this version does not read


def _is_url(repo: str) -> bool:
    """A git URL (`scheme://...` or scp-like `user@host:path`), not a local path."""
    return "://" in repo or bool(re.match(r"\A[^/]+@[^/]+:", repo))


def spec_from(value, root: Path) -> OrgSpec:
    """The workspace file's `org:` value as an OrgSpec. A local repo path resolves against the workspace root."""
    if not isinstance(value, dict):
        raise OrgError(f"{FILE}: org must be a mapping {{name, repo, rev}}, got {value!r}")
    name, repo, rev = (value.get(k) for k in ("name", "repo", "rev"))
    if not isinstance(name, str) or not NAME.match(name):
        raise OrgError(f"{FILE}: org.name must be letters, digits, '-', '_' or '.', got {name!r}")
    if not isinstance(repo, str) or not repo.strip():
        raise OrgError(f"{FILE}: org.repo must be a git URL or path, got {repo!r}")
    if not isinstance(rev, str) or not REV.match(rev):
        raise OrgError(f"{FILE}: org.rev must be a commit sha (7 to 40 hex digits), got {rev!r}; "
                       "set it with dockitchen org update")
    if not _is_url(repo) and not Path(repo).expanduser().is_absolute():
        repo = os.path.normpath(Path(root) / repo)
    return OrgSpec(name, repo, rev)


def workspace_spec(root: Path) -> OrgSpec | None:
    """The `org:` of the workspace file in `root`, read without loading the pack (the `org` commands use it when the
    pack does not load)."""
    import yaml
    f = Path(root) / FILE
    try:
        data = yaml.safe_load(f.read_text()) or {}
    except (OSError, yaml.YAMLError) as e:
        raise WorkspaceError(f"{f}: {e}") from None
    value = data.get("org") if isinstance(data, dict) else None
    return None if value is None else spec_from(value, Path(root))


def cache_base() -> Path:
    env = os.environ.get(CACHE_ENV)
    if env:
        return Path(env).expanduser().resolve()
    xdg = os.environ.get("XDG_CACHE_HOME")
    return (Path(xdg).expanduser() if xdg else Path.home() / ".cache") / "dockitchen"


def cache_dir(spec: OrgSpec) -> Path:
    return cache_base() / "orgs" / spec.name / spec.rev


def _git(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    """git, never prompting for credentials. Tests replace this to prove a cached pack runs no git."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=env, timeout=600)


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
    if (d / MARKER).is_file():
        return d
    d.parent.mkdir(parents=True, exist_ok=True)
    if d.exists():                                     # an interrupted checkout: start over
        shutil.rmtree(d)
    tmp = Path(tempfile.mkdtemp(dir=d.parent, prefix=f".{spec.rev}-"))
    try:
        p = _git("clone", "--quiet", "--no-checkout", spec.repo, str(tmp))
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
            if not (d / MARKER).is_file():
                raise
    except subprocess.TimeoutExpired:
        raise _fetch_error(spec, "git timed out") from None
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
    return d


def checkout(spec: OrgSpec) -> Path:
    """The pack root: the user config's local clone, else the cached checkout of the pin (made when missing)."""
    from dockitchen import userconfig
    local = userconfig.org_override(spec.name)
    if local is not None:
        if not (local / PACK_FILE).is_file():
            raise OrgError(f"org {spec.name}: the user config ({userconfig.path()}) points it at {local}, which has "
                           f"no {PACK_FILE}")
        return local.resolve()
    return fetch(spec)


def read(name: str, root: Path) -> PackSettings:
    """The pack file in `root`, its paths resolved against `root`."""
    import yaml
    f = root / PACK_FILE
    try:
        data = yaml.safe_load(f.read_text())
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
        raise OrgError(f"{f}: this pack is named {data['name']!r}, but the workspace's org.name is {name!r}")
    src = str(f)
    try:
        return PackSettings(
            name=name, root=root,
            **{k: None if data.get(k) is None else _path(root, data[k], k, src) for k in PATH_KEYS},
            **{k: _paths(root, data.get(k), k, src) for k in LIST_KEYS},
            **{k: _mapping(data, k, src) for k in MAP_KEYS},
            **{k: _str_map(data, k, src) for k in STR_MAP_KEYS},
            **{k: _path_map(root, data, k, src) for k in PATH_MAP_KEYS},
            **{k: _opt_str(data, k, src) for k in STR_KEYS},
            extra={k: v for k, v in data.items() if k not in PACK_KEYS})
    except OrgError:
        raise
    except WorkspaceError as e:
        raise OrgError(str(e)) from None


def load(spec: OrgSpec) -> PackSettings:
    """Check the pack out (checkout) and read its `dockitchen.org.yaml`."""
    root = checkout(spec)
    return read(spec.name, root)


def status(spec: OrgSpec, settings=None) -> dict:
    """{"name", "repo", "rev", "root", "override", "head", "warning", "error", "shadowed"}. `warning`: the local
    override is at another commit than the pin. `error`: the OrgError text when the pack does not load. `shadowed`:
    the pack's content files the workspace has its own copy of (given the workspace's settings)."""
    from dockitchen import userconfig
    out = {"name": spec.name, "repo": spec.repo, "rev": spec.rev, "root": None, "override": None, "head": None,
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
    if local is not None:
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
        own = getattr(settings, kind) or settings.root / kind
        base = pack_root / kind
        if not base.is_dir():
            continue
        for f in sorted(base.rglob("*")):
            rel = f.relative_to(base)
            if f.is_file() and (own / rel).is_file():
                out.append(f"{kind}/{rel.as_posix()}")
    return out


def remote_main(spec: OrgSpec) -> str:
    """The sha of the pack repo's `main` branch."""
    p = _git("ls-remote", spec.repo, "refs/heads/main")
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
