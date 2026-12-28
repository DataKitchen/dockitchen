"""Who is working: a short user id for step ids and records.

`user()` is `$DOCKITCHEN_USER`, else the first word of `git config user.name`, else `$USER`, else `"user"`. Every
value is normalized to what a step id accepts: lowercase, only `[a-z0-9]`, at most 16 characters. A value that
normalizes to nothing falls through to the next source.

`commit_env(root)` is the environment for a git command that makes commits (commit, rebase, stash, pull): None when
git already knows who the author and committer are in `root`, else a copy of the environment that fills in only the
missing one. A fresh Linux account with no `user.name`/`user.email` and an empty full name (GECOS) has none, and git
refuses to commit ("Please tell me who you are"); DocKitchen commits anyway, as `$GIT_AUTHOR_NAME`/`EMAIL` when set (a
server job's requester), else whatever `user.name`/`user.email` is configured, else `$DOCKITCHEN_USER`, else
`DocKitchen`, at `dockitchen@localhost`. An identity git already has is never replaced.
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from typing import Literal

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


FALLBACK_NAME = "DocKitchen"
FALLBACK_EMAIL = "dockitchen@localhost"
COMMITTING = frozenset({"commit", "rebase", "stash", "pull", "merge", "cherry-pick", "revert", "am"})


def _git_out(root, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess | None:
    from dockitchen import portable
    try:
        return subprocess.run([portable.exe("git"), "-C", str(root), *args], capture_output=True, text=True,
                              timeout=10, env=env)
    except (OSError, subprocess.SubprocessError):
        return None


def commit_env(root) -> dict[str, str] | None:
    """The environment for a git command that makes commits in `root` (module docstring); None when git needs none."""
    env = dict(os.environ)
    filled = False
    for role in ("AUTHOR", "COMMITTER"):
        r = _git_out(root, "var", f"GIT_{role}_IDENT", env=env)
        if r is None or r.returncode == 0:
            continue
        for key, fallback in (("name", (os.environ.get("DOCKITCHEN_USER") or "").strip() or FALLBACK_NAME),
                              ("email", FALLBACK_EMAIL)):
            var = f"GIT_{role}_{key.upper()}"
            if (env.get(var) or "").strip():
                continue
            c = _git_out(root, "config", f"user.{key}", env=env)
            mine = c.stdout.strip() if c is not None and c.returncode == 0 else ""
            env[var] = mine or (env.get(f"GIT_AUTHOR_{key.upper()}") or "").strip() or fallback
        filled = True
    return env if filled else None


def git_env(root, args: tuple[str, ...] | list[str]) -> dict[str, str] | None:
    """commit_env(root) when `args` is a git command that makes commits (its first word, after any `-c k=v`), else
    None: the env= for subprocess.run in the git helpers (gitsync._run, sitepush._git)."""
    words = list(args)
    while len(words) >= 2 and words[0] == "-c":
        words = words[2:]
    return commit_env(root) if words and words[0] in COMMITTING else None


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
VOICE_RE = re.compile(r"(?:[a-z][a-z0-9-]{0,38}[a-z0-9]:)?writers/[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")    # seo:writers/x: a pack's
AGENT_ENV = "DOCKITCHEN_AGENT"     # the MCP client of a call (a pack request records it as the agent that asked)
FAVORITE_VOICE_ENV = "DOCKITCHEN_FAVORITE_VOICE"     # a job's requester's favorite voice: `dockitchen new` reads it


@dataclass(frozen=True)
class Requester:
    """Who asked for a job: its steps carry `user_id` (the short, normalized form), budgets and the job row key on
    `account` when the server sets it (`key`), its git commits are authored by `name <email>`, and the
    commit message ends with `Requested-by: ...`. A value with a control character would forge a trailer or a header
    line, so it is refused here, before it reaches an environment variable."""
    user_id: str
    name: str
    email: str
    via: Literal["app", "mcp"]
    account: str = ""       # the server account's unique id (budgets and job rows key on it); "" outside a server
    voice: str = ""         # the account's favorite voice (writers/<name>, 0.6.2); "" for none
    agent: str = ""         # the MCP client that made the call (its own name for itself, 0.7); "" for none

    def __post_init__(self) -> None:
        for label, v in (("name", self.name), ("email", self.email), ("account", self.account),
                         ("agent", self.agent)):
            if _CONTROL.search(v):
                raise ValueError(f"requester {label} holds a control character")
        if self.voice and not VOICE_RE.fullmatch(self.voice):
            raise ValueError("requester voice is not [<pack>:]writers/<name>")
        if self.email.count("@") != 1:
            raise ValueError("requester email needs exactly one @")
        if normalize(self.user_id) != self.user_id:
            raise ValueError(f"requester user id {self.user_id!r} is not a normalized id")

    def worker_env(self) -> dict[str, str]:
        return {"DOCKITCHEN_USER": self.user_id,
                "GIT_AUTHOR_NAME": self.name,
                "GIT_AUTHOR_EMAIL": self.email,
                "DOCKITCHEN_REQUESTED_BY": f"{self.name} <{self.email}> ({self.via})",
                **({FAVORITE_VOICE_ENV: self.voice} if self.voice else {}),
                **({AGENT_ENV: self.agent} if self.agent else {})}

    @property
    def key(self) -> str:
        """Who to count a job against: the account's unique id, else (no server account) the short user id. The short
        id is normalized and cut to 16 characters, so two accounts may share it; never key a budget on it."""
        return self.account or self.user_id

    def record(self) -> dict[str, str]:
        out = {"user_id": self.user_id, "name": self.name, "email": self.email, "via": self.via}
        if self.account:
            out["account"] = self.account
        if self.voice:
            out["voice"] = self.voice
        return out
