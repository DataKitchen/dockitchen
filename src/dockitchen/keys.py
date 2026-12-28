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


def get_for(name: str, where: str) -> str | None:
    """The key, for sending to `where` (a URL or a host): what destinations use (0.7 P0, publishers/net.py).
    net.Refused (a ValueError) when the server config binds `name` to another host (`publish.secrets`). On a server
    the value comes from the environment only (never the keychain), and only a `PUBLISH_*` name is handed out: a
    destination's settings are workspace content, and must not reach a model key or anything else the server holds."""
    from dockitchen.publishers import net
    if net.on_server() and not name.startswith(PUBLISH_PREFIX):
        raise net.Refused(f"secret {name} is refused on a server: name an environment variable that starts with "
                          f"{PUBLISH_PREFIX}")
    net.check_secret_host(name, where)
    if net.on_server():
        return os.environ.get(name) or None
    return get(name)


PUBLISH_PREFIX = "PUBLISH_"     # the only secrets a destination may read on a server


def set(name: str, value: str) -> None:  # noqa: A001 - the documented name
    """Store the key in the OS keychain. KeyStoreMissing when `keyring` is not installed."""
    kr = _keyring()
    if kr is None:
        raise KeyStoreMissing(f"install dockitchen[keyring] or set {name} in your environment")
    kr.set_password(SERVICE, name, value)


# The backend keys: the litellm backend passes the one its model needs per call (api_key= / api_base=), never through
# os.environ, so no child process the engine starts (codex exec, claude -p, a legacy venv step, a plugin step) inherits
# a keychain key. A step plugin may not declare one of these as a secret (plugins/registry.py).
KNOWN = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "OLLAMA_API_BASE")
BACKEND_KEYS = tuple(n for n in KNOWN if n != "OLLAMA_API_BASE")
