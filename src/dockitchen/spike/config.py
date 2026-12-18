"""Spike A settings: fixed values, bound to loopback only."""
from __future__ import annotations

import os
import secrets
from pathlib import Path

HOST = "127.0.0.1"
PORT = int(os.environ.get("DK_SPIKE_PORT", "8765"))
BASE_URL = f"http://{HOST}:{PORT}"
MCP_URL = f"{BASE_URL}/mcp"
STATE = Path(os.environ.get("DK_SPIKE_STATE", "/tmp/dk-spike-a"))
PGDATA = STATE / "pgdata"
WORKSPACE = Path(os.environ.get("DK_SPIKE_WORKSPACE", str(STATE / "ws")))
REQUEST_LOG = STATE / "requests.log"

ACCESS_TOKEN_EXPIRES_IN = 3600
REFRESH_TOKEN_EXPIRES_IN = 30 * 24 * 3600
SIGNIN_EXPIRES_IN = 24 * 3600
SIGNIN_COOKIE = "dk_spike_signin"

# The one hard-coded account.
ACCOUNT = os.environ.get("DK_SPIKE_USER", "owner")
PASSWORD = os.environ.get("DK_SPIKE_PASSWORD", "spike-password-1")


def token_key() -> bytes:
    """32 random bytes in <state>/keys/token.key, mode 0600, written on first use."""
    path = STATE / "keys" / "token.key"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(secrets.token_bytes(32))
    return path.read_bytes()
