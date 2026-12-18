"""Per-instance state directory: the one-process lock, the port claim, and the signing keys."""
from __future__ import annotations

import base64
import binascii
import json
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Mapping

from dockitchen import portable

TOKEN_KEY_ENV = "DOCKITCHEN_SERVER_TOKEN_KEY"
SESSION_KEY_ENV = "DOCKITCHEN_SERVER_SESSION_KEY"
MIN_KEY_BYTES = 32


class AlreadyRunning(Exception):
    """Another process already serves this state dir."""


class PortTaken(Exception):
    """Another instance on this machine holds the port; `.instance` names it."""

    def __init__(self, instance: str, port: int | None = None):
        self.instance = instance
        self.port = port
        super().__init__(f"port {port} is held by instance {instance!r}" if port else f"port held by {instance!r}")


@dataclass(frozen=True)
class Keys:
    token: bytes
    session: bytes


def _try_lock(path: Path) -> IO[bytes] | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = path.open("a+b")
    if portable._lock_nb(fh):
        return fh
    fh.close()
    return None


def acquire(state_dir: Path) -> IO[bytes]:
    """Exclusive, non-blocking lock on `<state_dir>/serve.lock`; held until the returned file is closed."""
    state_dir = Path(state_dir)
    fh = _try_lock(state_dir / "serve.lock")
    if fh is None:
        raise AlreadyRunning(f"another dockitchen serve already holds {state_dir / 'serve.lock'}")
    return fh


def ports_dir(environ: Mapping[str, str] = os.environ) -> Path:
    env = environ.get("DOCKITCHEN_PORTS_DIR")
    return Path(env) if env else Path.home() / ".dockitchen" / "ports"


def claim_port(instance: str, port: int, state_dir: Path, registry: Path | None = None) -> IO[bytes]:
    """Lock `<registry>/<port>.lock` and record who holds it. Runtime lock only."""
    path = (Path(registry) if registry else ports_dir()) / f"{port}.lock"
    fh = _try_lock(path)
    if fh is None:
        holder = "unknown"
        try:
            holder = json.loads(path.read_text()).get("instance") or "unknown"
        except (OSError, ValueError, AttributeError):
            pass
        raise PortTaken(holder, port)
    fh.seek(0)
    fh.truncate()
    fh.write(json.dumps({"instance": instance, "state_dir": str(state_dir), "port": port}).encode())
    fh.flush()
    return fh


def _decode_env_key(name: str, value: str) -> bytes:
    try:
        raw = base64.urlsafe_b64decode(value.strip() + "=" * (-len(value.strip()) % 4))
    except (binascii.Error, ValueError) as e:
        raise ValueError(f"{name} is not URL-safe base64") from e
    if len(raw) < MIN_KEY_BYTES:
        raise ValueError(f"{name} must decode to at least {MIN_KEY_BYTES} bytes")
    return raw


def _file_key(path: Path) -> bytes:
    if path.is_file():
        data = path.read_bytes()
        if len(data) >= MIN_KEY_BYTES:
            return data
    path.parent.mkdir(parents=True, exist_ok=True)
    data = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(path, 0o600)
    return data


def ensure_keys(state_dir: Path, environ: Mapping[str, str] = os.environ) -> Keys:
    """The token-signing and session keys: env override, else a 0600 file in the state dir, created once."""
    state_dir = Path(state_dir)
    out = []
    for env_name, fname in ((TOKEN_KEY_ENV, "token.key"), (SESSION_KEY_ENV, "session.key")):
        val = environ.get(env_name)
        out.append(_decode_env_key(env_name, val) if val else _file_key(state_dir / fname))
    return Keys(token=out[0], session=out[1])
