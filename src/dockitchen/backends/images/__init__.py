from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class ImageResult:
    path: Path
    record: dict


class NoImageBackend(Exception):
    pass


def get_image_backend(name: str = "none"):
    if name == "none":
        from .none import NoneImageBackend
        return NoneImageBackend()
    raise ValueError(f"unknown image backend: {name!r}")
