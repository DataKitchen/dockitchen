"""API keys for model backends. Keys never go in the workspace, a template or a document."""
from __future__ import annotations

import os


def get(name: str) -> str | None:
    """The key from the environment (empty counts as unset)."""
    return os.environ.get(name) or None


# Env vars litellm reads itself; export_known() fills the missing ones before a litellm call.
KNOWN = ("OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "OLLAMA_API_BASE")


def export_known() -> None:
    """Set each KNOWN name missing from the environment from get(name)."""
    for name in KNOWN:
        if not os.environ.get(name):
            value = get(name)
            if value:
                os.environ[name] = value
