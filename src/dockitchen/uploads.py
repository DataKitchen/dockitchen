"""Image upload links for the MCP (0.6.2): the bytes of a local picture reach the server without passing through the
model.

`image_upload(doc)` calls `create`: a fresh upload id and a token (`secrets.token_urlsafe(32)`), tied to the signed-in
account and that one document, for `TTL_S` seconds. The agent sends the file with one curl to `/mcp/upload/<id>`,
the token in the `X-DocKitchen-Upload-Token` header (never in the URL, so no access log, ours or a proxy's, records
it); the route calls `receive`, which checks the token in constant time, then the bytes exactly as `add_image` does
(`images_store`: at most 10 MB, a PNG, JPEG, WebP or GIF by its first bytes; SVG is refused). A token sends once.
`add_image` with `upload: <id>` then takes the bytes through `claimed`, for the same account and document only, and
the upload is gone once the image is in; a failed add gives it back for another try until it expires.

Files, under the workspace root's `.dockitchen/uploads/` (which holds a `.gitignore` of `*`): `<id>.json` (document,
account, the token's SHA-256, expiry) and, once sent, `<id>.bin`. Only the token's hash is stored. Every call sweeps
uploads past their expiry, and the server's daily housekeeping does too, so an unused upload never stays.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from dockitchen import images_store

DIR = ".dockitchen/uploads"
TTL_S = 600                 # seconds an upload link lives, sent or not
MAX_PENDING = 5             # live uploads one account may hold at once (each up to 10 MB)
TOKEN_HEADER = "X-DocKitchen-Upload-Token"  # noqa: S105 (a header name)
PATH = "/mcp/upload/"       # the route: under /mcp, so it is https only, takes no cookie and needs no CSRF header
ID_RE = re.compile(r"u[A-Za-z0-9_-]{16}")
_LOCK = threading.Lock()    # one server process: every change to the folder goes through here


class UploadError(ValueError):
    """An upload refused; the message is shown as is, `status` is the HTTP status the route answers."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _dir(root: Path) -> Path:
    d = Path(root) / DIR
    d.mkdir(parents=True, exist_ok=True)
    ignore = d / ".gitignore"
    if not ignore.is_file():
        ignore.write_text("*\n", encoding="utf-8")
    return d


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _check_id(upload_id: str) -> None:
    if not isinstance(upload_id, str) or not ID_RE.fullmatch(upload_id):
        raise UploadError("not a valid upload address", 403)


def _load(d: Path, upload_id: str) -> dict | None:
    try:
        meta = json.loads((d / f"{upload_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


def _write(path: Path, data: bytes) -> None:
    """Write `path` whole (a temporary file renamed over it), readable by this user only."""
    tmp = path.with_name(path.name + f".{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _remove(d: Path, upload_id: str) -> None:
    for suffix in (".bin", ".json"):
        with contextlib.suppress(FileNotFoundError):
            (d / f"{upload_id}{suffix}").unlink()


def _sweep(d: Path, now: float) -> int:
    gone = 0
    for path in d.glob("*.json"):
        meta = _load(d, path.stem)
        if meta is None or float(meta.get("expires", 0)) <= now:
            _remove(d, path.stem)
            gone += 1
    for path in d.glob("*.tmp"):        # a write cut off (the server stopped mid-way)
        with contextlib.suppress(OSError):
            if path.stat().st_mtime < now - TTL_S:
                path.unlink()
    for path in d.glob("*.bin"):        # bytes whose record is gone
        if not (d / f"{path.stem}.json").exists():
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
    return gone


def sweep(root: Path, now: float | None = None) -> int:
    """Delete every upload past its expiry (sent or not); how many."""
    d = Path(root) / DIR
    if not d.is_dir():
        return 0
    with _LOCK:
        return _sweep(d, time.time() if now is None else now)


def create(root: Path, doc: str, account: str, now: float | None = None) -> dict:
    """A new upload for `account` on `doc`: `{id, token, expires_in_s}`. The token is shown only here."""
    if not account:
        raise UploadError("an upload needs the signed-in account", 403)
    now = time.time() if now is None else now
    with _LOCK:
        d = _dir(root)
        _sweep(d, now)
        mine = sum(1 for p in d.glob("*.json") if (_load(d, p.stem) or {}).get("account") == account)
        if mine >= MAX_PENDING:
            raise UploadError(f"too many upload links waiting ({MAX_PENDING}): use or let one expire first", 429)
        upload_id = "u" + secrets.token_urlsafe(12)
        token = secrets.token_urlsafe(32)
        meta = {"id": upload_id, "doc": doc, "account": account, "token_sha256": _hash(token),
                "expires": now + TTL_S, "received": False}
        _write(d / f"{upload_id}.json", json.dumps(meta).encode("utf-8"))
    return {"id": upload_id, "token": token, "expires_in_s": TTL_S}


def _verify(d: Path, upload_id: str, token: str, now: float) -> dict:
    """The upload's record when `token` is its token and it may still be sent to; the caller holds `_LOCK`.
    UploadError 403 (no such upload, or the wrong token), 410 expired, 409 already used."""
    if not isinstance(upload_id, str) or not ID_RE.fullmatch(upload_id):
        raise UploadError("not a valid upload address or token", 403)
    meta = _load(d, upload_id)
    expected = meta.get("token_sha256") if meta else None
    # always compare, so a missing upload and a wrong token take the same time
    ok = hmac.compare_digest(_hash(token if isinstance(token, str) else ""),
                             expected if isinstance(expected, str) else "0" * 64)
    if meta is None or not ok:
        raise UploadError("not a valid upload address or token", 403)
    if float(meta.get("expires", 0)) <= now:
        _remove(d, upload_id)
        raise UploadError("this upload link has expired: ask image_upload for a new one", 410)
    if meta.get("received"):
        raise UploadError("this upload link was already used: ask image_upload for a new one", 409)
    return meta


def check(root: Path, upload_id: str, token: str, now: float | None = None) -> None:
    """May `token` send to upload `upload_id` now? The route asks before it reads a byte of the body, so a request
    with no valid token costs no memory. UploadError as `receive`'s (403, 410, 409)."""
    now = time.time() if now is None else now
    with _LOCK:
        _verify(_dir(root), upload_id, token, now)


def receive(root: Path, upload_id: str, token: str, data: bytes, now: float | None = None) -> dict:
    """Store the bytes sent to upload `upload_id` with `token`: `{id, type, bytes}`. UploadError (403 not a valid
    address or token, 410 expired, 409 already used, 413 too large, 415 not an accepted image). A refused image does
    not use up the token."""
    _check_id(upload_id)
    now = time.time() if now is None else now
    with _LOCK:
        d = _dir(root)
        meta = _verify(d, upload_id, token, now)
        if len(data) > images_store.MAX_IMAGE_BYTES:
            raise UploadError(f"the image is larger than {images_store._mb(images_store.MAX_IMAGE_BYTES)}", 413)
        kind = images_store.sniff_type(data)
        if kind is None:
            raise UploadError("the file is not a PNG, JPEG, WebP or GIF", 415)
        _write(d / f"{upload_id}.bin", data)
        meta.update(received=True, type=kind, bytes=len(data))
        _write(d / f"{upload_id}.json", json.dumps(meta).encode("utf-8"))
    return {"id": upload_id, "type": kind, "bytes": len(data)}


class Claim:
    """The bytes of an upload `add_image` is using. Deleted when the `claimed` block ends, unless `keep()` was called
    (or the block raised): then the upload is there for another try."""

    def __init__(self, data: bytes):
        self.data = data
        self.kept = False

    def keep(self) -> None:
        self.kept = True


_CLAIMED: set[str] = set()


@contextlib.contextmanager
def claimed(root: Path, upload_id: str, doc: str, account: str, now: float | None = None):
    """The bytes sent to `upload_id`, for `account` on `doc` only, as a `Claim`; while the block runs no other call
    can take them. UploadError when there is no such upload for this account (or it has expired), it is for another
    document, or nothing was sent to it yet."""
    if not isinstance(upload_id, str) or not ID_RE.fullmatch(upload_id):
        raise UploadError("no upload by that id", 400)
    now = time.time() if now is None else now
    missing = "no upload by that id for you (it may have expired: ask image_upload for a new one)"
    with _LOCK:
        d = _dir(root)
        _sweep(d, now)
        meta = _load(d, upload_id)
        if meta is None or not account or not hmac.compare_digest(str(meta.get("account", "")).encode("utf-8"), account.encode("utf-8")) \
                or upload_id in _CLAIMED:
            raise UploadError(missing, 400)
        if meta.get("doc") != doc:
            raise UploadError(f"upload {upload_id} is for another document", 400)
        if not meta.get("received"):
            raise UploadError(f"nothing was sent to upload {upload_id} yet: run its curl command first", 400)
        try:
            data = (d / f"{upload_id}.bin").read_bytes()
        except OSError:
            raise UploadError(missing, 400) from None
        _CLAIMED.add(upload_id)
    claim = Claim(data)
    try:
        yield claim
    except BaseException:
        claim.kept = True
        raise
    finally:
        with _LOCK:
            _CLAIMED.discard(upload_id)
            if not claim.kept:
                _remove(d, upload_id)
