"""The starter kit: the workspace a first run starts from (templates, a voice, reviewers, a demo site).

The files live in `dockitchen/data/starter/` and are copied as they are; nothing in them needs approval to run.
"""
from __future__ import annotations

from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path


def _copy(src: Traversable, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for item in sorted(src.iterdir(), key=lambda i: i.name):
        if item.name == "__pycache__":
            continue
        target = dst / item.name
        if item.is_dir():
            _copy(item, target)
        else:
            target.write_bytes(item.read_bytes())


def copy_into(root: Path) -> None:
    """Copy the starter tree into `root`, which must be absent or an empty folder (ValueError otherwise)."""
    root = Path(root)
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError(f"{root} is not empty; the starter kit needs an empty or new folder")
    _copy(resources.files("dockitchen") / "data" / "starter", root)
