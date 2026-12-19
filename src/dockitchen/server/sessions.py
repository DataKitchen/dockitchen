"""Browser sessions: issued at sign-in, 12 hours idle and 7 days absolute, revoked server side.

The cookie value is `<id>.<signature>`: a random id and its HMAC-SHA256 under the instance's session key
(`keys/session.key`). The `web_session` row stores SHA-256 of the id, never the id, so the table alone signs nobody
in. The session's CSRF token is another HMAC of the id under the same key, so it changes when the id is rotated and
needs no column. A session counts only while its account is `active`: disabling an account ends its sessions at once.

The pre-session CSRF token (`presession_token`) is what `GET /signin` hands out before anyone is signed in: a random
nonce and its HMAC, set in the CSRF cookie and the page's `<meta name="dk-csrf">` (double submit).
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import secrets

from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from dockitchen.server.models import Account, WebSession

IDLE_S = 12 * 3600
ABSOLUTE_S = 7 * 86400
TOUCH_S = 60            # last_seen is written at most once a minute per session


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _mac(key: bytes, purpose: str, value: str) -> str:
    digest = hmac.new(key, f"{purpose}:{value}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def same(a: str | None, b: str | None) -> bool:
    """Constant-time equality of two tokens; False when either is missing."""
    if not isinstance(a, str) or not isinstance(b, str) or not a or not b:
        return False
    return hmac.compare_digest(a.encode("utf-8", "surrogateescape"), b.encode("utf-8", "surrogateescape"))


def _hash(sid: str) -> str:
    return hashlib.sha256(sid.encode("ascii")).hexdigest()


def _session_id(cookie: str | None, key: bytes) -> str | None:
    """The id inside a well-signed cookie value, else None."""
    if not isinstance(cookie, str) or cookie.count(".") != 1:
        return None
    sid, sig = cookie.split(".")
    if not sid or not sid.isascii() or not same(sig, _mac(key, "dk-session", sid)):
        return None
    return sid


def csrf_for(cookie: str | None, key: bytes) -> str | None:
    """The CSRF token of the session in `cookie` (None for a cookie this key did not sign)."""
    sid = _session_id(cookie, key)
    return _mac(key, "dk-csrf", sid) if sid else None


def presession_token(key: bytes) -> str:
    nonce = secrets.token_urlsafe(24)
    return f"{nonce}.{_mac(key, 'dk-presession', nonce)}"


def presession_ok(token: str | None, key: bytes) -> bool:
    """Was `token` made by `presession_token` under `key`?"""
    if not isinstance(token, str) or token.count(".") != 1:
        return False
    nonce, sig = token.split(".")
    return bool(nonce) and nonce.isascii() and same(sig, _mac(key, "dk-presession", nonce))


def issue(session: Session, account: Account, key: bytes) -> tuple[str, str]:
    """Start a session for `account`; returns (cookie value, CSRF token). Records the sign-in time on the account."""
    sid = secrets.token_urlsafe(32)
    now = _now()
    session.add(WebSession(id_hash=_hash(sid), account_id=account.id, created=now, last_seen=now,
                           expires=now + dt.timedelta(seconds=ABSOLUTE_S)))
    session.execute(update(Account).where(Account.id == account.id).values(last_sign_in=now))
    session.commit()
    cookie = f"{sid}.{_mac(key, 'dk-session', sid)}"
    return cookie, _mac(key, "dk-csrf", sid)


def load(session: Session, cookie: str | None, key: bytes, now: dt.datetime | None = None) -> WebSession | None:
    """The live session in `cookie`, or None: a bad signature, an unknown or revoked id, idle longer than `IDLE_S`,
    older than `ABSOLUTE_S`, or an account that is not `active`. A live one counts `now` as activity."""
    sid = _session_id(cookie, key)
    if sid is None:
        return None
    now = now or _now()
    row = session.get(WebSession, _hash(sid))
    if row is None or row.revoked is not None:
        return None
    if now - row.last_seen > dt.timedelta(seconds=IDLE_S):
        return None
    if now >= row.created + dt.timedelta(seconds=ABSOLUTE_S) or now >= row.expires:
        return None
    if row.account is None or row.account.state != "active":
        return None
    if now - row.last_seen >= dt.timedelta(seconds=TOUCH_S):
        row.last_seen = now
        session.commit()
    return row


def revoke(session: Session, cookie: str | None, key: bytes) -> bool:
    """End the session in `cookie`. True when a live row was revoked."""
    sid = _session_id(cookie, key)
    if sid is None:
        return False
    n = session.execute(update(WebSession).where(WebSession.id_hash == _hash(sid), WebSession.revoked.is_(None))
                        .values(revoked=_now())).rowcount
    session.commit()
    return bool(n)


def revoke_all(session: Session, account_id, *, keep: str | None = None) -> int:
    """End every live session of an account (disabled, password reset, role change), except the one whose `id_hash`
    is `keep` (the browser making the change). Returns how many."""
    q = update(WebSession).where(WebSession.account_id == account_id, WebSession.revoked.is_(None))
    if keep is not None:
        q = q.where(WebSession.id_hash != keep)
    n = session.execute(q.values(revoked=_now())).rowcount
    session.commit()
    return n


def prune(session: Session, now: dt.datetime | None = None) -> int:
    """Delete rows past their absolute expiry, and rows revoked or idle-expired more than a day ago (housekeeping)."""
    now = now or _now()
    day = dt.timedelta(days=1)
    n = session.execute(delete(WebSession).where(
        (WebSession.expires <= now) | (WebSession.revoked <= now - day)
        | (WebSession.last_seen <= now - dt.timedelta(seconds=IDLE_S) - day))).rowcount
    session.commit()
    return n
