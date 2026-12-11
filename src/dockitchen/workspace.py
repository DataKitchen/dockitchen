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

The workspace is $DOCKITCHEN_WORKSPACE, else the nearest folder at or above the current directory holding the file.
"""
from __future__ import annotations

import functools
import os
from dataclasses import dataclass, field
from pathlib import Path

FILE = "dockitchen.workspace.yaml"
ENV = "DOCKITCHEN_WORKSPACE"


class WorkspaceError(Exception):
    """No workspace, or its file can't be read; the message says what to do."""


def workspace_root(start: Path | None = None) -> Path:
    env = os.environ.get(ENV)
    if env:
        root = Path(env).expanduser()
        if not (root / FILE).is_file():
            raise WorkspaceError(f"{ENV}={env} has no {FILE}")
        return root.resolve()
    start = Path(start) if start is not None else Path.cwd()
    for d in (start, *start.parents):
        if (d / FILE).is_file():
            return d.resolve()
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
    extra: dict = field(default_factory=dict)     # keys this version does not read (Step 2.1 adds them)

    def as_json(self) -> dict:
        s = lambda p: None if p is None else str(p)  # noqa: E731
        return {"root": s(self.root), "docs": s(self.docs), "state": s(self.state), "actions": s(self.actions),
                "site_repo": s(self.site_repo), "plugin_deps": [s(p) for p in self.plugin_deps],
                "plugin_pythonpath": [s(p) for p in self.plugin_pythonpath],
                "venvs": {k: s(v) for k, v in self.venvs.items()}, "agent_rules": s(self.agent_rules),
                "instructions": s(self.instructions), "extra": self.extra}


KEYS = ("docs", "state", "actions", "site_repo", "plugin_deps", "plugin_pythonpath", "venvs", "agent_rules",
        "instructions")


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


def _from_mapping(root: Path, data: dict) -> Settings:
    opt = lambda k: None if data.get(k) is None else _path(root, data[k], k)  # noqa: E731
    venvs = data.get("venvs") or {}
    if not isinstance(venvs, dict):
        raise WorkspaceError(f"{FILE}: venvs must map a name to a python path, got {venvs!r}")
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


def main(argv: list[str] | None = None) -> int:
    """`dockitchen workspace [--json]`: the workspace this command finds, and every path it resolves."""
    import argparse
    import json
    ap = argparse.ArgumentParser(prog="dockitchen workspace", description="Show the workspace and its paths")
    ap.add_argument("--json", action="store_true", help="print the settings as JSON")
    a = ap.parse_args(argv)
    from dockitchen import __version__
    data = {"version": __version__, **settings().as_json()}     # the skill compares it with its own version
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
