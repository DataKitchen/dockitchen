"""The plugin registry: one model for the five kinds (backend, step, destination, image_maker, notifier), from four
places.

A built-in always wins a name clash (0.7 P2): a workspace, pack or installed plugin of a bundled plugin's kind and name
is refused, never used. Among the others, first wins: the workspace's `plugins:` map, the org pack's `plugins:` map,
an installed entry point (group `dockitchen.plugins`). `shadowed()` lists what lost, `dockitchen plugins` shows both.
On a server an installed plugin also needs the config's allowlist (plugins/allow.py); one it does not name is refused
as `PluginBlocked` before its entry point is imported.

Versions: `API_VERSION` is the plugin API this dockitchen runs (the one constant; `step_api` holds it because a step's
copy of that file must stand alone). A plugin declares the versions it supports as a range, `api: ">=1,<2"`, or the
older `api_version: 1` (an exact version); the loader refuses one outside it, naming the plugin and both versions. No
stability promise before 1.0. Plugins run with the user's full privileges, like any installed package.

An entry point's module exposes `KIND`, `NAME`, `API` and/or `API_VERSION`, and the kind's object (`ATTR`): `BACKEND`
(a class), `STEP` (a manifest dict), `DESTINATION`, `IMAGE_MAKER` or `NOTIFIER` (a class or an object). A `plugins:`
map entry names a `plugin.yaml` manifest file; its Plugin's `obj` is the manifest dict with the manifest's absolute
path added as `_path`. Only a step or a destination comes as a `plugins:` manifest (MANIFEST_KINDS); the other kinds
are code the dockitchen process imports, so they come only as an installed package or bundled. What a kind does with
`obj` is that kind's business, not the registry's.

Seams: `_admit(plugin)` is the one place a found candidate is accepted (the server allowlist refuses there), and
`register_bundled` is how a built-in joins.
"""
import contextlib
import importlib.metadata
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Optional

import yaml

from dockitchen.plugins import allow
from dockitchen.step_api import API_VERSION

GROUP = "dockitchen.plugins"
KINDS = ("backend", "step", "destination", "image_maker", "notifier")
ATTR = {"backend": "BACKEND", "step": "STEP", "destination": "DESTINATION", "image_maker": "IMAGE_MAKER",
        "notifier": "NOTIFIER"}
MANIFEST_KINDS = ("step", "destination")        # the kinds a workspace's or pack's `plugins:` manifest may be
SCHEMAS = Path(__file__).parent / "schemas"
_RANK = {"workspace": 0, "pack": 1, "entry-point": 2, "bundled": 3}      # lower wins
_CLAUSE = re.compile(r"^\s*(>=|<=|==|!=|>|<)?\s*(\d{1,9})\s*$")    # {1,9}: int() of 4301 digits fails
_OPS = {">=": int.__ge__, "<=": int.__le__, "==": int.__eq__, "!=": int.__ne__, ">": int.__gt__, "<": int.__lt__}


class PluginError(Exception):
    def __init__(self, name: str, reason: str, kind: str | None = None, source: str | None = None):
        self.name, self.reason = name, reason
        self.kind, self.source = kind, source           # set for a refused candidate when known; None: unknown
        super().__init__(f"plugin {name!r}: {reason}")


class PluginBlocked(PluginError):
    """An installed plugin the server's allowlist does not let run (never imported)."""


@dataclass
class Plugin:
    name: str
    kind: Literal["backend", "step", "destination", "image_maker", "notifier"]
    api_version: int       # the plugin API it runs under here: always API_VERSION (a plugin outside is refused)
    source: str            # "bundled" | "entry-point:<dist>" | "pack:<path>" | "workspace:<path>"
    obj: object
    api: str = ""          # what the plugin declared: its `api` range, else its `api_version`; "" for bundled code


_bundled: dict[tuple[str, str], Plugin] = {}
_entry: Optional[tuple[list[Plugin], list[PluginError]]] = None       # read once per process


def register_bundled(kind: str, name: str, obj: object) -> None:
    """A built-in joins the registry under `kind` and `name` (`obj` as an entry point's ATTR[kind] would be)."""
    if kind not in KINDS:
        raise PluginError(name, f"unknown kind {kind!r}; one of {', '.join(KINDS)}")
    _bundled[(kind, name)] = Plugin(name, kind, API_VERSION, "bundled", obj)


def _reset() -> None:
    """Forget the cached entry points (a test helper). Bundled registrations stay."""
    global _entry
    _entry = None


def _rank(p: Plugin) -> int:
    return _RANK[p.source.split(":", 1)[0]]


def api_problem(text) -> Optional[str]:
    """What is wrong with an `api` range, or None when it is well formed. A range is clauses joined by commas, each an
    optional operator (>=, <=, ==, !=, >, <; none means ==) and a whole number: ">=1,<2", "1"."""
    if not isinstance(text, str) or not text.strip() or not all(_CLAUSE.match(c) for c in text.split(",")):
        return f"api {text!r} is not a version range such as \">=1,<2\""
    return None


def api_accepts(text: str, version: int = API_VERSION) -> bool:
    """Does the range `text` (api_problem says it is well formed) include `version`?"""
    for clause in text.split(","):
        op, n = _CLAUSE.match(clause).groups()
        if not _OPS[op or "=="](version, int(n)):
            return False
    return True


def _check_version(name: str, value, api=None) -> str:
    """Refuse a plugin whose declared versions leave out API_VERSION; return what it declared (for Plugin.api). `api`
    is the range, `value` the older exact `api_version`; at least one must be there, and each given must hold."""
    if value is None and api is None:
        raise PluginError(name, f"it declares no plugin API version: give api (a range such as \">=1,<2\") or "
                                f"api_version: {API_VERSION}")
    if api is not None:
        bad = api_problem(api)
        if bad:
            raise PluginError(name, bad)
        if not api_accepts(api):
            raise PluginError(name, f"it supports plugin API {api.strip()}; this dockitchen runs plugin API "
                                    f"{API_VERSION}")
    if value is not None and (value != API_VERSION or isinstance(value, bool)):
        raise PluginError(name, f"api_version {value!r} is not supported; this dockitchen runs api_version "
                                f"{API_VERSION}")
    return api.strip() if api is not None else str(value)


def _admit(plugin: Plugin, version: str | None = None) -> Plugin:
    """Every found candidate passes here before it can win. An installed one (its package at `version`) must be on the
    server's allowlist under the NAME its module declares (its entry-point name was checked before the import)."""
    if plugin.source.startswith("entry-point:"):
        reason = allow.refusal(plugin.name, version)
        if reason:
            e = PluginBlocked(plugin.name, reason, plugin.kind, plugin.source)
            e.version = version             # for the server's plugin_blocked audit row
            raise e
    return plugin


def _clash(p: Plugin) -> PluginError:
    return PluginError(p.name, f"a built-in {p.kind} named {p.name} ships with DocKitchen and a built-in always wins "
                               f"a name clash; this one is not used: rename it", p.kind, p.source)


def _entry_points() -> tuple[list[Plugin], list[PluginError]]:
    global _entry
    if _entry is not None:
        return _entry
    found, bad = [], []
    for ep in importlib.metadata.entry_points(group=GROUP):
        name = getattr(ep, "name", "?")
        dist_meta = getattr(ep, "dist", None)
        version = getattr(dist_meta, "version", None)
        blocked = allow.refusal(name, version)
        if blocked:                 # not on the server's allowlist: never imported
            bad.append(PluginBlocked(name, blocked, source=f"entry-point:{getattr(dist_meta, 'name', None) or 'unknown'}"))
            continue
        try:
            mod = ep.load()
            name = getattr(mod, "NAME", name)
            kind = getattr(mod, "KIND", None)
            if kind not in KINDS:
                raise PluginError(name, f"KIND must be one of {', '.join(KINDS)}, got {kind!r}")
            dist = getattr(getattr(ep, "dist", None), "name", None) or "unknown"
            src = f"entry-point:{dist}"
            try:
                declared = _check_version(name, getattr(mod, "API_VERSION", None), getattr(mod, "API", None))
                if not hasattr(mod, ATTR[kind]):
                    raise PluginError(name, f"a {kind} plugin must expose {ATTR[kind]}")
                found.append(_admit(Plugin(name, kind, API_VERSION, src, getattr(mod, ATTR[kind]), declared), version))
            except PluginError as e:
                e.kind, e.source = kind, src
                raise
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
    where = f"{source}:{path}"
    errs = check_schema(data, _manifest_schema(), "manifest")
    if not errs:            # the plugin API first: a manifest for another version is not judged on this one's fields
        try:
            declared = _check_version(name, data.get("api_version"), data.get("api"))
        except PluginError as e:
            raise PluginError(name, f"{path}: {e.reason}", kind, where) from None
    if not errs and data["kind"] not in MANIFEST_KINDS:
        errs = [f"a {data['kind']} plugin comes only as an installed package (an entry point in the {GROUP} group) "
                f"or built in, not as a plugins: manifest; a manifest may be a {' or a '.join(MANIFEST_KINDS)}"]
    elif not errs and data["kind"] == "step":
        errs = step_manifest_problems(data)
    elif not errs and data["kind"] == "destination":
        errs = destination_manifest_problems(data)
    if errs:
        raise PluginError(name, f"{path}: " + "; ".join(errs), kind, where)
    try:
        return _admit(Plugin(name, data["kind"], API_VERSION, where, {**data, "_path": str(path)}, declared))
    except PluginError as e:
        e.kind, e.source = kind, where
        raise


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


def _register_bundled() -> None:
    """Every built-in joins the registry (each register() is idempotent; a test may clear the registry)."""
    from dockitchen import backends, notify, publishers, steps_bundled
    from dockitchen.backends import images
    backends._register()                      # the bundled backends
    publishers.register()                     # the bundled destinations
    steps_bundled.register()                  # the bundled steps
    images.register()                         # the bundled image makers
    notify.register()                         # the bundled notifiers (slack, webhook)


_CLASH_SCAN = {"registered": False, "skip": False}     # builtin_clashes: built-ins registered once; skip (hook)


@contextlib.contextmanager
def no_clash_scan():
    """No clash scan inside the block: `dockitchen hook` loads the workspace on every tool call and must stay quick
    and quiet."""
    was = _CLASH_SCAN["skip"]
    _CLASH_SCAN["skip"] = True
    try:
        yield
    finally:
        _CLASH_SCAN["skip"] = was


def builtin_clashes(settings) -> list[str]:
    """The workspace's (or its org pack's) `publishers:` and `plugins:` entries named like a built-in of their kind,
    each as a sentence: the built-in always wins, so the entry is never used. Read without running any code (a
    manifest's `kind` is read as YAML); the workspace loader warns with these once."""
    if _CLASH_SCAN["skip"]:
        return []
    from dockitchen import publishers
    out = [f"publishers: {n} is named like a built-in destination; a built-in always wins a name clash, so this entry "
           f"is not used: rename it" for n in sorted(settings.publishers) if publishers._builtin(n)]
    if settings.plugins and not (_CLASH_SCAN["registered"] and _bundled):      # once per process (a test may clear)
        _register_bundled()
        _CLASH_SCAN["registered"] = True
    for name, path in sorted(settings.plugins.items()):
        try:
            kind = (yaml.safe_load(Path(path).read_text()) or {}).get("kind")
        except Exception:  # noqa: BLE001 - a manifest that cannot be read is refused, with its reason, when it loads
            continue
        if (kind, name) in _bundled:
            out.append(f"plugins: {name} is named like a built-in {kind}; a built-in always wins a name clash, so "
                       f"this entry is not used: rename it")
    return out


def _candidates() -> tuple[list[Plugin], list[PluginError]]:
    _register_bundled()
    ws, ws_bad = _workspace_plugins()
    ep, ep_bad = _entry_points()
    clashes = [_clash(p) for p in [*ws, *ep] if (p.kind, p.name) in _bundled]    # a built-in always wins
    plugins = [p for p in [*ws, *ep] if (p.kind, p.name) not in _bundled] + list(_bundled.values())
    plugins.sort(key=lambda p: (p.kind, p.name, _rank(p)))
    return plugins, [*ws_bad, *ep_bad, *clashes]


def _groups() -> dict[tuple[str, str], list[Plugin]]:
    groups: dict[tuple[str, str], list[Plugin]] = {}
    for p in _candidates()[0]:
        groups.setdefault((p.kind, p.name), []).append(p)
    return groups


def find(kind: str, name: str) -> Plugin:
    """The winning plugin of this kind and name. A refused candidate (bad manifest, wrong plugin API, broken import)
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
    """The plugins that failed to load (bad manifest, a plugin API outside its range, broken import, a name a built-in
    holds) or that the server's allowlist blocked (`PluginBlocked`)."""
    return _candidates()[1]
