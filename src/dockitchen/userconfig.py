"""The user's own list of workspaces: `$XDG_CONFIG_HOME/dockitchen/config.yaml`, else `~/.config/dockitchen/config.yaml`.

    current: docs-team
    workspaces:
      docs-team: {path: /Users/me/docs-repo, remote: <origin url>, branch: main}
    orgs:
      acme: {path: /Users/me/acme-pack}     # use this local clone of the `acme` org pack instead of the pinned commit
    models:                                 # the model per role, over the workspace's defaults.models (optional)
      writer: anthropic:claude-sonnet-5-5
    backend: claude-cli                     # the backend for a model string with no `provider:` prefix (optional)

It names workspaces and records which one `dockitchen` uses when the current folder is in none, and the user's own
model choices (backends.ROLES; backends.resolve_model). It holds no secrets (no API keys) and never changes a
workspace's files. docs/reference/user-config.md describes it.
"""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from dockitchen.workspace import FILE, WorkspaceError
from dockitchen.engine import memo

NAME = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]*\Z")


def path() -> Path:
    override = os.environ.get("DOCKITCHEN_USER_CONFIG")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base).expanduser() if base else Path.home() / ".config") / "dockitchen" / "config.yaml"


def load() -> dict:
    """{"current": name or None, "workspaces": {name: {"path", "remote", "branch"}}, "orgs": {name: {"path"}},
    "models": {role: model string}, "backend": name or None}; empty when there is no file."""
    import yaml
    f = path()
    try:
        data = memo.safe_load(f.read_text()) if f.is_file() else None
    except (OSError, yaml.YAMLError) as e:
        raise WorkspaceError(f"{f}: {e}") from None
    if data is None:
        data = {}
    if not isinstance(data, dict) or not isinstance(data.get("workspaces") or {}, dict) \
            or not isinstance(data.get("orgs") or {}, dict):
        raise WorkspaceError(f"{f}: expected `current:` and `workspaces:` and `orgs:` mappings")
    models = data.get("models") or {}
    if not isinstance(models, dict) or not all(isinstance(v, str) for v in models.values()):
        raise WorkspaceError(f"{f}: `models:` must map a role to a model string, e.g. writer: anthropic:claude-sonnet-5-5")
    backend = data.get("backend")
    if backend is not None and not isinstance(backend, str):
        raise WorkspaceError(f"{f}: `backend:` must be a backend name, e.g. claude-cli")
    entries = lambda key: {str(k): dict(v) if isinstance(v, dict) else {"path": v}  # noqa: E731
                           for k, v in (data.get(key) or {}).items()}
    return {"current": data.get("current"), "workspaces": entries("workspaces"), "orgs": entries("orgs"),
            "models": {str(k): v for k, v in models.items()}, "backend": backend}


def org_override(name: str) -> Path | None:
    """The local clone `orgs.<name>.path` points the org pack `name` at, or None."""
    value = (load()["orgs"].get(name) or {}).get("path")
    return Path(str(value)).expanduser() if value else None


def save(cfg: dict) -> None:
    """Write the file atomically (a temp file in the same folder, then a rename)."""
    import yaml
    f = path()
    f.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=f.parent, prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as out:
            data = {"current": cfg.get("current"), "workspaces": cfg.get("workspaces") or {}}
            for key in ("orgs", "models", "backend"):
                if cfg.get(key):
                    data[key] = cfg[key]
            yaml.safe_dump(data, out, sort_keys=False)
        os.replace(tmp, f)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def add(name: str, path_: str | Path, remote: str | None = None, branch: str | None = None) -> dict:
    """Record a workspace under a name. The folder must hold the workspace file. The first one added becomes current."""
    if not NAME.match(name):
        raise WorkspaceError(f"workspace name '{name}' must be letters, digits, '-', '_' or '.' (no '/' or '~')")
    root = Path(path_).expanduser().resolve()
    if not (root / FILE).is_file():
        raise WorkspaceError(f"{root} has no {FILE}; run `dockitchen init` there first")
    cfg = load()
    entry = {"path": str(root)}
    if remote:
        entry["remote"] = remote
    if branch:
        entry["branch"] = branch
    cfg["workspaces"][name] = entry
    if not cfg.get("current"):
        cfg["current"] = name
    save(cfg)
    return entry


def _known(cfg: dict, name: str) -> None:
    if name not in cfg["workspaces"]:
        names = ", ".join(sorted(cfg["workspaces"])) or "none"
        raise WorkspaceError(f"unknown workspace '{name}'; known: {names} (dockitchen workspace list)")


def remove(name: str) -> None:
    """Forget a name. The workspace's folder is not touched."""
    cfg = load()
    _known(cfg, name)
    del cfg["workspaces"][name]
    if cfg.get("current") == name:
        cfg["current"] = None
    save(cfg)


def use(name: str) -> None:
    cfg = load()
    _known(cfg, name)
    cfg["current"] = name
    save(cfg)
