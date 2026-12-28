"""The audit log (Task 23, C7, C23): who signed in, was refused, used a token, published, changed a setting, spent
model calls or (0.7) changed the workspace's packs. `publish_live_by_agent` and `unpublish_live_by_agent` (0.6.5) are
an agent's live publish or unpublish, with the `agent` and the person it acted `for` (live_gate.py).
`publish_refused` and `unpublish_refused` (0.6.2) are an agent's publish or unpublish that only a person may make, when
`publish: agents_live` is false, with the `reason` it was told. `record(session, action, account, **fields)` writes one
`audit_log` row.

- The row is written in a transaction of its own, on the session's engine, so it stays when the caller rolls back (a
  refusal's own request often does) and never commits half of the caller's work. A failed write is logged, never
  raised: an audit failure must not turn a sign-in or a refusal into a 500.
- Never a secret. `clean` drops the value of any field named like one (`password`, `token`, `secret`, `cookie`,
  `authorization`, `api_key`, `csrf`, `*_hash`) and cuts any token-shaped text (`dkp_...`, `sk-...`, a bearer value, a
  JWT) out of every string, however nested. Callers should not pass these at all; this is the backstop.
- `token_used` is written at most once per token per UTC hour, so a busy client does not flood the log (a decision:
  one row an hour still shows that a token is live and from which client, and a day of use is 24 rows, not
  thousands). OAuth and personal tokens alike keep the hour in the row's `audited_at` (epoch seconds), set by one
  conditional UPDATE, so two concurrent calls write one row and a restart forgets nothing.
- `denied` rows from the web (`record_denied`) are throttled per (who, reason): the same denial from the same account
  or address is written once a minute. Without that, one unauthenticated client could grow the table without bound.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
import threading
import uuid
from collections.abc import Mapping

from sqlalchemy import Connection, Engine, delete, select, update
from sqlalchemy.orm import Session

from dockitchen.server.models import AuditRecord

LOG = logging.getLogger("dockitchen.server.audit")

ACTIONS = ("signin", "signin_failed", "signout", "denied", "token_used", "token_created", "token_revoked", "publish",
           "unpublish", "publish_refused", "unpublish_refused",
           "publish_live_by_agent", "unpublish_live_by_agent", "settings_changed", "job_spend", "join_requested", "totp_enrolled",
           # Admin account operations (Task 30): the row's account is the admin who acted, `target` the account.
           "account_created", "account_approved", "account_declined", "account_disabled", "account_enabled",
           "account_deleted", "password_reset", "password_changed", "admin_granted", "admin_revoked", "tokens_revoked",
           "totp_reset",
           # Packs (0.7, P13): an agent's request, and a person's add, update, remove or decline in the app. Each row
           # names the pack, its source, ref and commit; `requested_by` the agent when one asked.
           "pack_requested", "pack_added", "pack_updated", "pack_removed", "pack_declined",
           # `pack_fetched`: the server fetched a packs.lock entry's commit for the first time (a fresh clone), with
           # the entry's name, source, tag, commit and approved_by.
           "pack_fetched",
           # Plugins (0.7, P2): an installed plugin the server config's `plugins: allow:` blocked, one row per plugin at
           # each start, with `plugin`, `package`, `version` and `reason`.
           "plugin_blocked",
           # Human review before publishing (0.7, server/human_review.py): who asked whom for which destination, who
           # accepted (with the step the yes is) or asked for changes, a cancel and a move; `publish_refused` carries a
           # live publish the review held (from MCP or the app's Publish box, with `waits_for`); `review_refused` an
           # answer refused (the asker's own, or a 403).
           "review_requested", "review_accepted", "review_changes_asked", "review_cancelled", "review_moved",
           "review_refused",
           "account_slack_set")
# The OAuth server's own events (Task 18), kept as they were.
OAUTH_ACTIONS = ("oauth_consent", "oauth_code_reuse", "oauth_refresh_reuse", "oauth_refresh_replayed",
                 "oauth_token_issued", "oauth_token_refreshed", "oauth_token_revoked")
RETENTION_DAYS = 365
DENIED_THROTTLE_S = 60
MAX_TEXT = 500

_SECRET_KEY = re.compile(r"(.*[_-])?(pass(word|wd)?|secret|token|authorization|cookie|api[_-]?key|csrf|hash|bearer)",
                         re.I)
_TOKENISH = re.compile(r"dkp_[A-Za-z0-9_-]{8,}|sk-[A-Za-z0-9_-]{10,}|Bearer\s+\S+"
                       r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*", re.I)
REDACTED = "[redacted]"


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _clean_value(value, depth: int = 0):
    if depth > 4:
        return REDACTED if not isinstance(value, (int, float, bool, type(None))) else value
    if isinstance(value, str):
        return _TOKENISH.sub(REDACTED, value)[:MAX_TEXT]
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    if isinstance(value, Mapping):
        return clean(value, depth + 1)
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_clean_value(v, depth + 1) for v in list(value)[:50]]
    return _TOKENISH.sub(REDACTED, str(value))[:MAX_TEXT]


def clean(fields: Mapping, depth: int = 0) -> dict:
    """`fields` as JSON-safe data without any secret (see the module docstring)."""
    out = {}
    for key, value in fields.items():
        name = str(key)[:100]
        out[name] = REDACTED if _SECRET_KEY.fullmatch(name) else _clean_value(value, depth)
    return out


def _account_ids(account) -> tuple[uuid.UUID | None, str | None]:
    if account is None:
        return None, None
    raw = getattr(account, "id", None)
    try:
        account_id = raw if isinstance(raw, uuid.UUID) or raw is None else uuid.UUID(str(raw))
    except ValueError:
        account_id = None
    return account_id, getattr(account, "user_id", None)


def _engine(session) -> Engine:
    """The engine under `session`, even when the caller's session is bound to a connection: the row is written in a
    transaction of its own, on a connection of its own, not the caller's. Anything else (a stand-in such as a
    MagicMock) is refused: a row "written" to it would be lost without a word (0.7.1)."""
    bind = session.get_bind()
    engine = bind.engine if isinstance(bind, Connection) else bind
    if not isinstance(engine, Engine):
        raise TypeError(f"the session's bind is not a database engine ({type(bind).__name__})")
    return engine


def _write(bind, action: str, account, fields: Mapping) -> None:
    account_id, user_id = _account_ids(account)
    row = AuditRecord(action=action, account_id=account_id, user_id=user_id, fields=clean(fields))
    with Session(bind) as own:
        own.add(row)
        own.commit()


def record(session, action: str, account, **fields) -> None:
    """Write one row: `action` by `account` (None when unknown) with `fields`. Never raises."""
    try:
        _write(_engine(session), action, account, fields)
    except Exception:       # noqa: BLE001 - see the module docstring
        LOG.exception("could not write the audit row for %s", action)


# ---- denials

_denied_seen: dict[tuple, float] = {}
_lock = threading.Lock()


def _throttled(key: tuple, now: float) -> bool:
    with _lock:
        if len(_denied_seen) > 5000:
            for k in [k for k, t in _denied_seen.items() if now - t >= DENIED_THROTTLE_S]:
                del _denied_seen[k]
        last = _denied_seen.get(key)
        if last is not None and now - last < DENIED_THROTTLE_S:
            return True
        _denied_seen[key] = now
        return False


def record_denied(sessionmaker, account, *, reason: str, who: str | None = None, throttle: str | None = None,
                  **fields) -> None:
    """A `denied` row, at most one a minute per (account, else `who`, e.g. an address), reason and `throttle` (a
    bounded extra key, such as a route's pattern; never a raw path). `sessionmaker` is the app's (or None: nothing is
    written). Never raises."""
    import time
    if sessionmaker is None:
        return
    _, user_id = _account_ids(account)
    if _throttled((user_id or who or "?", reason, throttle), time.monotonic()):
        return
    try:
        with sessionmaker() as s:
            record(s, "denied", account, reason=reason, **({"ip": who} if who and not user_id else {}), **fields)
    except Exception:       # noqa: BLE001
        LOG.exception("could not write the audit row for a denial")


# ---- token use

def _hour(now: dt.datetime) -> int:
    return int(now.astimezone(dt.UTC).replace(minute=0, second=0, microsecond=0).timestamp())


def token_used(session, account, *, jti: str | None = None, token_hash: str | None = None,
               now: dt.datetime | None = None, **fields) -> bool:
    """`token_used` for the OAuth access token `jti` or the personal token whose SHA-256 is `token_hash`, unless one was
    written in this UTC hour. True when it wrote. The hour is the row's `audited_at`, claimed by one conditional UPDATE:
    two concurrent calls write one row and a restart forgets nothing."""
    from dockitchen.server.oauth.models import OAuth2Token
    now = now or utcnow()
    hour = _hour(now)
    if (jti is None) == (token_hash is None):
        raise ValueError("name the token by its jti or its hash")
    which = OAuth2Token.jti == jti if jti is not None else OAuth2Token.token_hash == token_hash
    try:
        with Session(_engine(session)) as own:
            claimed = own.execute(update(OAuth2Token).where(which, (OAuth2Token.audited_at.is_(None))
                                                            | (OAuth2Token.audited_at < hour))
                                  .values(audited_at=hour)).rowcount
            own.commit()
    except Exception:       # noqa: BLE001
        LOG.exception("could not note a token's use")
        return False
    if claimed:
        record(session, "token_used", account, kind="oauth" if jti is not None else "pat", **fields)
    return bool(claimed)


# ---- retention

DELETE_BATCH = 10_000


def delete_old_audit(session: Session, now: dt.datetime, cfg) -> None:     # noqa: ARG001
    """Housekeeping (C18): rows older than 365 days, deleted `DELETE_BATCH` at a time so a first run over a large table
    holds no long lock."""
    cutoff = now - dt.timedelta(days=RETENTION_DAYS)
    total = 0
    while True:
        ids = select(AuditRecord.id).where(AuditRecord.at < cutoff).limit(DELETE_BATCH)
        n = session.execute(delete(AuditRecord).where(AuditRecord.id.in_(ids))).rowcount
        session.commit()
        total += n
        if n < DELETE_BATCH:
            break
    if total:
        LOG.info("deleted %d audit rows older than %d days", total, RETENTION_DAYS)
