"""The signed-in account's own authenticator app (Task 29), for an account that signs in with a password:

    GET  /api/account                 {method, totp, totp_required, can_enrol}
    POST /api/account/totp.start      {code? | password?} -> {secret, uri, ticket}; replacing an enrolled secret needs
                                      `code`, a current code from the app it replaces; a first enrolment needs
                                      `password` again (a borrowed session alone can neither swap nor plant one)
    POST /api/account/totp.confirm    {ticket, code} -> {ok}; stores the secret, sealed, once a code proves the app
                                      has it. A replacement ends the account's other browser sessions and revokes
                                      its personal access tokens and OAuth tokens (Task 30): an app is replaced
                                      when a phone is lost or suspect, and the clients signed in there go with it.

A Google account has no password step, and a single-user server never asks for a code, so both get 403. Wrong codes count against the account's TOTP backoff, the same
key the sign-in code step uses. The secret is in the start answer only (the person types or scans it); no log line or
audit record has it.
"""
from __future__ import annotations

import hashlib
import time

from sqlalchemy import func, or_, update

from dockitchen.app.routes import ApiError, Request, route
from dockitchen.server import audit, db, passwords, pat, sessions, totp
from dockitchen.server.models import Account

_METHODS = ("password", "local")


def _can_enrol(req: Request, acct: Account) -> bool:
    """A password account on a team server. Single-user mode never asks for a code, so it offers no app."""
    return acct.method in _METHODS and not req.server.cfg.single_user


def _account(req: Request) -> Account:
    if req.account is None:
        raise ApiError(403, "an authenticator app belongs to a signed-in server account")
    return req.account


def _fresh(account: Account) -> Account:
    """The account as the database holds it now, in a session of its own."""
    with db.session() as s:
        row = s.get(Account, account.id)
        if row is None:
            raise ApiError(403, "this account is gone")
        s.expunge(row)
        return row


def _state_tag(sealed: str | None) -> str:
    """Which secret the account had when a start was made (none, or a hash of the sealed value), so a confirm cannot
    land on top of a secret set in between."""
    return hashlib.sha256(sealed.encode()).hexdigest()[:16] if sealed else "none"


def _keys(req: Request):
    keys = getattr(req.server, "keys", None)
    if keys is None:
        raise ApiError(503, "this server cannot enrol an authenticator app")
    return keys


def _attempt(req: Request, account: Account) -> tuple:
    backoff = getattr(req.server, "backoff", None)
    key = f"acct:totp:{account.id}"
    if backoff is None:
        return None, key
    slot = backoff.attempt(key)
    if slot.wait:
        raise ApiError(429, f"too many wrong codes: try again in {slot.wait} seconds", retry_after=slot.wait)
    return backoff, key


@route("GET", "/api/account")
def account_info(req: Request):
    acct = _fresh(_account(req))
    return {"method": acct.method, "totp": bool(acct.totp_secret), "totp_required": totp.required(acct, req.server.cfg),
            "can_enrol": _can_enrol(req, acct), "needs_password": not acct.totp_secret and bool(acct.password_hash)}


@route("POST", "/api/account/totp.start")
def totp_start(req: Request):
    acct = _fresh(_account(req))
    if not _can_enrol(req, acct):
        raise ApiError(403, "only an account that signs in with a password on a team server uses an authenticator app")
    keys = _keys(req)
    if acct.totp_secret:
        code = (req.body or {}).get("code")
        if not isinstance(code, str) or not code.strip():
            raise ApiError(400, "enter a code from your current authenticator app to replace it")
        backoff, key = _attempt(req, acct)
        current = totp.unseal(keys.token, acct.id, acct.totp_secret)
        step = totp.verify(current, code, int(time.time()), acct.totp_last_step) if current else None
        with db.session() as s:
            won = step is not None and s.execute(
                update(Account).where(Account.id == acct.id, Account.totp_secret == acct.totp_secret,
                                      or_(Account.totp_last_step.is_(None), Account.totp_last_step < step))
                .values(totp_last_step=step)).rowcount == 1
        if not won:
            raise ApiError(400, "the code is wrong or has been used: try the next one")
        if backoff is not None:
            backoff.ok(key)
    elif acct.password_hash:
        pw = (req.body or {}).get("password")
        if not isinstance(pw, str) or not pw:
            raise ApiError(400, "enter your password to set up an authenticator app")
        backoff, key = _attempt(req, acct)
        if len(pw) > 1024 or not passwords.verify(pw, acct.password_hash):
            raise ApiError(400, "the password is wrong")
        if backoff is not None:
            backoff.ok(key)
    secret = totp.new_secret()
    ticket = totp.ticket(keys.session, f"{acct.id}:{_state_tag(acct.totp_secret)}", "settings", secret)
    return {"secret": secret, "uri": totp.uri(secret, acct.email, req.server.cfg.instance), "ticket": ticket}


@route("POST", "/api/account/totp.confirm")
def totp_confirm(req: Request):
    acct = _fresh(_account(req))
    if not _can_enrol(req, acct):
        raise ApiError(403, "only an account that signs in with a password on a team server uses an authenticator app")
    keys = _keys(req)
    body = req.body or {}
    fields = totp.read_ticket(keys.session, body.get("ticket") or "", "settings")
    if fields is None or fields["account"] != f"{acct.id}:{_state_tag(acct.totp_secret)}" \
            or not fields.get("secret"):
        raise ApiError(400, "this setup has expired: start again")
    backoff, key = _attempt(req, acct)
    secret = fields["secret"]
    step = totp.verify(secret, body.get("code") or "", int(time.time()), None)
    if step is None:
        raise ApiError(400, "the code is wrong: check the app's clock and try the next one")
    same = Account.totp_secret.is_(None) if acct.totp_secret is None else Account.totp_secret == acct.totp_secret
    with db.session() as s:
        # The step never goes back (GREATEST), though the secret changes with it.
        last = func.greatest(func.coalesce(Account.totp_last_step, step), step)
        won = s.execute(update(Account).where(Account.id == acct.id, same)
                        .values(totp_secret=totp.seal(keys.token, acct.id, secret), totp_last_step=last)).rowcount == 1
        if won:
            audit.record(s, "totp_enrolled", acct, via="settings", replaced=acct.totp_secret is not None)
    if won and acct.totp_secret is not None:        # a replaced app may be lost: end the other browsers' sessions
        from dockitchen.server.oauth.server import revoke_account_tokens
        from dockitchen.server.oauth.tokens import now as epoch_now
        with db.session() as s:
            sessions.revoke_all(s, acct.id, keep=getattr(req.session, "id_hash", None))
            n_pats = pat.revoke_all(s, acct.id, by=acct.user_id)
            n_oauth = revoke_account_tokens(s, acct.id, epoch_now())
            s.commit()
            audit.record(s, "tokens_revoked", acct, target=acct.user_id, pats=n_pats, oauth=n_oauth,
                         reason="authenticator replaced")
    if not won:
        raise ApiError(400, "this setup has expired: start again")
    if backoff is not None:
        backoff.ok(key)
    return {"ok": True}
