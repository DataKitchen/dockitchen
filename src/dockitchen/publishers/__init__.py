"""Pluggable publishers (destinations): the final step of a document build.

A destination implements `base.Destination` (`validate`, `preview`, `publish`). Six ship with the product: `file`,
`command`, `webhook`, `website`, `local-site` and `wordpress` (0.7 P5) (bundled, registered with the plugin registry). The workspace or its org pack can add more:
`publishers: {name: path}` names a Python file that defines a function `name(doc, settings) -> PublishResult` (kept as
it was; it is wrapped in `LegacyFunction`; a function `unpublish(doc, settings, record)` in the same file makes it
one that can unpublish, 0.5.2), and a `plugins:` manifest with `kind: destination` and `module:` names a
file that defines `DESTINATION`, a class or an object with the interface. An installed package can expose
`DESTINATION` through the `dockitchen.plugins` entry-point group.

Lookup in `get_publisher(name)`: the `publishers:` map first, then the registry (workspace, pack, entry points, bundled).

Loading: every publisher file in one folder becomes a module of one synthetic package made for that folder, so a
publisher imports its neighbours with ordinary relative imports (`from ._site import helper`, at load time or inside
a function). Nothing is put on sys.path. From the product a publisher imports `PublishResult` from here and
`current` / `settings` from `dockitchen.workspace`."""
from __future__ import annotations

import hashlib
import importlib.util
import sys
import types
from pathlib import Path

from .base import Destination, LegacyFunction, PublishResult

__all__ = ["Destination", "LegacyFunction", "PublishResult", "get_publisher", "register"]

NAMES = ("file", "command", "webhook", "website", "local-site", "wordpress")


def _package_for(folder: Path) -> str:
    """The synthetic package for a publishers folder, created once per folder."""
    name = "_dockitchen_publishers_" + hashlib.sha1(str(folder).encode(), usedforsecurity=False).hexdigest()[:12]
    if name not in sys.modules:
        pkg = types.ModuleType(name)
        pkg.__path__ = [str(folder)]
        pkg.__package__ = name
        pkg.__file__ = None
        sys.modules[name] = pkg
    return name


def _load(path: Path) -> types.ModuleType:
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError(f"publisher file not found: {path}")
    modname = f"{_package_for(path.parent)}.{path.stem}"
    mod = sys.modules.get(modname)
    if mod is not None and Path(getattr(mod, "__file__", "") or "") == path:
        return mod
    from dockitchen import trust        # Step 2.5 Task 8: a workspace's or pack's publisher file asks first
    trust.require(trust.destination_file_items(path))
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    try:        # the bytes the gate hashed, read once
        exec(compile(trust.checked_bytes(path), str(path), "exec"), mod.__dict__)  # noqa: S102 - approved code
    except BaseException:
        sys.modules.pop(modname, None)
        raise
    return mod


def register() -> None:
    """Add the bundled destinations to the plugin registry (idempotent; the registry calls it)."""
    from dockitchen.plugins import registry
    for name in NAMES:
        if ("destination", name) not in registry._bundled:
            mod = importlib.import_module(f"{__name__}.{name.replace('-', '_')}")
            registry.register_bundled("destination", name, mod.DESTINATION())


def _from_plugin(plugin) -> Destination:
    obj = plugin.obj
    if isinstance(obj, dict):                # a `plugins:` manifest: `module` is a file next to it
        module = obj.get("module")
        manifest = Path(obj.get("_path", ""))
        path = manifest.parent / str(module)
        try:
            obj = _load(path).DESTINATION
        except AttributeError:
            raise ValueError(f"destination {plugin.name}: {path} defines no DESTINATION") from None
    if isinstance(obj, type):
        obj = obj()
    for attr in ("validate", "preview", "publish"):
        if not callable(getattr(obj, attr, None)):
            raise ValueError(f"destination {plugin.name} ({plugin.source}) has no {attr}()")
    return obj


def _builtin(name: str) -> bool:
    """Is `name` a built-in destination? Decided without reading entry points (nothing installed is imported)."""
    from dockitchen.plugins import registry
    return name in NAMES or ("destination", name) in registry._bundled


def map_entry(name: str) -> Path | None:
    """The file the workspace's (or its org pack's) `publishers:` map names for `name`, or None: no entry, no
    workspace, or an entry named like a built-in destination, which is never used (0.7, decision B). Every place that
    reads the map asks here, so a built-in wins the same way when publishing, unpublishing, drafting, checking approval
    and pushing the site."""
    from dockitchen.workspace import current
    s = current()
    path = s.publishers.get(name) if s is not None else None
    return None if path is None or _builtin(name) else Path(path)


def map_clashes() -> list:
    """The `publishers:` map entries named like a built-in destination (0.7, decision B): refused, as P2 refuses a
    plugin that clashes with a built-in; the built-in is used. registry.PluginError rows for `dockitchen plugins`."""
    from dockitchen.plugins import registry
    from dockitchen.workspace import current
    s = current()
    known = dict(s.publishers) if s is not None else {}
    return [registry.PluginError(n, f"a built-in destination named {n} ships with DocKitchen and a built-in always "
                                    f"wins a name clash; this publishers: entry is not used: rename it (the map key "
                                    f"and its function) and the destination file's how:",
                                 "destination", f"publishers:{path}")
            for n, path in sorted(known.items()) if _builtin(n)]


def get_publisher(name: str) -> Destination:
    """The destination `name`: a function `name` in the file the `publishers:` map names for it (wrapped, so it
    publishes as it always did), else the registry's destination of that name (a `plugins:` manifest, an entry point,
    or a bundled one). A map entry named like a built-in is refused (0.7, decision B): the built-in wins, and a warning
    says to rename the entry. ValueError when there is none."""
    from dockitchen.plugins import registry
    from dockitchen.workspace import current
    s = current()
    known = {n: p for n, p in (s.publishers if s is not None else {}).items() if map_entry(n) is not None}
    if s is not None and name in s.publishers and name not in known:
        why = next((e.reason for e in map_clashes() if e.name == name), "")
        print(f"warning: publishers: {name}: {why}", file=sys.stderr)
    path = map_entry(name)
    if path is not None:
        mod = _load(path)
        fn = getattr(mod, name, None)
        if not callable(fn):
            raise ValueError(f"publisher {name}: {path} defines no function {name}")
        return LegacyFunction(fn, name, unpublish=getattr(mod, "unpublish", None),
                              drafts=getattr(mod, "DRAFTS", False) is True)
    try:
        return _from_plugin(registry.find("destination", name))
    except registry.PluginError as e:
        if any(r.name == name and r.kind in ("destination", None) for r in registry.refused()):
            raise ValueError(str(e)) from None
        installed = [p.name for p in registry.all_plugins("destination")]
        raise ValueError(f"unknown publisher: {name}; the workspace and its org pack define: "
                         f"{', '.join(sorted(known)) or '(none)'}; installed destinations: "
                         f"{', '.join(installed) or '(none)'}") from None
