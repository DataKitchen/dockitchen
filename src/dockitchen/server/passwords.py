"""Password hashing and policy. bcrypt reads only the first 72 bytes of its input, so a long password would verify
against any other that shares its first 72 bytes. Every password is therefore pre-hashed: bcrypt gets
base64(sha256(utf-8 password)), always 44 bytes, which carries every character of the password."""
from __future__ import annotations

import base64
import hashlib
from functools import lru_cache
from pathlib import Path

import bcrypt

MIN_LENGTH = 8
MAX_LENGTH = 128
COMMON_LIST = Path(__file__).parent / "data" / "common-passwords.txt"     # SecLists 10k-most-common (MIT)


def _prehash(pw: str) -> bytes:
    return base64.b64encode(hashlib.sha256(pw.encode("utf-8")).digest())


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(_prehash(pw), bcrypt.gensalt()).decode("ascii")


def verify(pw: str, hashed: str | None) -> bool:
    """Does `pw` match `hashed`? False, never an exception, for a missing (None, "") or malformed hash."""
    if not isinstance(pw, str) or not isinstance(hashed, str) or not hashed:
        return False
    try:
        return bcrypt.checkpw(_prehash(pw), hashed.encode("ascii"))
    except (ValueError, TypeError, UnicodeError):
        return False


@lru_cache(maxsize=1)
def dummy_hash() -> str:
    """A real bcrypt hash of a random password, made once: sign-in verifies against it when there is no account or
    no password, so those cases cost the same bcrypt work as a wrong password."""
    import secrets
    return hash_password(secrets.token_urlsafe(32))


@lru_cache(maxsize=1)
def _common() -> frozenset[str]:
    return frozenset(line.strip().casefold() for line in COMMON_LIST.read_text(encoding="utf-8").splitlines()
                     if line.strip())


def problem(pw: str, email: str) -> str | None:
    """Why `pw` is refused, or None. The reason never repeats the password."""
    if len(pw) < MIN_LENGTH:
        return f"the password must be at least {MIN_LENGTH} characters"
    if len(pw) > MAX_LENGTH:
        return f"the password must be at most {MAX_LENGTH} characters"
    folded = pw.casefold()
    if folded in _common():
        return "that password is on the list of commonly used passwords"
    address = email.strip().casefold()
    if folded in (address, address.split("@", 1)[0]):
        return "the password must not be your email address"
    return None
