"""The environment a model backend or a job worker child gets: an allowlist, never the server's own.

The server holds secrets (session key, webhook URLs, every backend's API key). A child gets `BASE`, plus the one
credential set its backend needs under the backend's fixed names. Nothing is merged into `os.environ` (C8)."""
from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

# The account names are not secrets, and Claude Code needs them: on macOS it finds a subscription sign-in in the
# keychain under $USER, and without it a signed-in machine answers "Not logged in".
BASE = ("PATH", "HOME", "USER", "LOGNAME", "USERNAME", "USERPROFILE", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TEMP",
        "TMP", "SYSTEMROOT")

CREDENTIALS = {
    "claude-cli": ("CLAUDE_CODE_OAUTH_TOKEN",),
    "codex-cli": ("CODEX_HOME",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "litellm": ("OPENAI_API_KEY", "GEMINI_API_KEY", "VERTEXAI_PROJECT", "AWS_REGION_NAME"),
    "fake": (),
}


# Non-secret folders, trust policy and the site clone settings a worker must share with the server, plus the ai_score
# checker's key: a worker's `loop` runs that check itself, and no model backend or step ever sees it.
TUNING = ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "DOCKITCHEN_CACHE", "DOCKITCHEN_TRUST", "DOCKITCHEN_TRUST_FILE",
          "SAPLING_API_KEY", "SAPLING_URL",
          "DOCKITCHEN_SITE_REPO", "DOCKITCHEN_SITE_PUSH",      # the config's publish: (sitepush.py)
          "DOCKITCHEN_AGENTS_LIVE",                            # the config's publish.agents_live (live_gate.py)
          "DOCKITCHEN_PUBLISH_SECRET_HOSTS", "DOCKITCHEN_PUBLISH_ALLOW_PRIVATE",      # publish.secrets, allow_private_hosts (net.py)
          "DOCKITCHEN_SITE_OUT", "DOCKITCHEN_PUBLIC_URL", "DOCKITCHEN_LAPTOP",  # laptop mode's demo site (local_site.py)
          "DOCKITCHEN_SINGLE_USER",         # a single-user server: no human review there (human_review.py)
          "DOCKITCHEN_PLUGINS_ALLOW",       # the config's plugins: allow: (plugins/allow.py)
          "DOCKITCHEN_PACKS_ALLOW_URLS",    # the config's packs: allow_urls: (packs/pull.py)
          "DOCKITCHEN_PUBLIC_INDEX",        # the config's packs: public_index: (packs/index.py)
          "DOCKITCHEN_PACKS_STATE")         # the instance's packs state: the pack_fetched spool (packs/__init__.py)


def tuning(environ: Mapping[str, str] = os.environ) -> dict[str, str]:
    """The `WRITER_*` knobs (backend choice, docs folder, fake responses) and the config/cache folders: configuration,
    never a secret, and a worker needs them to do the same work as the server."""
    return {k: v for k, v in environ.items()
            if k.startswith("WRITER_") or k in TUNING}


class Requester(Protocol):
    def worker_env(self) -> Mapping[str, str]: ...


def backend_env(backend: str, environ: Mapping[str, str] = os.environ,
                secret: str | Mapping[str, str] | None = None) -> dict[str, str]:
    """`BASE` plus the backend's credentials, under their fixed names. With `secret`, the value is read from the named
    server variable (a string fills the first credential name; a mapping is {credential name: server variable})."""
    names = CREDENTIALS.get(backend, ())
    out = {k: environ[k] for k in BASE if k in environ}
    if secret is None:
        sources = {n: n for n in names}
    elif isinstance(secret, str):
        sources = {names[0]: secret} if names else {}
    else:
        sources = {n: v for n, v in secret.items() if n in names}
    for name, var in sources.items():
        if var in environ:
            out[name] = environ[var]
    return out


def worker_env(backend: str, requester: Requester | None, root: Path, user_config: Path | None = None,
               extra: Mapping[str, str] = {}, *, secret: str | Mapping[str, str] | None = None,
               environ: Mapping[str, str] = os.environ) -> dict[str, str]:
    """The environment of a job worker or a `run_sync` child."""
    from dockitchen import userconfig
    out = backend_env(backend, environ, secret)
    out.update(extra)
    out["DOCKITCHEN_WORKSPACE"] = str(root)
    out["DOCKITCHEN_PROGRESS"] = "1"
    out["DOCKITCHEN_USER_CONFIG"] = str(user_config if user_config is not None else userconfig.path())
    if requester is not None:
        out.update(requester.worker_env())
    elif "DOCKITCHEN_USER" in environ:
        out["DOCKITCHEN_USER"] = environ["DOCKITCHEN_USER"]
    if "DOCKITCHEN_SERVER" in environ:
        out["DOCKITCHEN_SERVER"] = environ["DOCKITCHEN_SERVER"]
    return out
