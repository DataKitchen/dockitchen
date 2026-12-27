"""Image makers: the `image_maker` plugin kind (0.7). An `image` step's `backend: images/<name>` names one.

An image maker is a class (built with no arguments) or an object with `generate(prompt, start_image, out_path) ->
ImageResult`: it writes a picture to `out_path` (a PNG path in the step's run folder; `start_image` is the current
picture to work from, or None) and returns `ImageResult(path, record)`, `record` a dict kept in the run's log. It
raises `NoImageBackend` (with the reason) when it cannot make one; the image stays a placeholder.

The bundled maker is `none`, which never makes one. An installed package adds one through the `dockitchen.plugins`
entry-point group (`KIND = "image_maker"`, `IMAGE_MAKER`). The `image_maker:` setting (the Make image button) is a
different thing and still names a step plugin (engine/image_maker.py).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BUNDLED = ("none",)


@dataclass
class ImageResult:
    path: Path
    record: dict


class NoImageBackend(Exception):
    pass


def register() -> None:
    """Add the bundled image makers to the plugin registry (idempotent; the registry calls it)."""
    from dockitchen.plugins import registry
    if ("image_maker", "none") not in registry._bundled:
        from .none import NoneImageBackend
        registry.register_bundled("image_maker", "none", NoneImageBackend)


def built(obj):
    """An IMAGE_MAKER as registered (a class or an object) as an object."""
    return obj() if isinstance(obj, type) else obj


def get_image_backend(name: str = "none"):
    """The image maker `name`, built. check-replay runs only `none`. ValueError when no image maker has the name (or
    the only ones are refused: the reason says why)."""
    if os.environ.get("DOCKITCHEN_CHECK_REPLAY") and name != "none":
        raise NoImageBackend(f"check-replay runs no image backend but `none`; {name} was refused")
    from dockitchen.plugins import registry
    try:
        plugin = registry.find("image_maker", name)
    except registry.PluginError as e:
        raise ValueError(f"unknown image backend: {name!r} ({e.reason})") from None
    maker = built(plugin.obj)
    if not callable(getattr(maker, "generate", None)):
        raise ValueError(f"image maker {name} ({plugin.source}) has no generate(prompt, start_image, out_path)")
    return maker
