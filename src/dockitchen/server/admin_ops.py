"""The admin's account operations on a team server (Task 30): the account list, approving and declining requests to
join, disabling, enabling, deleting, resetting a password or a lost authenticator, changing a role, revoking tokens
and making a password account. The web routes are `app/api/admin.py`; each is `role="admin"`, so the role is checked
once, in a dependency, before any of this runs (B16 ruling 13).

How each operation is shaped (B16 ruling 1: a global account list, never per-project memberships):
- every operation takes `(session, actor, account_id, ...)`, checks again that the actor is an active admin (the role
  may have changed since the request's session was loaded), writes its audit row and commits. The row's account is
  the actor; `target` names the account acted on (its user id), as `record_membership` names its member. `_audit`
  never raises (`audit.record`'s rule);
- a role change is its own row (`admin_granted`, `admin_revoked`), apart from anything else;
- `delete` records `account_deleted` before the row goes, so the record names the account. Sessions and tokens go
  with it (ON DELETE CASCADE); audit rows and `job.requester_id` keep the user id, so a deleted account's commits and
  comments keep its name.

The last admin. `disable`, `delete` and `set_role(role="user")` lock the active admin rows (`SELECT ... FOR UPDATE`,
`_lock_admins`) before deciding, so two admins demoting each other at once are serialized: the second sees the first's
change and gets `AdminError(LAST_ADMIN)`. An admin may not disable or delete their own account (another admin must).

A role change ends the target's browser sessions (B6); tokens read the role on every call, so they stay. Disabling ends
sessions, personal access tokens and OAuth tokens. A password reset returns a temporary password once (it is never
stored, logged or audited), marks the account `must_change_password` and ends its sessions: the temporary password
signs in only to `POST /signin/password`.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
import secrets
import uuid
from dataclasses import asdict, dataclass

from sqlalchemy import delete as sql_delete, or_, select
from sqlalchemy.orm import Session

from dockitchen.server import accounts, audit, join, passwords, pat, sessions
from dockitchen.server.models import Account, AuditRecord
from dockitchen.server.oauth import tokens
from dockitchen.server.oauth.models import OAuth2Token

LOG = logging.getLogger("dockitchen.server.admin")

LAST_ADMIN = "the last admin cannot be removed or demoted"
NOT_ADMIN = "only an admin can do this"
NEEDS_TOTP = "this account signs in with a password: it must enrol an authenticator app first"
SELF = "you cannot {what} your own account: ask another admin"
STATES = ("pending", "active", "disabled")
AUDIT_MAX = 200


class AdminError(ValueError):
    """The operation is refused for a reason safe to show the admin (409)."""


class NotFound(LookupError):
    """No such account (404)."""


class NotAdmin(PermissionError):
    """The actor is no longer an active admin (403)."""


@dataclass(frozen=True)
class AccountRow:
    id: str
    user_id: str
    email: str
    name: str
    method: str
    role: str
    state: str
    created: str | None
    approved_by: str | None
    last_sign_in: str | None
    username: str | None
    join_reason: str | None
    requested_at: str | None
    totp: bool
    live_tokens: int
    slack_id: str | None = None     # a Slack member ID, so a review request tags them (0.7)

    def record(self) -> dict:
        return asdict(self)


def _iso(t: dt.datetime | None) -> str | None:
    return t.astimezone(dt.UTC).isoformat(timespec="seconds") if t is not None else None


def _uuid(value) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError:
        raise NotFound("no such account") from None


def _live(row: OAuth2Token, now: int) -> bool:
    if row.kind == "pat":
        return not row.access_revoked_at and row.issued_at + row.expires_in > now
    return (not row.access_revoked_at and not row.is_expired()) or row.is_refresh_token_active()


def _row(acct: Account, live_tokens: int) -> AccountRow:
    return AccountRow(str(acct.id), acct.user_id, acct.email, acct.name or "", acct.method, acct.role, acct.state,
                      _iso(acct.created), acct.approved_by, _iso(acct.last_sign_in), acct.username, acct.join_reason,
                      _iso(acct.requested_at), bool(acct.totp_secret), live_tokens, getattr(acct, "slack_id", None))


def account_row(session: Session, acct: Account) -> AccountRow:
    now = tokens.now()
    n = sum(1 for t in session.scalars(select(OAuth2Token).where(OAuth2Token.account_id == acct.id)) if _live(t, now))
    return _row(acct, n)


def list_accounts(session: Session, *, state: str | None = None) -> list[AccountRow]:
    """Every account (or those in `state`), pending first by request time, then by user id. Never a hash or secret."""
    if state is not None and state not in STATES:
        raise ValueError(f"state is one of {', '.join(STATES)}")
    q = select(Account)
    if state is not None:
        q = q.where(Account.state == state)
    now = tokens.now()
    counts: dict[uuid.UUID, int] = {}
    for t in session.scalars(select(OAuth2Token)):
        if _live(t, now):
            counts[t.account_id] = counts.get(t.account_id, 0) + 1
    rows = list(session.scalars(q))
    rows.sort(key=lambda a: (a.state != "pending", a.requested_at or dt.datetime.max.replace(tzinfo=dt.UTC),
                             a.user_id))
    return [_row(a, counts.get(a.id, 0)) for a in rows]


# ---- the checks every operation makes

def _audit(session: Session, action: str, actor: Account, target: Account | None, **fields) -> None:
    """One row: `action` by `actor` on `target` (named by user id and email). Never raises."""
    named = {"target": target.user_id, "target_id": str(target.id), "email": target.email} if target is not None else {}
    audit.record(session, action, actor, **named, **fields)


def _actor(session: Session, actor: Account, *, locked: set[uuid.UUID] | None = None) -> Account:
    """The actor as the database holds it now; NotAdmin unless it is an active admin (in `locked`, when the admin
    rows are locked)."""
    row = session.get(Account, actor.id, populate_existing=True)
    if row is None or row.role != "admin" or row.state != "active" or (locked is not None and row.id not in locked):
        raise NotAdmin(NOT_ADMIN)
    return row


def _target(session: Session, account_id, *, lock: bool = False) -> Account:
    q = select(Account).where(Account.id == _uuid(account_id)).execution_options(populate_existing=True)
    if lock:
        q = q.with_for_update()
    acct = session.scalar(q)
    if acct is None:
        raise NotFound("no such account")
    return acct


def _lock_admins(session: Session) -> set[uuid.UUID]:
    """Lock the active admin rows (`SELECT ... FOR UPDATE`) until the transaction ends: their ids. A transaction that
    waited on another's lock reads the rows as that one left them."""
    return set(session.scalars(select(Account.id).where(Account.role == "admin", Account.state == "active")
                               .order_by(Account.id).with_for_update()))


def _keep_one_admin(session: Session, actor: Account, target: Account, what: str) -> Account:
    """Lock the admin rows; AdminError when `target` is the last active admin, or is the actor itself (`what`: the
    verb for that message, or None when acting on oneself is allowed). Returns the actor, checked under the lock."""
    admins = _lock_admins(session)
    if target.id in admins and not admins - {target.id}:
        session.rollback()
        raise AdminError(LAST_ADMIN)
    try:
        me = _actor(session, actor, locked=admins)
    except NotAdmin:
        session.rollback()
        raise
    if what and target.id == me.id:
        session.rollback()
        raise AdminError(SELF.format(what=what))
    return me


def _end_access(session: Session, acct: Account, by: str) -> dict:
    """End every session and token of `acct`: the counts."""
    n_sessions = sessions.revoke_all(session, acct.id)
    n_pats = pat.revoke_all(session, acct.id, by=by)
    from dockitchen.server.oauth.server import revoke_account_tokens
    n_oauth = revoke_account_tokens(session, acct.id, tokens.now())
    session.commit()
    return {"sessions": n_sessions, "pats": n_pats, "oauth": n_oauth}


# ---- operations

def approve(session: Session, actor: Account, account_id, user_id: str | None = None) -> Account:
    """A pending request becomes an active `user`, approved by the actor. `user_id`, when given, renames it first."""
    me = _actor(session, actor)
    acct = _target(session, account_id, lock=True)
    if acct.state != "pending":
        session.rollback()
        raise AdminError("only a pending request can be approved")
    if user_id is not None and user_id != acct.user_id:
        if not isinstance(user_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", user_id):
            session.rollback()
            raise ValueError("a user id is lowercase letters, digits, '.', '_' and '-'")
        if session.scalar(select(Account.id).where(Account.user_id == user_id)) is not None:
            session.rollback()
            raise AdminError(f"the user id {user_id!r} is taken")
        acct.user_id = user_id
    acct.state, acct.role, acct.approved_by, acct.requested_at = "active", "user", me.user_id, None
    session.commit()
    _audit(session, "account_approved", me, acct)
    return acct


def decline(session: Session, actor: Account, account_id) -> None:
    """Delete a pending request (recorded first, so the row names it)."""
    me = _actor(session, actor)
    acct = _target(session, account_id, lock=True)
    if acct.state != "pending":
        session.rollback()
        raise AdminError("only a pending request can be declined")
    _audit(session, "account_declined", me, acct)
    session.execute(sql_delete(Account).where(Account.id == acct.id))
    session.commit()


def disable(session: Session, actor: Account, account_id) -> None:
    """The account can no longer sign in or use a token: its sessions, PATs and OAuth tokens are revoked."""
    acct = _target(session, account_id)
    me = _keep_one_admin(session, actor, acct, "disable")
    acct = _target(session, account_id)
    if acct.state == "pending":
        session.rollback()
        raise AdminError("a pending request is declined, not disabled")
    acct.state = "disabled"
    session.commit()
    ended = _end_access(session, acct, me.user_id)
    _audit(session, "account_disabled", me, acct, **ended)


def enable(session: Session, actor: Account, account_id) -> None:
    me = _actor(session, actor)
    acct = _target(session, account_id, lock=True)
    if acct.state != "disabled":
        session.rollback()
        raise AdminError("only a disabled account can be enabled")
    acct.state = "active"
    session.commit()
    _audit(session, "account_enabled", me, acct)


def delete(session: Session, actor: Account, account_id) -> None:
    """Remove the account. Recorded first; sessions and tokens go by cascade; audit rows and jobs keep its user id."""
    acct = _target(session, account_id)
    me = _keep_one_admin(session, actor, acct, "delete")
    _audit(session, "account_deleted", me, acct, method=acct.method, role=acct.role, state=acct.state)
    session.execute(sql_delete(Account).where(Account.id == acct.id))
    session.commit()


def _temporary_password(email: str) -> str:
    while True:
        candidate = secrets.token_urlsafe(12)
        if passwords.problem(candidate, email) is None:
            return candidate


def reset_password(session: Session, actor: Account, account_id) -> str:
    """A temporary password for an account that signs in with one: returned this once, never stored, logged or
    audited. It signs in only to the forced change. The account's sessions end."""
    me = _actor(session, actor)
    acct = _target(session, account_id, lock=True)
    if acct.method not in ("password", "local"):
        session.rollback()
        raise AdminError("this account signs in with Google: it has no password to reset")
    temp = _temporary_password(acct.email)
    acct.password_hash = passwords.hash_password(temp)
    acct.must_change_password = True
    session.commit()
    sessions.revoke_all(session, acct.id)
    _audit(session, "password_reset", me, acct)
    return temp


def reset_totp(session: Session, actor: Account, account_id) -> None:
    """Clear another account's lost authenticator. An account that must have one enrols again at its next password
    sign-in. Its sessions, personal access tokens and OAuth tokens end, as when a person replaces their own app (the
    clients on a lost phone go with it). An admin's own app is replaced in Settings, with a current code: refused
    here, like disabling or deleting oneself."""
    me = _actor(session, actor)
    acct = _target(session, account_id, lock=True)
    if acct.id == me.id:
        session.rollback()
        raise AdminError(SELF.format(what="reset the authenticator of") + ", or replace it in Settings")
    if not acct.totp_secret:
        session.rollback()
        raise AdminError("this account has no authenticator app")
    acct.totp_secret, acct.totp_last_step = None, None
    session.commit()
    ended = _end_access(session, acct, me.user_id)
    _audit(session, "totp_reset", me, acct, **ended)


def set_role(session: Session, actor: Account, account_id, role: str) -> Account:
    """Make the account `user` or `admin`. A `password` account becomes admin only once it has an authenticator app;
    the last active admin cannot be demoted. Any change ends the target's sessions (B6)."""
    if role not in accounts.ROLES:
        raise ValueError(f"role is one of {', '.join(accounts.ROLES)}")
    acct = _target(session, account_id)
    if role == "user":
        me = _keep_one_admin(session, actor, acct, None)
    else:
        me = _actor(session, actor)
    acct = _target(session, account_id, lock=role != "user")
    if acct.state != "active":
        session.rollback()
        raise AdminError("only an active account's role can change")
    if acct.role == role:
        session.rollback()
        return acct
    if role == "admin" and acct.method == "password" and not acct.totp_secret:
        session.rollback()
        raise AdminError(NEEDS_TOTP)
    acct.role = role
    session.commit()
    n = sessions.revoke_all(session, acct.id)
    _audit(session, "admin_granted" if role == "admin" else "admin_revoked", me, acct, sessions=n)
    return acct


def revoke_tokens(session: Session, actor: Account, account_id) -> int:
    """Revoke the account's personal access tokens and OAuth tokens: how many."""
    me = _actor(session, actor)
    acct = _target(session, account_id)
    n_pats = pat.revoke_all(session, acct.id, by=me.user_id)
    from dockitchen.server.oauth.server import revoke_account_tokens
    n_oauth = revoke_account_tokens(session, acct.id, tokens.now())
    session.commit()
    _audit(session, "tokens_revoked", me, acct, pats=n_pats, oauth=n_oauth)
    return n_pats + n_oauth


def add_password_account(session: Session, actor: Account, cfg, email: str, name: str, password: str,
                         user_id: str | None = None) -> Account:
    """An active `password` user, approved by the actor. A company email (`signin.google_domain`) is refused, as
    joining refuses it: those people sign in with Google, and a password would be a second way in that skips
    Google's own checks. Only `serve admin add`, on the host, makes one. ValueError for a bad field or password, a
    taken email (AdminError for a taken user id)."""
    me = _actor(session, actor)
    if not isinstance(email, str) or not isinstance(name, str) or not isinstance(password, str):
        raise ValueError("send email, name and password")
    if join.company_email(email, cfg):
        raise ValueError("people at your company sign in with Google: they need no password account")
    try:
        acct = accounts.create(session, email, name, "password", "user", password=password, approved_by=me.user_id,
                               user_id=user_id or None)
    except accounts.IdTaken as e:
        raise AdminError(str(e)) from None
    _audit(session, "account_created", me, acct, method="password")
    return acct


AGENT_ROWS = {"publish": "publish_live_by_agent", "unpublish": "unpublish_live_by_agent"}


def audit_rows(session: Session, *, action: str | None = None, user: str | None = None, before: int | None = None,
               limit: int = 50) -> list[dict]:
    """The audit log, newest first: at most `AUDIT_MAX` rows, each older than row `before` when given. `user` matches
    the row's own account or its `target`. `action` matches exactly, except that `publish` and `unpublish` take the
    agents' live rows too (`AGENT_ROWS`)."""
    limit = max(1, min(int(limit), AUDIT_MAX))
    q = select(AuditRecord)
    if action:
        also = AGENT_ROWS.get(action)       # `publish` shows an agent's live publish too; `unpublish` its takedown
        q = q.where(AuditRecord.action.in_((action, also)) if also else AuditRecord.action == action)
    if user:
        q = q.where(or_(AuditRecord.user_id == user, AuditRecord.fields["target"].astext == user))
    if before is not None:
        q = q.where(AuditRecord.id < int(before))
    q = q.order_by(AuditRecord.id.desc()).limit(limit)
    return [{"id": r.id, "at": _iso(r.at), "action": r.action, "user_id": r.user_id, "fields": r.fields}
            for r in session.scalars(q)]
