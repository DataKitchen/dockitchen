from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ImageResult:
    path: Path
    record: dict


class NoImageBackend(Exception):
    pass


def get_image_backend(name: str = "none"):
    if os.environ.get("DOCKITCHEN_CHECK_REPLAY") and name != "none":
        raise NoImageBackend(f"check-replay runs no image backend but `none`; {name} was refused")
    if name == "none":
        from .none import NoneImageBackend
        return NoneImageBackend()
    raise ValueError(f"unknown image backend: {name!r}")
