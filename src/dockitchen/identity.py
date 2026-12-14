"""Who is working: a short user id for step ids and records.

`user()` is `$DOCKITCHEN_USER`, else the first word of `git config user.name`, else `$USER`, else `"user"`. Every
value is normalized to what a step id accepts: lowercase, only `[a-z0-9]`, at most 16 characters. A value that
normalizes to nothing falls through to the next source.
"""
from __future__ import annotations

import os
import re
import subprocess

MAX = 16


def normalize(value: str | None) -> str:
    """Lowercase, keep only a-z and 0-9, cut to 16 characters ("" when nothing is left)."""
    return re.sub(r"[^a-z0-9]", "", (value or "").lower())[:MAX]


def _git_name() -> str:
    from dockitchen.engine import memo
    return memo.remember(("git-name",), _read_git_name)     # once per read-only scope (engine/memo.py)


def _read_git_name() -> str:
    try:
        r = subprocess.run(["git", "config", "user.name"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    words = r.stdout.split() if r.returncode == 0 else []
    return words[0] if words else ""


def user() -> str:
    for source in (lambda: os.environ.get("DOCKITCHEN_USER"), _git_name, lambda: os.environ.get("USER")):
        v = normalize(source())        # lazily: git runs only when $DOCKITCHEN_USER is not set
        if v:
            return v
    return "user"
