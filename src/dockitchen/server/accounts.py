"""Accounts: ids, creation, the owner made on first run, and the admins named in the configuration."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dockitchen.server import passwords
from dockitchen.server.models import Account

METHODS = ("google", "password", "local")
ROLES = ("user", "admin")


class IdTaken(Exception):
    """`user_id` belongs to another account; `suggestion` is the first free `<id>-<n>`."""

    def __init__(self, user_id: str, suggestion: str):
        super().__init__(f"the user id {user_id!r} is taken (try {suggestion!r})")
        self.user_id = user_id
        self.suggestion = suggestion


def user_id_for(email: str) -> str:
    """The email's local part, lowercased, anything outside `a-z 0-9 . _ -` replaced by `-`."""
    local = email.strip().split("@", 1)[0].lower()
    return re.sub(r"[^a-z0-9._-]", "-", local) or "user"


def _taken(session: Session, column, value: str) -> bool:
    return session.scalar(select(Account.id).where(column == value)) is not None


def _free_suggestion(session: Session, base: str) -> str:
    n = 2
    while session.scalar(select(Account.id).where(Account.user_id == f"{base}-{n}")) is not None:
        n += 1
    return f"{base}-{n}"


def create(session: Session, email: str, name: str, method: str, role: str, password: str | None = None,
           approved_by: str | None = None, user_id: str | None = None) -> Account:
    """Add an account. It is `active` when someone approved it (`approved_by`) or it is the `local` owner,
    else `pending`. A `password` account needs a password; the `local` owner may have one (it signs in with it).
    Raises ValueError for a bad field or password or a taken email, IdTaken when the id is taken; a create racing
    another past these checks gets the same answer from the database's unique constraints, after a rollback. The
    password is never part of an error message."""
    email = email.strip().lower()
    if "@" not in email or any(unicodedata.category(c).startswith("C") or c.isspace() for c in email):
        raise ValueError("that is not an email address")
    if any(unicodedata.category(c).startswith("C") for c in name):
        raise ValueError("the name must not contain control characters")
    if method not in METHODS or role not in ROLES:
        raise ValueError("unknown method or role")
    if method == "password" and password is None:
        raise ValueError("a password account needs a password")
    if method == "google" and password is not None:
        raise ValueError("a Google account has no password")
    if password is not None:
        reason = passwords.problem(password, email)
        if reason:
            raise ValueError(reason)
    if _taken(session, Account.email, email):
        raise ValueError(f"an account for {email} exists")
    uid = user_id if user_id is not None else user_id_for(email)
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", uid):
        raise ValueError("a user id is lowercase letters, digits, '.', '_' and '-'")
    if _taken(session, Account.user_id, uid):
        raise IdTaken(uid, _free_suggestion(session, uid))
    acct = Account(user_id=uid, email=email, name=name.strip(), method=method, role=role,
                   state="active" if (approved_by or method == "local") else "pending",
                   password_hash=passwords.hash_password(password) if password is not None else None,
                   approved_by=approved_by)
    session.add(acct)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()          # which constraint: ask the database again, now that the other row is in
        if session.scalar(select(Account.id).where(Account.email == email)) is not None:
            raise ValueError(f"an account for {email} exists") from None
        raise IdTaken(uid, _free_suggestion(session, uid)) from None
    return acct


def ensure_owner(session: Session, ask: Callable[[str], str],
                 ask_password: Callable[[str], str] | None = None) -> Account | None:
    """With no account at all, ask for an email and name (and, with `ask_password`, a password, which the policy
    checks) and make a `local` admin. Otherwise None, and nothing asked."""
    if session.scalar(select(func.count()).select_from(Account)):
        return None
    email = ask("Owner email: ").strip()
    name = ask("Owner name: ").strip()
    password = ask_password("Owner password: ") if ask_password is not None else None
    return create(session, email, name, "local", "admin", password=password, approved_by="owner")


def ensure_admins(session: Session, emails: tuple[str, ...]) -> None:
    """Give the admin role to the existing accounts whose email is listed. Never creates one."""
    wanted = {e.strip().lower() for e in emails}
    if not wanted:
        return
    for acct in session.scalars(select(Account).where(Account.email.in_(wanted))):
        if acct.role != "admin":
            acct.role = "admin"
    session.commit()
