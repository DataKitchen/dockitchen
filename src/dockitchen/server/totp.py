"""Authenticator-app codes (TOTP, RFC 6238 with SHA-1, 6 digits, 30-second steps) for admins who sign in with a
password on a team server (Task 29, B16 ruling 4). The standard library only: no new dependency (B16 ruling 13).

- `required(account, cfg)`: a team server's `admin` whose method is `password` or `local`. Google sign-in never asks
  (Google holds the second factor); single-user mode never asks.
- `verify` accepts the current step and one either side (`WINDOW`), and refuses any step at or before the account's
  `totp_last_step`: a code is good once, and an older code is never good after a newer one was used. The caller stores
  the matched step with a conditional UPDATE (`totp_last_step < step`), so two requests racing with one code get one
  session.
- The secret is stored sealed (`seal`/`unseal`): AES-256-GCM under a key derived from the instance's token key, the
  account id as associated data, so a database dump alone reveals no secret and a sealed value cannot be moved to
  another account. AES-GCM comes from `cryptography`, already installed as authlib's dependency.
- A `ticket` is the half-signed-in state between the password and the code: HMAC-signed under the session key, bound to
  one account and one purpose (`signin`, `enroll`, `settings`), good for `TICKET_S`. A sign-in ticket also carries
  the hash of an HttpOnly nonce cookie set with it (refused without that cookie) and the account's `totp_last_step`
  at issue (refused once that has moved, so a code accepted spends it). It grants nothing by itself: no
  route but `/signin/totp` and `/api/account/totp.confirm` reads one, and both still need a right code. An `enroll`
  or `settings` ticket carries the new secret, which its answer has shown the person already.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
from urllib.parse import quote

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

STEP_S = 30
DIGITS = 6
WINDOW = 1
TICKET_S = 300
PURPOSES = ("signin", "enroll", "settings", "password")     # "password": the forced change (Task 30)
_SEALED = "v1:"


def new_secret() -> str:
    """160 random bits, base32 without padding (what an authenticator app takes)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _key_bytes(secret: str) -> bytes:
    s = secret.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def _at_step(key: bytes, step: int) -> str:
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** DIGITS).zfill(DIGITS)


def code(secret: str, at: int) -> str:
    """The code for unix time `at`."""
    return _at_step(_key_bytes(secret), int(at) // STEP_S)


def verify(secret: str, code: str, at: int, last_step: int | None) -> int | None:
    """The step `code` matches within `WINDOW` steps of `at`, else None. A step at or before `last_step` is refused."""
    if not isinstance(code, str):
        return None
    given = code.replace(" ", "").replace("-", "")
    if len(given) != DIGITS or not given.isascii() or not given.isdigit():
        return None
    key = _key_bytes(secret)
    now = int(at) // STEP_S
    found = None
    for step in range(now - WINDOW, now + WINDOW + 1):      # every step is checked, so the time does not tell which
        if hmac.compare_digest(_at_step(key, step), given) and (last_step is None or step > last_step):
            found = step if found is None else found
    return found


def uri(secret: str, email: str, instance: str) -> str:
    """The `otpauth://` URI an authenticator app reads (as a QR code or pasted)."""
    issuer = quote(f"DocKitchen ({instance})", safe="()")
    return f"otpauth://totp/{issuer}:{quote(email, safe='@')}?secret={secret}&issuer={issuer}"


def required(account, cfg) -> bool:
    """Must this account have an authenticator app? (B16: a host-made `local` admin signs in with a password.) One
    without a secret enrols at its next password sign-in."""
    return not cfg.single_user and account.role == "admin" and account.method in ("password", "local")


def asks(account, cfg) -> bool:
    """Does a password sign-in by this account need a code? Those that must have an app, and any password account
    that enrolled one by choice (fix round 1 ruling: enrolment is a person's choice, and it is kept)."""
    return account.method in ("password", "local") and (required(account, cfg) or bool(account.totp_secret))


# ---- the secret at rest

def _seal_key(key: bytes) -> bytes:
    return hmac.new(key, b"dk-totp-secret-v1", hashlib.sha256).digest()


def seal(key: bytes, account_id, secret: str) -> str:
    """`secret` encrypted for the account's row (AES-256-GCM, the account id as associated data)."""
    nonce = os.urandom(12)
    ct = AESGCM(_seal_key(key)).encrypt(nonce, secret.encode("ascii"), str(account_id).encode())
    return _SEALED + base64.urlsafe_b64encode(nonce + ct).decode("ascii")


def unseal(key: bytes, account_id, sealed: str | None) -> str | None:
    """The secret `seal` stored, or None (nothing stored, another key, another account, or tampered)."""
    if not isinstance(sealed, str) or not sealed.startswith(_SEALED):
        return None
    try:
        raw = base64.urlsafe_b64decode(sealed[len(_SEALED):])
        out = AESGCM(_seal_key(key)).decrypt(raw[:12], raw[12:], str(account_id).encode())
        return out.decode("ascii")
    except (ValueError, InvalidTag, UnicodeDecodeError):
        return None


# ---- the half-signed-in ticket

def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _mac(key: bytes, payload: str) -> str:
    return _b64(hmac.new(key, f"dk-totp-ticket:{payload}".encode(), hashlib.sha256).digest())


def bind_hash(nonce: str) -> str:
    """What a ticket keeps of its browser's nonce cookie."""
    return hashlib.sha256(f"dk-totp-bind:{nonce}".encode()).hexdigest()


def ticket(key: bytes, account_id, purpose: str, secret: str | None = None, *, now: float | None = None,
           bind: str | None = None, last_step: int | None = None) -> str:
    """A signed ticket for `account_id` and `purpose`, good for `TICKET_S`. `bind`: `bind_hash` of the nonce cookie
    set with it (the ticket is good only beside that cookie). `last_step`: the account's `totp_last_step` when it was
    issued (the ticket is spent once that moves, so a code accepted spends it)."""
    if purpose not in PURPOSES:
        raise ValueError(f"unknown ticket purpose {purpose!r}")
    fields = {"account": str(account_id), "purpose": purpose, "exp": int(time.time() if now is None else now) + TICKET_S,
              "n": secrets.token_urlsafe(8)}
    if secret is not None:
        fields["secret"] = secret
    if bind is not None:
        fields["bind"] = bind
        fields["step"] = -1 if last_step is None else int(last_step)
    payload = _b64(json.dumps(fields, separators=(",", ":")).encode())
    return f"{payload}.{_mac(key, payload)}"


def read_ticket(key: bytes, ticket: str, purpose: str, *, now: float | None = None) -> dict | None:
    """The ticket's fields when `key` signed it for `purpose` and it has not expired, else None."""
    if not isinstance(ticket, str) or len(ticket) > 2048 or ticket.count(".") != 1:
        return None
    payload, sig = ticket.split(".")
    if not payload.isascii() or not sig.isascii() or not hmac.compare_digest(sig, _mac(key, payload)):
        return None
    try:
        fields = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError:
        return None
    if not isinstance(fields, dict) or fields.get("purpose") != purpose or not isinstance(fields.get("account"), str):
        return None
    exp = fields.get("exp")
    t = time.time() if now is None else now
    if not isinstance(exp, int) or isinstance(exp, bool) or t >= exp:
        return None
    if "secret" in fields and not isinstance(fields["secret"], str):
        return None
    if "bind" in fields and (not isinstance(fields["bind"], str) or not isinstance(fields.get("step"), int)):
        return None
    return fields
