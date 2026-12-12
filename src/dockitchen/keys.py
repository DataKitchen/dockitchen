"""API keys for model backends. Keys never go in the workspace, a template or a document.

A key comes from the environment first, then from the OS keychain (service `dockitchen`, user name = the env var
name) when the optional `keyring` package is installed (`pip install dockitchen[keyring]`)."""
from __future__ import annotations

import os

SERVICE = "dockitchen"


class KeyStoreMissing(Exception):
    pass


def _keyring():
    try:
        import keyring
    except ImportError:
        return None
    return keyring


def get(name: str) -> str | None:
    """The key from the environment (empty counts as unset), else from the keychain; None if neither has it.
    A keychain that errors counts as having nothing."""
    value = os.environ.get(name)
    if value:
        return value
    kr = _keyring()
    if kr is None:
        return None
    try:
        return kr.get_password(SERVICE, name) or None
    except Exception:
        return None


def set(name: str, value: str) -> None:  # noqa: A001 - the documented name
    """Store the key in the OS keychain. KeyStoreMissing when `keyring` is not installed."""
    kr = _keyring()
    if kr is None:
        raise KeyStoreMissing(f"install dockitchen[keyring] or set {name} in your environment")
    kr.set_password(SERVICE, name, value)


# Env vars litellm reads itself; export_known() fills the missing ones before a litellm call.
KNOWN = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "OLLAMA_API_BASE")


# What export_known() puts in the environment. Never ANTHROPIC_API_KEY: a later `claude -p` would inherit it, which can
# switch claude-cli from subscription to API billing, and every child process would see the key.
LITELLM_KEYS = tuple(n for n in KNOWN if n != "ANTHROPIC_API_KEY")


def export_known() -> None:
    """Set each LITELLM_KEYS name missing from the environment from get(name)."""
    for name in LITELLM_KEYS:
        if not os.environ.get(name):
            value = get(name)
            if value:
                os.environ[name] = value
