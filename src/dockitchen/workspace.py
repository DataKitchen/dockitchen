"""The workspace: the folder holding `dockitchen.workspace.yaml`, and the paths it names.

DocKitchen never computes a workspace path from where its own code is installed. Every path comes from this file,
relative to the folder that holds it:

    docs: writing                 # the documents (default: docs)
    state: .dockitchen            # flow_canvases.json, library.json, library/ (default: .dockitchen)
    actions: <dir>                # `run: actions/x.py` steps resolve under <dir>/actions/ (default: the package)
    site_repo: ../website         # the website repo the website publishers write into (no default)
    plugin_deps: [a.py, logo.png] # files hashed into a template plugin's `deps` input
    plugin_pythonpath: [lib]      # PYTHONPATH for template plugins run in another venv
    venvs: {name: path/to/python} # interpreters a template plugin may name with `venv:`
    agent_rules: rules.md         # workspace rules for the agent
    instructions: panel.html      # an HTML fragment the Instructions panel shows as an extra tab (no default)
    templates: <dir>              # the content folders (default: <root>/templates, personas, destinations)
    personas: <dir>
    destinations: <dir>
    requires: dockitchen>=X.Y.Z   # the version this workspace needs (>= or == only); upgrade_hint: what to do
    defaults / audiences / legacy_kinds: {...}             # maps the engine reads
    publish_labels / reviewer_labels / title_words: {...}  # string-to-string maps the pages read
    site_repo_url: <url>          # the website repo's clone URL
    procedures: {name: path}      # procedure files the pages and messages name: canvas, library, geo
    git: {sync: manual|auto}      # default manual

docs/reference/workspace-file.md documents every key.

The workspace is, in order: `--workspace` (it sets $DOCKITCHEN_WORKSPACE), $DOCKITCHEN_WORKSPACE (a name or a path),
the nearest folder at or above the current directory holding the file, the `current` workspace in the user's config
(userconfig.py).
"""
from __future__ import annotations

import functools
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

FILE = "dockitchen.workspace.yaml"
ENV = "DOCKITCHEN_WORKSPACE"


class WorkspaceError(Exception):
    """No workspace, or its file can't be read; the message says what to do."""


def resolve(value: str, source: str = "") -> Path:
    """The workspace folder a `--workspace` / $DOCKITCHEN_WORKSPACE value names. A value with `/` or `~`, or a folder
    here that holds the workspace file, is a path; anything else is a name in the user's config."""
    if "/" in value or "~" in value or (Path(value) / FILE).is_file():
        root = Path(value).expanduser()
        if not (root / FILE).is_file():
            raise WorkspaceError(f"{source}{value} has no {FILE}")
        return root.resolve()
    from dockitchen import userconfig
    workspaces = userconfig.load()["workspaces"]
    if value not in workspaces:
        raise WorkspaceError(f"unknown workspace '{value}'; known: {', '.join(sorted(workspaces)) or 'none'} "
                             "(dockitchen workspace list)")
    root = Path(str(workspaces[value].get("path") or "")).expanduser()
    if not (root / FILE).is_file():
        raise WorkspaceError(f"workspace '{value}' points to {root}, which has no {FILE} "
                             "(dockitchen workspace list)")
    return root.resolve()


def workspace_root(start: Path | None = None) -> Path:
    """$DOCKITCHEN_WORKSPACE (the `--workspace` flag sets it; a name or a path), else the nearest folder at or above
    `start` (default: the current folder) holding the file, else the config's `current` workspace."""
    env = os.environ.get(ENV)
    if env:
        return resolve(env, f"{ENV}=")
    start = Path(start) if start is not None else Path.cwd()
    for d in (start, *start.parents):
        if (d / FILE).is_file():
            return d.resolve()
    from dockitchen import userconfig
    cfg = userconfig.load()
    if cfg.get("current"):
        return resolve(cfg["current"])
    raise WorkspaceError(f"no {FILE} in {start} or any folder above it; cd into a workspace or set {ENV}")


@dataclass(frozen=True)
class Settings:
    root: Path
    docs: Path
    state: Path
    actions: Path | None
    site_repo: Path | None
    plugin_deps: tuple[Path, ...]
    plugin_pythonpath: tuple[Path, ...]
    venvs: dict[str, Path]
    agent_rules: Path | None
    instructions: Path | None = None
    templates: Path | None = None                 # None: <root>/templates (engine.content.content_dir)
    personas: Path | None = None
    destinations: Path | None = None
    requires: str | None = None                   # "dockitchen>=X.Y.Z" or "dockitchen==X.Y.Z" (requires_status)
    upgrade_hint: str | None = None
    defaults: dict = field(default_factory=dict)
    audiences: dict = field(default_factory=dict)
    legacy_kinds: dict = field(default_factory=dict)
    publish_labels: dict[str, str] = field(default_factory=dict)
    reviewer_labels: dict[str, str] = field(default_factory=dict)
    title_words: dict[str, str] = field(default_factory=dict)
    site_repo_url: str | None = None
    procedures: dict[str, Path] = field(default_factory=dict)
    git: dict = field(default_factory=lambda: {"sync": "manual"})
    extra: dict = field(default_factory=dict)     # keys this version does not read

    def as_json(self) -> dict:
        s = lambda p: None if p is None else str(p)  # noqa: E731
        return {"root": s(self.root), "docs": s(self.docs), "state": s(self.state), "actions": s(self.actions),
                "site_repo": s(self.site_repo), "plugin_deps": [s(p) for p in self.plugin_deps],
                "plugin_pythonpath": [s(p) for p in self.plugin_pythonpath],
                "venvs": {k: s(v) for k, v in self.venvs.items()}, "agent_rules": s(self.agent_rules),
                "instructions": s(self.instructions), "templates": s(self.templates), "personas": s(self.personas),
                "destinations": s(self.destinations), "requires": self.requires, "upgrade_hint": self.upgrade_hint,
                "defaults": self.defaults, "audiences": self.audiences, "legacy_kinds": self.legacy_kinds,
                "publish_labels": self.publish_labels, "reviewer_labels": self.reviewer_labels,
                "title_words": self.title_words, "site_repo_url": self.site_repo_url,
                "procedures": {k: s(v) for k, v in self.procedures.items()}, "git": self.git, "extra": self.extra}

    def procedure_paths(self) -> dict[str, str]:
        """The procedure files as pages and messages name them: relative to the workspace root (where the session
        that reads them runs) when they are inside it."""
        return {k: p.relative_to(self.root).as_posix() if p.is_relative_to(self.root) else str(p)
                for k, p in self.procedures.items()}


KEYS = ("docs", "state", "actions", "site_repo", "plugin_deps", "plugin_pythonpath", "venvs", "agent_rules",
        "instructions", "templates", "personas", "destinations", "requires", "upgrade_hint", "defaults", "audiences",
        "legacy_kinds", "publish_labels", "reviewer_labels", "title_words", "site_repo_url", "procedures", "git")
GIT_SYNC = ("manual", "auto")


def _path(root: Path, value, key: str) -> Path:
    """root / value, normalized. The root is already resolved; the value is joined lexically (`..` collapses) and its
    last parts are not resolved, so a venv's bin/python stays the venv's (resolving it gives the base interpreter) and
    a path is the same one the code computed from its own resolved location before the workspace file."""
    if not isinstance(value, str) or not value.strip():
        raise WorkspaceError(f"{FILE}: {key} must be a path, got {value!r}")
    return Path(os.path.normpath(root / Path(value).expanduser()))


def _paths(root: Path, value, key: str) -> tuple[Path, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise WorkspaceError(f"{FILE}: {key} must be a list of paths, got {value!r}")
    return tuple(_path(root, v, key) for v in value)


def _mapping(data: dict, key: str) -> dict:
    value = data.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise WorkspaceError(f"{FILE}: {key} must be a mapping, got {value!r}")
    return value


def _str_map(data: dict, key: str) -> dict[str, str]:
    value = _mapping(data, key)
    bad = [k for k, v in value.items() if v is None or isinstance(v, (dict, list))]
    if bad:
        raise WorkspaceError(f"{FILE}: {key} must map a word to a text, got {bad[0]!r}: {value[bad[0]]!r}")
    return {str(k): str(v) for k, v in value.items()}


def _opt_str(data: dict, key: str) -> str | None:
    value = data.get(key)
    if value is not None and not isinstance(value, str):
        raise WorkspaceError(f"{FILE}: {key} must be a text, got {value!r}")
    return value


def _git(data: dict) -> dict:
    git = {"sync": "manual", **_mapping(data, "git")}
    if git["sync"] not in GIT_SYNC:
        raise WorkspaceError(f"{FILE}: git.sync must be manual or auto, got {git['sync']!r}")
    return git


def _from_mapping(root: Path, data: dict) -> Settings:
    opt = lambda k: None if data.get(k) is None else _path(root, data[k], k)  # noqa: E731
    venvs = data.get("venvs") or {}
    if not isinstance(venvs, dict):
        raise WorkspaceError(f"{FILE}: venvs must map a name to a python path, got {venvs!r}")
    procedures = _mapping(data, "procedures")
    return Settings(
        root=root,
        docs=_path(root, data.get("docs") or "docs", "docs"),
        state=_path(root, data.get("state") or ".dockitchen", "state"),
        actions=opt("actions"),
        site_repo=opt("site_repo"),
        plugin_deps=_paths(root, data.get("plugin_deps"), "plugin_deps"),
        plugin_pythonpath=_paths(root, data.get("plugin_pythonpath"), "plugin_pythonpath"),
        venvs={str(k): _path(root, v, f"venvs.{k}") for k, v in venvs.items()},
        agent_rules=opt("agent_rules"),
        instructions=opt("instructions"),
        templates=opt("templates"),
        personas=opt("personas"),
        destinations=opt("destinations"),
        requires=_opt_str(data, "requires"),
        upgrade_hint=_opt_str(data, "upgrade_hint"),
        defaults=_mapping(data, "defaults"),
        audiences=_mapping(data, "audiences"),
        legacy_kinds=_mapping(data, "legacy_kinds"),
        publish_labels=_str_map(data, "publish_labels"),
        reviewer_labels=_str_map(data, "reviewer_labels"),
        title_words=_str_map(data, "title_words"),
        site_repo_url=_opt_str(data, "site_repo_url"),
        procedures={str(k): _path(root, v, f"procedures.{k}") for k, v in procedures.items()},
        git=_git(data),
        extra={k: v for k, v in data.items() if k not in KEYS},
    )


@functools.cache
def _load(root: Path) -> Settings:
    import yaml
    f = root / FILE
    try:
        data = yaml.safe_load(f.read_text())
    except (OSError, yaml.YAMLError) as e:
        raise WorkspaceError(f"{f}: {e}") from None
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise WorkspaceError(f"{f}: expected a mapping of keys to values")
    return _from_mapping(root, data)


def settings(root: Path | None = None) -> Settings:
    """The workspace's settings (cached per root)."""
    return _load(workspace_root() if root is None else Path(root).resolve())


def current() -> Settings | None:
    """The workspace's settings, or None outside any workspace (callers then use their neutral defaults)."""
    try:
        return settings()
    except WorkspaceError:
        return None


def procedure(name: str) -> str | None:
    """One procedure file (`procedures.<name>`) as messages name it, relative to the workspace root; None when the
    workspace has none (the message then names no file)."""
    s = current()
    return s.procedure_paths().get(name) if s is not None else None


def meta_defaults() -> dict:
    """The meta-review settings before a template's review.meta: the engine's defaults overlaid with the
    workspace's `defaults.meta_review`."""
    from dockitchen.engine.runner import JUDGE_MODEL
    out = {"persona": "judges/meta-reviewer", "model": JUDGE_MODEL, "priorities": "", "max_picks": None, "auto": True}
    s = current()
    meta = (s.defaults.get("meta_review") if s is not None else None) or {}
    if not isinstance(meta, dict):
        raise WorkspaceError(f"{FILE}: defaults.meta_review must be a mapping, got {meta!r}")
    out.update(meta)
    return out


_SPEC = re.compile(r"\A\s*(?:dockitchen\s*)?(>=|==)\s*(\d+)\.(\d+)\.(\d+)\s*\Z")


def requires_status(s: Settings, installed: str) -> dict:
    """{"spec", "ok", "message"}: does the installed dockitchen satisfy the workspace's `requires`? Only
    `>=X.Y.Z` and `==X.Y.Z` (optionally after `dockitchen`) are accepted; any other form is not ok."""
    spec = s.requires
    if spec is None:
        return {"spec": None, "ok": True, "message": ""}
    m = _SPEC.match(spec)
    if not m:
        return {"spec": spec, "ok": False,
                "message": f"{FILE}: requires must be dockitchen>=X.Y.Z or dockitchen==X.Y.Z, got {spec!r}"}
    op, want = m.group(1), tuple(int(x) for x in m.groups()[1:])
    h = re.match(r"(\d+)\.(\d+)\.(\d+)", installed)
    have = tuple(int(x) for x in h.groups()) if h else None
    ok = have is not None and (have >= want if op == ">=" else have == want)
    if ok:
        return {"spec": spec, "ok": True, "message": ""}
    msg = f"this workspace requires dockitchen{op}{'.'.join(map(str, want))}; installed {installed}."
    if s.upgrade_hint:
        msg += f" Upgrade: {s.upgrade_hint}"
    return {"spec": spec, "ok": False, "message": msg}


def check_requires(s: Settings, installed: str) -> None:
    """Raise WorkspaceError(message) when the installed version does not satisfy `requires`."""
    st = requires_status(s, installed)
    if not st["ok"]:
        raise WorkspaceError(st["message"])


def main(argv: list[str] | None = None) -> int:
    """`dockitchen workspace [--json]`: the workspace this command finds, and every path it resolves."""
    import argparse
    import json
    if argv and argv[0] in ("list", "add", "use", "remove"):
        from dockitchen import setup_cli
        return setup_cli.main(argv)
    ap = argparse.ArgumentParser(prog="dockitchen workspace", description="Show the workspace and its paths "
                                 "(or: list | add <name> [<path>] | use <name> | remove <name>)")
    ap.add_argument("--json", action="store_true", help="print the settings as JSON")
    a = ap.parse_args(argv)
    from dockitchen import __version__
    s = settings()
    data = {"version": __version__, **s.as_json(),           # the skill compares the version with its own
            "requires": requires_status(s, __version__)}     # reported even when it is not met
    if a.json:
        print(json.dumps(data, indent=1))
        return 0
    for k, v in data.items():
        if isinstance(v, dict):
            print(f"{k}:" + ("" if v else " {}"))
            for n, p in v.items():
                print(f"  {n}: {p}")
        elif isinstance(v, list):
            print(f"{k}: [{', '.join(v)}]")
        else:
            print(f"{k}: {v}")
    return 0
