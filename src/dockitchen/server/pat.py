# Adapted from DataKitchen's TestGen Enterprise (DataKitchen, Inc.)
"""Personal access tokens (Task 20): `dkp_<instance>_<secret>`, a bearer credential for `/mcp` that a person makes on
the token page and pastes into a client that cannot do the OAuth sign-in.

A PAT is one row of `oauth_token` with `kind = 'pat'` and no client (`0005_pat.sql`). The row keeps the SHA-256 of the
whole token (`token_hash`), never the token: `create` returns the plain text once and nothing can read it back. It
authenticates as its account (B1: budgets and `Job.requester_id` key on `Account.user_id`, as for any other caller),
and the account's state is the verifier's check, made on every call (B3), so disabling an account refuses its PATs on
the very next request. `verify` also refuses a token of another instance, a revoked one and an expired one.

Lifetime: `DEFAULT_DAYS` (30) by default, at most `MAX_DAYS` (90). Revoking keeps the row (the list still shows it as
revoked, and by whom). `audit.record` hears `token_created` and `token_revoked` with the token's id and name, never the
token. `expiring` finds the tokens within `WARN_DAYS` of expiry that no warning has been logged for (housekeeping's
`warn_expiring_pats`).
"""
from __future__ import annotations

import datetime as dt
import re
import secrets
import unicodedata
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from dockitchen.server import audit
from dockitchen.server.models import Account
from dockitchen.server.oauth import tokens
from dockitchen.server.oauth.models import OAuth2Token

PREFIX = "dkp_"
DEFAULT_DAYS = 30
MAX_DAYS = 90
WARN_DAYS = 7
MAX_ACTIVE = 25             # live tokens one account may hold
MAX_NAME = 80
LAST_USED_EVERY_S = 60      # `last_used` moves at most once a minute, so a busy client does not write on every call
DAY_S = 86400


class PatError(ValueError):
    """A request refused for a reason safe to show the person who made it."""


@dataclass(frozen=True)
class PatSummary:
    """One token as its owner sees it: never the token or its hash. Times are epoch seconds."""
    id: str
    name: str
    created: int
    expires: int
    last_used: int | None
    status: str                 # active | expired | revoked
    revoked_by: str | None = None

    def record(self) -> dict:
        return {"id": self.id, "name": self.name, "created": self.created, "expires": self.expires,
                "last_used": self.last_used, "status": self.status, "revoked_by": self.revoked_by}


def _summary(row: OAuth2Token, now: int | None = None) -> PatSummary:
    now = tokens.now() if now is None else now
    expires = row.issued_at + row.expires_in
    status = "revoked" if row.access_revoked_at else "expired" if expires <= now else "active"
    return PatSummary(str(row.id), row.name or "", row.issued_at, expires, row.last_used, status, row.revoked_by)


def _mine(session: Session, account_id, token_id) -> OAuth2Token | None:
    try:
        tid = token_id if isinstance(token_id, uuid.UUID) else uuid.UUID(str(token_id))
    except ValueError:
        return None
    return session.scalars(select(OAuth2Token).where(OAuth2Token.id == tid, OAuth2Token.kind == "pat",
                                                     OAuth2Token.account_id == account_id)).first()


def _live(session: Session, account_id, now: int) -> int:
    rows = session.scalars(select(OAuth2Token).where(OAuth2Token.kind == "pat", OAuth2Token.account_id == account_id,
                                                     OAuth2Token.access_revoked_at == 0))
    return sum(1 for r in rows if r.issued_at + r.expires_in > now)


def create(session: Session, account: Account, name: str, days: int = DEFAULT_DAYS, *,
           instance: str) -> tuple[str, PatSummary]:
    """A new token for `account` on `instance`: (the plain token, its summary). The token is returned this once.
    PatError for an empty or long name, days outside 1..MAX_DAYS, or too many live tokens."""
    name = (name or "").strip() if isinstance(name, str) else ""
    if not name:
        raise PatError("A token needs a name.")
    if len(name) > MAX_NAME or any(unicodedata.category(c).startswith("C") for c in name):
        raise PatError(f"A token's name is at most {MAX_NAME} characters, with no control characters.")
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_DAYS:
        raise PatError(f"A token lasts between 1 and {MAX_DAYS} days.")
    now = tokens.now()
    if _live(session, account.id, now) >= MAX_ACTIVE:
        raise PatError(f"An account may hold {MAX_ACTIVE} live tokens: revoke one first.")
    token = f"{PREFIX}{instance}_{secrets.token_urlsafe(32)}"
    row = OAuth2Token(id=uuid.uuid4(), client_id=None, account_id=account.id, kind="pat", name=name,
                      token_hash=tokens.sha256(token), scope="", aud="", issued_at=now, expires_in=days * DAY_S,
                      family_issued_at=now)
    row.family_id = row.id
    row.jti = f"pat-{row.id.hex}"
    session.add(row)
    session.flush()
    audit.record(session, "token_created", account, token_id=str(row.id), name=name, days=days)
    session.commit()
    return token, _summary(row, now)


def list_for(session: Session, account: Account) -> list[PatSummary]:
    """The account's tokens, newest first: active, expired and revoked."""
    now = tokens.now()
    rows = session.scalars(select(OAuth2Token).where(OAuth2Token.kind == "pat", OAuth2Token.account_id == account.id)
                           .order_by(OAuth2Token.issued_at.desc(), OAuth2Token.id))
    return [_summary(r, now) for r in rows]


def revoke(session: Session, account: Account, token_id, by: str) -> PatSummary | None:
    """Revoke one of `account`'s own tokens (`by`: who did it, an account's user id). None when it is not the
    account's, does not exist or is revoked already; nothing of another account's is ever touched."""
    row = _mine(session, account.id, token_id)
    if row is None or row.access_revoked_at:
        return None
    row.access_revoked_at = tokens.now()
    row.revoked_by = by
    audit.record(session, "token_revoked", account, token_id=str(row.id), name=row.name or "", by=by)
    session.commit()
    return _summary(row)


def revoke_all(session: Session, account_id, by: str = "system") -> int:
    """Revoke every live token of the account (a role change or a removal, Task 30). Returns how many."""
    now = tokens.now()
    n = 0
    for row in session.scalars(select(OAuth2Token).where(OAuth2Token.kind == "pat",
                                                         OAuth2Token.account_id == account_id,
                                                         OAuth2Token.access_revoked_at == 0)):
        row.access_revoked_at, row.revoked_by = now, by
        n += 1
    session.commit()
    return n


_SHAPE = re.compile(r"^dkp_[a-z][a-z0-9-]*_[A-Za-z0-9_-]{20,}$")


def verify(session: Session, token: str, instance: str) -> Account | None:
    """The account a live personal access token of `instance` belongs to, or None (unknown, revoked, expired, another
    instance's). The account may be inactive: the caller (`verifier`) answers that with 403, not 401. An inactive
    account's token is returned (to be refused with 403) even once revoked: disabling an account revokes its tokens
    (Task 30), and the holder still hears why (B3)."""
    if not isinstance(token, str) or not _SHAPE.match(token) or not token.startswith(f"{PREFIX}{instance}_"):
        return None
    row = session.scalars(select(OAuth2Token).where(OAuth2Token.token_hash == tokens.sha256(token),
                                                    OAuth2Token.kind == "pat")).first()
    now = tokens.now()
    if row is None:
        return None
    account = session.get(Account, row.account_id)
    if account is None:
        return None
    if account.state != "active":
        return account
    if row.access_revoked_at or row.issued_at + row.expires_in <= now:
        return None
    if row.last_used is None or row.last_used <= now - LAST_USED_EVERY_S:
        row.last_used = now
        session.commit()
    return account


def expiring(session: Session, now: dt.datetime) -> list[tuple[OAuth2Token, Account]]:
    """(row, account) for each live token that expires within `WARN_DAYS` of `now` and has not been warned about."""
    t = int(now.timestamp())
    rows = session.scalars(select(OAuth2Token).where(OAuth2Token.kind == "pat", OAuth2Token.access_revoked_at == 0,
                                                     OAuth2Token.warned_at.is_(None))
                           .order_by(OAuth2Token.issued_at))
    out = []
    for row in rows:
        left = row.issued_at + row.expires_in - t
        if 0 < left <= WARN_DAYS * DAY_S:
            account = session.get(Account, row.account_id)
            if account is not None and account.state == "active":
                out.append((row, account))
    return out
