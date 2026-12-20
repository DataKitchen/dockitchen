"""The steps that ship with DocKitchen, as `kind: step` plugins (each is a `step_api.run` program run as a subprocess).

Each module defines `MANIFEST`, a dict manifest that carries `_path` (the module's own file, so the manifest's folder is
this one and `files:` resolves) and a `command` that runs the module with `-m`. `register()` adds them to the plugin
registry as bundled plugins; the registry calls it, and it is idempotent.
"""
from __future__ import annotations

NAMES = ("word_count", "remove_element", "run_sql_examples", "link_check", "hero_placeholder")


def register() -> None:
    import importlib

    from dockitchen.plugins import registry
    for mod in NAMES:
        manifest = importlib.import_module(f"{__name__}.{mod}").MANIFEST
        if ("step", manifest["name"]) not in registry._bundled:
            registry.register_bundled("step", manifest["name"], manifest)
