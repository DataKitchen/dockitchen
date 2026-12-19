"""Requests to join a team server (Task 28): `POST /signin/join` makes a `password` account in state `pending` (C14),
which an admin approves or refuses later.

The answer never says whether an email or username already has an account. `request` refuses (`Refused`, a 400) only
for what can be judged from the request alone: a name with control characters, an email or username of the wrong
shape, a password the policy refuses, and a company email (`signin.google_domain`: those people sign in with Google).
After that it hashes the password, exactly once, before anything is looked up, and answers `ANSWER` whether it made an
account or found the email or username taken (and then writes nothing). Alerts go out on a thread of their own, so a
slow webhook does not make a new request's answer slower than a taken one's.

Bounds: at `PENDING_CAP` pending requests joining is closed (`CLOSED`), checked under a transaction-scoped advisory
lock so two requests at 19 cannot both get in; the route allows `PER_ADDRESS` requests per client address; housekeeping
deletes requests left unanswered for `STALE_DAYS` (`housekeeping.expire_join_requests`). The password is never stored, logged or
audited, and the reason text is never logged at info level.
"""
from __future__ import annotations

import logging
import re
import threading
import unicodedata

from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from dockitchen.server import accounts, audit, passwords
from dockitchen.server.config import ServerConfig
from dockitchen.server.models import Account

LOG = logging.getLogger("dockitchen.server.join")

PENDING_CAP = 20
STALE_DAYS = 30
REASON_MAX = 500
PER_ADDRESS = (5, 3600)
NAME_MAX = 200
# Fix round 1: sign-in answers a pending account as a wrong password, so the answer says so instead of "try later".
ANSWER = ("Thanks. An admin will look at your request. You can sign in once it is approved; until then, sign-in will "
          "say the email or password is wrong.")
CLOSED = "Requests to join are closed for now. Try again later."
_LOCK_KEY = 0x646B6A6F696E       # "dkjoin": serializes the cap check and the insert
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class Refused(ValueError):
    """The request is refused for a reason that does not depend on who has an account (a 400 with this message)."""


class JoinRequest(BaseModel):
    name: str = Field(max_length=NAME_MAX)
    email: str = Field(max_length=320)
    username: str = Field(max_length=64)
    password: str = Field(max_length=1024)
    reason: str = Field("", max_length=REASON_MAX)


def company_email(email: str, cfg: ServerConfig) -> bool:
    """Is `email` in the configured Google domain (the part after `@`, case-folded)? Those people sign in with
    Google; only `serve admin add` makes a password account for one."""
    domain = (cfg.signin.google_domain or "").strip().casefold()
    return bool(domain) and email.strip().rsplit("@", 1)[-1].casefold() == domain


def _control(s: str) -> bool:
    return any(unicodedata.category(c).startswith("C") for c in s)


def _clean_reason(reason: str) -> str:
    """The reason as one paragraph block: control characters other than line breaks dropped, at most `REASON_MAX`."""
    kept = "".join(c for c in reason.replace("\r\n", "\n") if c == "\n" or not unicodedata.category(c).startswith("C"))
    return kept.strip()[:REASON_MAX]


def pending_count(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Account).where(Account.state == "pending")) or 0


def _alert(cfg: ServerConfig, events: list[tuple[str, str]]) -> None:
    """Send each (event, text) to the config's `notify:` rules, on a daemon thread. Never raises."""
    if not events:
        return
    from dockitchen import notify

    def go() -> None:
        try:
            rules = notify.rules_from(list(cfg.notify))
        except Exception as e:      # noqa: BLE001 - a bad rule must not break a request to join
            LOG.warning("join alerts not sent: %s", type(e).__name__)
            return
        for event, message in events:
            for failure in notify.send_to(rules, event, {"event": event, "text": message}):
                LOG.warning("%s", failure)
    threading.Thread(target=go, name="dk-join-alert", daemon=True).start()


def request(session: Session, body: JoinRequest, cfg: ServerConfig) -> str:
    """Handle one request to join: `ANSWER` or `CLOSED`, or `Refused` (see the module docstring)."""
    name = body.name.strip()
    if not name or _control(body.name):
        raise Refused("the name must not be empty or contain control characters")
    email = body.email.strip().lower()
    if not _EMAIL.fullmatch(email) or _control(email):
        raise Refused("that is not an email address")
    username = body.username.strip().lower()
    if not accounts.USERNAME_RE.fullmatch(username):
        raise Refused("a username is 3 to 32 lowercase letters, digits, '.', '_' and '-', starting with a letter or "
                      "digit")
    if company_email(email, cfg):
        raise Refused("people at your company sign in with Google: use Sign in with Google")
    problem = passwords.problem(body.password, email)
    if problem:
        raise Refused(problem)
    hashed = passwords.hash_password(body.password)        # once, on every path past here: the answers cost the same
    reason = _clean_reason(body.reason)
    session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_KEY})
    count = pending_count(session)
    if count >= PENDING_CAP:
        session.rollback()
        return CLOSED
    taken = session.scalar(select(Account.id).where(or_(Account.email == email, Account.username == username)))
    if taken is not None:
        session.rollback()
        return ANSWER
    try:
        try:
            acct = accounts.create(session, email, name, "password", "user", password=body.password, username=username,
                                   join_reason=reason or None, password_hash=hashed, user_id=username)
        except accounts.IdTaken as e:
            acct = accounts.create(session, email, name, "password", "user", password=body.password, username=username,
                                   join_reason=reason or None, password_hash=hashed, user_id=e.suggestion)
    except (accounts.IdTaken, ValueError):
        session.rollback()          # raced another request for the same email, username or id: same answer
        return ANSWER
    audit.record(session, "join_requested", acct, email=email, username=username)
    events = [("join_request", f"{name} {email} asked to join DocKitchen ({cfg.instance})")]
    if count + 1 >= PENDING_CAP:
        events.append(("join_requests_closed",
                       f"DocKitchen ({cfg.instance}): {PENDING_CAP} requests to join are waiting; new requests are "
                       "refused until an admin answers some"))
    _alert(cfg, events)
    return ANSWER

