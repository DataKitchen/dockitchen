"""API keys for model backends. Keys never go in the workspace, a template or a document."""
from __future__ import annotations

import os


def get(name: str) -> str | None:
    """The key from the environment (empty counts as unset)."""
    return os.environ.get(name) or None
