"""Pluggable publishers: the final step of a document build.

The product ships no publisher. The workspace or its org pack names each one: `publishers: {name: path}`, the path
to a Python file that defines a function `name(doc, settings) -> PublishResult` (Step 2.2a Task 5).

Loading: every publisher file in one folder becomes a module of one synthetic package made for that folder, so a
publisher imports its neighbours with ordinary relative imports (`from ._site import helper`, at load time or inside
a function). Nothing is put on sys.path. From the product a publisher imports `PublishResult` from here and
`current` / `settings` from `dockitchen.workspace`."""
from __future__ import annotations

import hashlib
import importlib.util
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


@dataclass
class PublishResult:
    target: str
    record: dict = field(default_factory=dict)


def _package_for(folder: Path) -> str:
    """The synthetic package for a publishers folder, created once per folder."""
    name = "_dockitchen_publishers_" + hashlib.sha1(str(folder).encode()).hexdigest()[:12]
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
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(modname, None)
        raise
    return mod


def get_publisher(name: str) -> Callable:
    """The publisher `name`: the function `name` in the file the workspace or its org pack names for it."""
    from dockitchen.workspace import current
    s = current()
    known = dict(s.publishers) if s is not None else {}
    if name not in known:
        raise ValueError(f"unknown publisher: {name}; the workspace and its org pack define: "
                         f"{', '.join(sorted(known)) or '(none)'}")
    fn = getattr(_load(known[name]), name, None)
    if not callable(fn):
        raise ValueError(f"publisher {name}: {known[name]} defines no function {name}")
    return fn
