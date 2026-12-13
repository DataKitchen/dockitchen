"""The plugin registry: backends, steps and destinations, from four places.

Precedence, first wins: the workspace's `plugins:` map, the org pack's `plugins:` map, an installed entry point (group
`dockitchen.plugins`), the bundled code. `shadowed()` lists what lost, `dockitchen plugins` shows both.

No stability promise before 1.0: `API_VERSION` is the integer 1 and a plugin that declares any other value is refused.
Plugins run with the user's full privileges, like any installed package.

An entry point's module exposes `KIND`, `NAME`, `API_VERSION` and the kind's object: `BACKEND` (a class), `STEP` (a
manifest dict) or `DESTINATION` (a class). A `plugins:` map entry names a `plugin.yaml` manifest file; its Plugin's
`obj` is the manifest dict with the manifest's absolute path added as `_path`. What a kind does with `obj` is that
kind's business, not the registry's.
"""
import importlib.metadata
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Optional

import yaml

API_VERSION = 1
GROUP = "dockitchen.plugins"
KINDS = ("backend", "step", "destination")
SCHEMAS = Path(__file__).parent / "schemas"
_ATTR = {"backend": "BACKEND", "step": "STEP", "destination": "DESTINATION"}
_RANK = {"workspace": 0, "pack": 1, "entry-point": 2, "bundled": 3}      # lower wins


class PluginError(Exception):
    def __init__(self, name: str, reason: str, kind: str | None = None, source: str | None = None):
        self.name, self.reason = name, reason
        self.kind, self.source = kind, source           # set for a refused candidate when known; None: unknown
        super().__init__(f"plugin {name!r}: {reason}")


@dataclass
class Plugin:
    name: str
    kind: Literal["backend", "step", "destination"]
    api_version: int
    source: str            # "bundled" | "entry-point:<dist>" | "pack:<path>" | "workspace:<path>"
    obj: object


_bundled: dict[tuple[str, str], Plugin] = {}
_entry: Optional[tuple[list[Plugin], list[PluginError]]] = None       # read once per process


def register_bundled(kind: str, name: str, obj: object) -> None:
    if kind not in KINDS:
        raise PluginError(name, f"unknown kind {kind!r}; one of {', '.join(KINDS)}")
    _bundled[(kind, name)] = Plugin(name, kind, API_VERSION, "bundled", obj)


def _reset() -> None:
    """Forget the cached entry points (a test helper). Bundled registrations stay."""
    global _entry
    _entry = None


def _rank(p: Plugin) -> int:
    return _RANK[p.source.split(":", 1)[0]]


def _check_version(name: str, value) -> None:
    if value != API_VERSION or isinstance(value, bool):
        raise PluginError(name, f"api_version {value!r} is not supported; this dockitchen runs api_version "
                                f"{API_VERSION}")


def _entry_points() -> tuple[list[Plugin], list[PluginError]]:
    global _entry
    if _entry is not None:
        return _entry
    found, bad = [], []
    for ep in importlib.metadata.entry_points(group=GROUP):
        name = getattr(ep, "name", "?")
        try:
            mod = ep.load()
            name = getattr(mod, "NAME", name)
            kind = getattr(mod, "KIND", None)
            if kind not in KINDS:
                raise PluginError(name, f"KIND must be one of {', '.join(KINDS)}, got {kind!r}")
            dist = getattr(getattr(ep, "dist", None), "name", None) or "unknown"
            src = f"entry-point:{dist}"
            try:
                _check_version(name, getattr(mod, "API_VERSION", None))
                if not hasattr(mod, _ATTR[kind]):
                    raise PluginError(name, f"a {kind} plugin must expose {_ATTR[kind]}")
            except PluginError as e:
                e.kind, e.source = kind, src
                raise
            found.append(Plugin(name, kind, API_VERSION, f"entry-point:{dist}", getattr(mod, _ATTR[kind])))
        except PluginError as e:
            e.source = e.source or f"entry-point:{getattr(getattr(ep, 'dist', None), 'name', None) or 'unknown'}"
            bad.append(e)
        except Exception as e:      # a broken plugin must not take the others down
            dist = getattr(getattr(ep, "dist", None), "name", None) or "unknown"
            bad.append(PluginError(name, f"cannot load entry point: {type(e).__name__}: {e}",
                                   source=f"entry-point:{dist}"))
    _entry = (found, bad)
    return _entry


def _manifest_schema() -> dict:
    return json.loads((SCHEMAS / "manifest.schema.json").read_text())


def step_manifest_problems(data: dict) -> list[str]:
    """What a `kind: step` manifest lacks beyond the schema: a non-empty `command`, and no backend key among its
    `secrets` (steps never see backend keys; a step that needs a model calls ctx.model)."""
    from dockitchen.keys import BACKEND_KEYS
    cmd = data.get("command")
    if not isinstance(cmd, list) or not cmd or not all(isinstance(a, str) and a for a in cmd):
        return ["a step needs command: a non-empty list of strings (the argv)"]
    banned = [str(x) for x in data.get("secrets") or [] if str(x) in BACKEND_KEYS]
    if banned:
        return [f"secrets: {', '.join(banned)} is a backend key, which a step never sees; call the model through "
                f"ctx.model instead"]
    return []


def destination_manifest_problems(data: dict) -> list[str]:
    """What a `kind: destination` manifest lacks beyond the schema: `module`, a .py file next to the manifest."""
    mod = data.get("module")
    if not isinstance(mod, str) or not mod.endswith(".py"):
        return ["a destination needs module: a .py file (relative to the manifest) that defines DESTINATION"]
    return []


def _load_manifest(name: str, path: Path, source: str) -> Plugin:
    from dockitchen.engine.templates_lib import check_schema
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as e:
        raise PluginError(name, f"{path}: {e}", source=f"{source}:{path}") from None
    if not isinstance(data, dict):
        raise PluginError(name, f"{path}: the manifest must be a mapping", source=f"{source}:{path}")
    kind = data.get("kind") if data.get("kind") in KINDS else None
    errs = check_schema(data, _manifest_schema(), "manifest")
    if not errs and data["kind"] == "step":
        errs = step_manifest_problems(data)
    elif not errs and data["kind"] == "destination":
        errs = destination_manifest_problems(data)
    if errs:
        raise PluginError(name, f"{path}: " + "; ".join(errs), kind, f"{source}:{path}")
    try:
        _check_version(name, data["api_version"])
    except PluginError as e:
        e.kind, e.source = kind, f"{source}:{path}"
        raise
    return Plugin(name, data["kind"], API_VERSION, f"{source}:{path}", {**data, "_path": str(path)})


def _workspace_plugins() -> tuple[list[Plugin], list[PluginError]]:
    from dockitchen import workspace
    try:
        s = workspace.settings()
    except workspace.WorkspaceError:
        return [], []                   # no workspace: only entry points and bundled
    found, bad = [], []
    for name, path in s.plugins.items():
        own = name in s.pack_plugins and s.pack_plugins[name] == path       # the pack's entry, not overridden
        entries = [("pack" if own else "workspace", path)]
        if not own and name in s.pack_plugins:                               # the workspace overrode a pack entry
            entries.append(("pack", s.pack_plugins[name]))
        for source, p in entries:
            try:
                found.append(_load_manifest(name, p, source))
            except PluginError as e:
                bad.append(e)
    return found, bad


def _candidates() -> tuple[list[Plugin], list[PluginError]]:
    from dockitchen import publishers, steps_bundled
    publishers.register()                     # the bundled destinations (idempotent)
    steps_bundled.register()                  # the bundled steps (idempotent; a test may clear the registry)
    ws, ws_bad = _workspace_plugins()
    ep, ep_bad = _entry_points()
    plugins = [*ws, *ep, *_bundled.values()]
    plugins.sort(key=lambda p: (p.kind, p.name, _rank(p)))
    return plugins, [*ws_bad, *ep_bad]


def _groups() -> dict[tuple[str, str], list[Plugin]]:
    groups: dict[tuple[str, str], list[Plugin]] = {}
    for p in _candidates()[0]:
        groups.setdefault((p.kind, p.name), []).append(p)
    return groups


def find(kind: str, name: str) -> Plugin:
    """The winning plugin of this kind and name. A refused candidate (bad manifest, wrong api_version, broken import)
    never blocks a valid one: PluginError is raised only when no valid candidate of this kind wins, and then names the
    refused ones (a refused candidate whose kind is unknown counts for every kind), or lists the known names."""
    plugins, bad = _candidates()
    for p in plugins:
        if (p.kind, p.name) == (kind, name):
            return p
    mine = [e for e in bad if e.name == name and e.kind in (kind, None)]
    if mine:
        if len(mine) == 1:
            raise mine[0]
        raise PluginError(name, "; ".join(f"{e.source or 'unknown source'}: {e.reason}" for e in mine))
    known = sorted({p.name for p in plugins if p.kind == kind})
    raise PluginError(name, f"no {kind} plugin of that name; known: {', '.join(known) or 'none'}")


def all_plugins(kind: str | None = None) -> list[Plugin]:
    """The winners only, sorted by kind, then name. The bundled backends are registered first, so the list is the
    same whether or not something imported them before."""
    from dockitchen import backends
    backends._register()
    return [g[0] for (k, _), g in sorted(_groups().items()) if kind is None or k == kind]


def shadowed() -> list[tuple[Plugin, Plugin]]:
    """(winner, loser) for every plugin that lost to a higher-precedence one of the same kind and name."""
    return [(g[0], loser) for _, g in sorted(_groups().items()) for loser in g[1:]]


def refused() -> list[PluginError]:
    """The plugins that failed to load (bad manifest, wrong api_version, broken import)."""
    return _candidates()[1]
