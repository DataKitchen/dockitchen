"""Laptop mode (`laptop: true`): the server `dockitchen start` writes and runs on one person's own computer.

- **The secrets file** (`<state dir>/secrets.env`, mode 0600): the model key, as `NAME=value` lines. Only the backend
  key names (`keys.BACKEND_KEYS`) are read or written, so the file can never set PATH or a loader variable. `prepare`
  puts them into the server's environment; nothing else holds the key (not the workspace, a config file, a log or the
  browser).
- **The launch token**: `dockitchen start` mints one and prints `/signin/launch?t=<token>`. The state dir keeps only its
  SHA-256 (`launch-token.sha256`, 0600); `GET /signin/launch` redeems it once within `LAUNCH_TTL_S` and signs the
  owner in. A new token replaces the last one.
- **The owner**: made from the computer's login when no account exists, without asking (`owner_identity`).
"""
from __future__ import annotations

import contextlib
import getpass
import hashlib
import hmac
import os
import re
import secrets
import stat
import threading
from pathlib import Path

from dockitchen import keys

SECRETS = "secrets.env"
LAUNCH_FILE = "launch-token.sha256"
LAUNCH_TTL_S = 600
_LINE = re.compile(r"([A-Z][A-Z0-9_]*)=(.*)")
CHOICE_LOCK = threading.Lock()      # one model choice at a time (the first screen and Settings)


def _posix() -> bool:
    return os.name == "posix"


def read_secrets(path: Path) -> dict[str, str]:
    """The `NAME=value` lines of `path` whose name is a backend key (`keys.BACKEND_KEYS`); {} when there is no file.
    Comments, blank lines and any other name are skipped; a leading `export ` and one pair of matching quotes around
    the value are dropped. On POSIX a file other people can read is refused, with the
    fix named (the key itself is never part of the message)."""
    path = Path(path)
    try:
        st = path.stat()
    except FileNotFoundError:
        return {}
    if _posix() and stat.S_IMODE(st.st_mode) & 0o077:
        raise ValueError(f"{path} can be read by other people: run chmod 600 {path}")
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("export "):          # a hand-edited file in the shell's own shape
            line = line[len("export "):].lstrip()
        m = _LINE.fullmatch(line)
        if m and m.group(1) in keys.BACKEND_KEYS:
            value = m.group(2).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            out[m.group(1)] = value
    return out


def write_secret(path: Path, name: str, value: str) -> None:
    """Set `name` to `value` in the secrets file, keeping the other names. Atomic: the new file is written to a temp
    file in the same folder, created 0600, then put in place with `os.replace`. ValueError for a name that is not a
    backend key, or a value with a line break (it would add a line of its own)."""
    path = Path(path)
    if name not in keys.BACKEND_KEYS:
        raise ValueError(f"{name} is not a model key name (one of {', '.join(keys.BACKEND_KEYS)})")
    if any(c in value for c in "\r\n\0"):
        raise ValueError(f"the value for {name} has a line break in it")
    current = read_secrets(path) if path.exists() else {}
    current[name] = value
    text = "".join(f"{k}={v}\n" for k, v in current.items())
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_private(path, text)


def _write_private(path: Path, text: str) -> None:
    """Write `text` to `path` through a 0600 temp file in the same folder and `os.replace`."""
    fd_name = str(path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(fd_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(text.encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(fd_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(fd_name)
        raise


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "surrogateescape")).hexdigest()


def mint_launch_token(state_dir: Path) -> str:
    """A new one-time sign-in token (32 random bytes, URL-safe). Only its SHA-256 is kept, in `LAUNCH_FILE` (0600),
    replacing any earlier one."""
    token = secrets.token_urlsafe(32)
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    _write_private(state_dir / LAUNCH_FILE, _digest(token) + "\n")
    return token


def redeem_launch_token(state_dir: Path, token: str, now: float) -> bool:
    """True once: when `LAUNCH_FILE` exists, was written less than `LAUNCH_TTL_S` before `now`, and holds `token`'s
    hash (`hmac.compare_digest`). The file is deleted on success, so the token never works again."""
    f = Path(state_dir) / LAUNCH_FILE
    if not isinstance(token, str) or not token:
        return False
    try:
        age = now - f.stat().st_mtime
        stored = f.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return False
    if not -60 < age < LAUNCH_TTL_S:      # a minute of slack for a file system clock a little ahead
        return False
    if not hmac.compare_digest(stored.encode("ascii"), _digest(token).encode("ascii")):
        return False
    try:
        f.unlink()
    except FileNotFoundError:       # another request redeemed it first
        return False
    return True


def owner_identity() -> tuple[str, str]:
    """(email, name) of the laptop's owner: `<login>@localhost` and the login (`getpass.getuser()`). Spaces and control
    characters in the login become `-` in the email, which may hold neither."""
    try:
        login = getpass.getuser().strip()
    except (OSError, KeyError, ImportError):
        login = ""
    login = login or "owner"
    local = re.sub(r"[\s@\x00-\x1f\x7f]+", "-", login).strip("-") or "owner"
    return f"{local}@localhost", login


def ensure_owner(session):
    """Make the owner (a `local` admin with no password, from `owner_identity`) when no account exists yet. Returns it,
    else None and nothing changed."""
    from sqlalchemy import func, select

    from dockitchen.server import accounts
    from dockitchen.server.models import Account
    if session.scalar(select(func.count()).select_from(Account)):
        return None
    email, name = owner_identity()
    return accounts.create(session, email, name, "local", "admin", approved_by="owner")


def owner(session):
    """The account the launch link signs in: the first active `local` admin, else the first active admin."""
    from sqlalchemy import select

    from dockitchen.server.models import Account
    q = select(Account).where(Account.state == "active", Account.role == "admin")
    return (session.scalars(q.where(Account.method == "local").order_by(Account.created)).first()
            or session.scalars(q.order_by(Account.created)).first())


# ---- the model choice (0.5.3 Task 8): the first screen or Settings picks a provider; it applies without a restart

def credential_set(cfg) -> bool:
    """Has this laptop server been given a model (a backend in its config)? Until then jobs are refused."""
    return cfg.models.backend is not None


def _drop_block(text: str, key: str) -> str:
    """`text` without its top-level `key:` block: that line and every indented, blank or comment line after it."""
    out: list[str] = []
    skipping = False
    for line in text.splitlines(keepends=True):
        top = bool(line.strip()) and not line[0].isspace() and not line.lstrip().startswith("#")
        if top:
            skipping = re.match(rf"{re.escape(key)}\s*:", line) is not None
        if not skipping:
            out.append(line)
    return "".join(out)


def write_models(config_path: Path, models) -> None:
    """Rewrite only the `models:` block of the config file (backend and roles), keeping every other line as it was.
    Atomic, and the file stays 0600. The key is never part of it."""
    import yaml
    config_path = Path(config_path)
    try:
        text = config_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    rest = _drop_block(text, "models")
    if rest and not rest.endswith("\n"):
        rest += "\n"
    block = {"backend": models.backend, "roles": dict(models.roles)}
    _write_private(config_path, rest + yaml.safe_dump({"models": block}, sort_keys=False))


def apply_choice(app, provider_id: str, key: str | None):
    """Make `provider_id` this server's model, now: check the key with the provider (or that Claude Code is signed
    in), save the key in the secrets file and the environment, write the `models:` block of the config file, and give
    the running app, its executor and every job worker the new setting. Returns the new `ModelSetting`.

    Raises ValueError (the clean_key message, an unknown provider), providers.KeyRefused, KeyUnreachable or
    ClaudeCodeSignedOut before anything is saved. No message holds the key."""
    import dataclasses

    from dockitchen import providers
    from dockitchen.server import config as config_mod
    from dockitchen.server import settings_models
    from dockitchen.server.config import ModelSetting

    p = providers.PROVIDERS.get(provider_id) if isinstance(provider_id, str) else None
    if p is None:
        raise ValueError(f"Pick one of: {', '.join(providers.PROVIDERS)}.")
    cfg = app.state.cfg
    models = ModelSetting(backend=p.backend, roles=dict(p.models))
    cfg2 = dataclasses.replace(cfg, models=models)
    config_mod.validate_backend(cfg2)
    config_mod.validate_prices(cfg2)
    if p.key_name:
        clean = providers.clean_key(key if isinstance(key, str) else "")
        providers.check_key(p.id, clean)
        write_secret(Path(cfg.state_dir) / SECRETS, p.key_name, clean)
        os.environ[p.key_name] = clean
    else:
        providers.check_claude_code()
    if cfg.config_path is not None:
        write_models(cfg.config_path, models)
    with contextlib.suppress(FileNotFoundError):        # the admin's role picks were for the old provider
        (Path(cfg.state_dir) / settings_models.OVERLAY).unlink()
    app.state.cfg = cfg2
    executor = getattr(app.state, "executor", None)
    if executor is not None:
        executor.cfg = cfg2
    web = getattr(app.state, "web", None)
    if web is not None:
        web.cfg = cfg2
    settings_models.worker_config(cfg2)
    return models
