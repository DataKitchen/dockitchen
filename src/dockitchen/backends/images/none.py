from __future__ import annotations

from pathlib import Path

from . import ImageResult, NoImageBackend


class NoneImageBackend:
    name = "none"

    def generate(self, prompt: str, start_image: Path | None, out_path: Path) -> ImageResult:
        raise NoImageBackend("no image backend configured")
