"""`GET /signin` (the page), `POST /signin` (a `fetch` JSON post with the CSRF header, never a form post: C4) and
`POST /signout`.

Sign-in answers the same way, after the same work, whether the email is unknown, the account has no password, or the
password is wrong: one bcrypt verify each (against a dummy hash when there is nothing real to check), one message.
Failures back off per address and per account (`ratelimit.Backoff`): a delay that grows to 5 minutes, never a lockout.
The slot is reserved before bcrypt runs (`Backoff.attempt`), so parallel guesses cannot share one open window.
A success rotates the session id (the old session, if any, is revoked) and only then sets the cookies.

With `signin.google_domain` set (and the Google client in the environment), `GET /signin/google` starts a Google
sign-in and `GET /signin/google/callback` finishes it (`google.py` checks the token). The browser carries `state`,
`nonce`, the PKCE verifier and `next` in a cookie signed under the session key, HttpOnly, scoped to `/signin/google`
and good for 10 minutes; the callback clears it, and a `state` is accepted once (a replayed callback, cookie and all,
is refused). The page's Google link carries the page's `next`, so an OAuth sign-in (`GET /oauth/authorize`
sends the browser to `/signin?next=<that URL>`) returns to the consent page by either method (Task 32). A refused
Google sign-in goes back to `/signin?error=<code>&next=<that path>` (the signed cookie's `next`, `safe_next`
again), so a retry does too. Without Google both routes are 404.

`POST /signin/join` (Task 28, `join.py`) asks to join: a JSON post with the pre-session CSRF token, like `POST /signin`.
404 in single-user mode or with `signin.join` off; 429 past `join.PER_ADDRESS` requests per client address; 400 for a
refusal that does not depend on who exists; otherwise 200 with the same body and headers whether or not an account was
made. `POST /signin` takes an email or a username in its `email` field. A pending account's right password gets the
same 401 as a wrong one, so joining and then signing in reveals nothing either. The backoff keys on the identifier as
typed, so an account's email and username back off separately (about twice the guesses per account; the address
backoff still holds); resolving the account first would cost a read before the backoff and link the two names.

`POST /signin/totp` (Task 29, `totp.py`) is the second step for an admin who signs in with a password on a team server
(`totp.required`), and for any password account that enrolled by choice (`totp.asks`). Such a right password sets
no session: it answers 200 `{"totp": true, "ticket"}`, or, with
no secret yet (the live owner made by `serve admin add`), `{"totp_enroll": true, "ticket", "secret", "uri"}`. Every
refusal before that point (wrong password, pending, disabled) is unchanged, so the code step opens no new probe. The
ticket grants nothing else, expires after 5 minutes, is good only beside the HttpOnly nonce cookie set with it, and
is spent once any code is accepted after it was made; the code step checks it, backs off on its own keys
(`totp_keys`: per address and per account id, apart from the password's), accepts each code once (a conditional
UPDATE of `totp_last_step`) and at enrolment stores the secret sealed, then issues the session as `POST /signin` does.
Google sign-in never asks for a code.

`POST /signin/password` (Task 30, B16 ruling 5) is the forced change after an admin reset a password
(`admin_ops.reset_password`): the account's right (temporary) password sets no session and answers 200
`{"change_password": true, "ticket"}`, again only after every refusal above. The ticket is bound like a code-step
ticket (an HttpOnly nonce cookie scoped to this path, 5 minutes) and to the password hash it was issued for, so it is
spent once the password changes. The route checks the new password against the policy (and refuses the temporary one
again), stores its hash, clears `must_change_password`, records `password_changed` and signs in, or answers the code
step when the account needs one.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import re
import secrets
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, select, update

from dockitchen.server import audit, gate, google, join, passwords, ratelimit, sessions, totp
from dockitchen.server.config import ServerConfig, google_client
from dockitchen.server.models import Account

PAGE = Path(__file__).resolve().parent.parent / "app" / "static" / "signin.html"
WRONG = "the email or password is wrong"
_STATE_MESSAGE = {"disabled": "this account is disabled"}     # pending answers as WRONG (see signin())
_SIGNS_IN = ("password", "local")      # methods that sign in with a password; Google accounts sign in with Google
_NEXT = re.compile(r"/(?![/\\])[\x21-\x7e]*")
_SLOT = re.compile(r"\{\{([a-z_]+)\}\}")     # a placeholder in signin.html
GOOGLE_PATH = "/signin/google"
JOIN_PATH = "/signin/join"
TOTP_PATH = "/signin/totp"
PASSWORD_PATH = "/signin/password"  # noqa: S105 (a file path)
LAUNCH_PATH = "/signin/launch"
LAUNCH_SPENT = ("This link was already used or has expired. Run <code>dockitchen start</code> again to get a new "
                "one.")
LAPTOP_NOTE = ("DocKitchen on this computer signs you in with a link, not a password. Run <code>dockitchen start</code>"
               " in a terminal to get a new link.")
CODE_WRONG = "the code is wrong or has been used: try the next one"
TICKET_GONE = "this sign-in has expired: sign in again"
GOOGLE_CALLBACK = GOOGLE_PATH + "/callback"
GSTATE_S = 600
# What the page says for `/signin?error=<code>` (a Google refusal, or the backoff). Unknown codes say nothing.
_ERRORS = {**{c: google.GoogleRefused(c).args[0] for c in google.CODES},
           "wait": "too many failed sign-ins: try again in a few minutes"}


class TotpCode(BaseModel):
    ticket: str = Field(max_length=2048)
    code: str = Field(max_length=16)
    next: str = Field("/", max_length=2048)


def totp_keys(ip: str | None, account_id) -> tuple[str, str]:
    """The code step's own backoff keys (per address, per account id): apart from the password's, so a stolen password
    gives no head start on codes and a fresh ticket does not reset them."""
    return "totp:" + ratelimit.address_key(ip), f"acct:totp:{account_id}"


def store_code_step(s, acct: Account, step: int, sealed: str | None = None, *, issued: int | None = None) -> bool:
    """Record `step` as the account's last code, and with `sealed`, enrol that secret, in one conditional UPDATE: True
    when this request won. False when another request used this step (or a later one) first, or, at enrolment, the
    account already has a secret: a code is good once, and an enrolment cannot overwrite one. `issued`: the last step
    the ticket was issued at (-1: none), which must still be the account's, so a ticket is spent by any code
    accepted after it was made, this one included."""
    q = update(Account).where(Account.id == acct.id, or_(Account.totp_last_step.is_(None),
                                                         Account.totp_last_step < step))
    if issued is not None:
        q = q.where(Account.totp_last_step.is_(None) if issued < 0 else Account.totp_last_step == issued)
    if sealed is None:
        q = q.where(Account.totp_secret == acct.totp_secret).values(totp_last_step=step)
    else:
        q = q.where(Account.totp_secret.is_(None)).values(totp_last_step=step, totp_secret=sealed)
    won = s.execute(q).rowcount == 1
    s.commit()
    return won


class NewPassword(BaseModel):
    ticket: str = Field(max_length=2048)
    password: str = Field(max_length=1024)
    next: str = Field("/", max_length=2048)


def _password_tag(acct: Account) -> str:
    """Which password hash a change ticket was issued for: the ticket is spent once the hash moves."""
    return hashlib.sha256((acct.password_hash or "").encode()).hexdigest()[:16]


class SignIn(BaseModel):
    # Bounded, so neither a backoff key nor a bcrypt input can be made huge (422 past the bound, for any email).
    email: str = Field(max_length=320)
    password: str = Field(max_length=1024)
    next: str = Field("/", max_length=2048)


def _uuid(value: str):
    try:
        return uuid.UUID(value)
    except (ValueError, TypeError):
        return None


def safe_next(target: str | None) -> str:
    """`target` when it is a path on this server (one leading `/`, not `//` or `/\\`, printable ASCII), else `/`."""
    return target if isinstance(target, str) and _NEXT.fullmatch(target) else "/"


def _cookie(name: str, value: str, max_age: int, *, secure: bool, http_only: bool) -> str:
    parts = [f"{name}={value}", f"Max-Age={max_age}", "Path=/", "SameSite=Lax"]
    if secure:
        parts.append("Secure")
    if http_only:
        parts.append("HttpOnly")
    return "; ".join(parts)


def _secure(request: Request, cfg: ServerConfig) -> bool:
    """Secure on every cookie, except plain http on loopback in single-user mode (C3), where a browser drops it."""
    return not (gate.local_plain(cfg) and request.url.scheme == "http")


def _set_cookies(response, request: Request, cfg: ServerConfig, *, session: str | None, csrf: str,
                 max_age: int = sessions.ABSOLUTE_S) -> None:
    secure = _secure(request, cfg)
    if session is not None:
        response.headers.append("set-cookie", _cookie(cfg.session_cookie, session, max_age, secure=secure,
                                                      http_only=True))
    response.headers.append("set-cookie", _cookie(cfg.csrf_cookie, csrf, max_age, secure=secure, http_only=False))


def _page(cfg: ServerConfig, *, csrf: str, nonce: str, next_path: str, google: bool = False, join: bool = True,
          error: str = "") -> str:
    """The sign-in page. `google`: show "Sign in with Google". `join`: show the "Request access" form (a team server
    with `signin.join` on). `error`: a refusal code from `/signin?error=`, shown as its fixed message."""
    named = cfg.instance != "default"
    values = {
        "csrf": csrf, "nonce": nonce, "next": next_path,
        "instance_title": f" ({cfg.instance})" if named else "",
        "error": _ERRORS.get(error, ""),
    }
    heading = f' <span class="dk-instance">{html.escape(cfg.instance)}</span>' if named else ""
    # The Google link carries the page's `next` (already `safe_next`), so a sign-in that started at
    # `/oauth/authorize` comes back to it from Google's callback as a password sign-in does from `POST /signin`.
    href = GOOGLE_PATH + ("?" + urlencode({"next": next_path}) if next_path != "/" else "")
    button = (f'<p class="dk-alt"><a class="dk-google" href="{html.escape(href, quote=True)}">Sign in with Google</a>'
              '</p>' if google else "")
    # Every value is HTML-escaped; the three HTML parts are built here from escaped values and constants. One pass, so
    # a value holding `{{join}}` (a `next` may) stays text and is never filled in itself.
    fill = {k: html.escape(v, quote=True) for k, v in values.items()}
    fill |= {"instance_heading": heading, "google": button, "join": JOIN_FORM if join else ""}
    out = _SLOT.sub(lambda m: fill.get(m.group(1), m.group(0)), PAGE.read_text(encoding="utf-8"))
    if cfg.laptop:      # nobody signs in with a password here: the owner has none (server/laptop.py)
        out = out.replace('<form id="dk-signin"', f'<p class="dk-laptop">{LAPTOP_NOTE}</p>\n  <form id="dk-signin" hidden',
                          1)
    return out


def _launch_spent_page() -> str:
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><title>Sign in · DocKitchen</title>'
            f'</head><body><main><h1>DocKitchen</h1><p>{LAUNCH_SPENT}</p></main></body></html>')


JOIN_FORM = f"""<details class="dk-alt" id="dk-join-box">
    <summary>Request access</summary>
    <form id="dk-join" method="post" action="{JOIN_PATH}">
      <label>Name <input name="name" autocomplete="name" maxlength="{join.NAME_MAX}" required></label>
      <label>Email <input name="email" type="email" autocomplete="email" maxlength="320" required></label>
      <label>Username <input name="username" autocomplete="username" minlength="3" maxlength="32"
             title="3 to 32 lowercase letters, digits, '.', '_' and '-'" required></label>
      <label>Password <input name="password" type="password" autocomplete="new-password" minlength="8"
             maxlength="128" required></label>
      <label>Why you need access <textarea name="reason" rows="3" maxlength="{join.REASON_MAX}"></textarea></label>
      <button type="submit">Request access</button>
      <p id="dk-join-msg" role="status"></p>
    </form>
  </details>"""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _pack_state(key: bytes, fields: dict) -> str:
    payload = _b64(json.dumps(fields, separators=(",", ":")).encode())
    return f"{payload}.{sessions._mac(key, 'dk-gstate', payload)}"


def _unpack_state(key: bytes, value: str | None, now: float) -> dict | None:
    """The fields of a state cookie this key signed and that has not expired, else None."""
    if not isinstance(value, str) or value.count(".") != 1:
        return None
    payload, sig = value.split(".")
    if not payload.isascii() or not sessions.same(sig, sessions._mac(key, "dk-gstate", payload)):
        return None
    try:
        fields = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError:
        return None
    if not isinstance(fields, dict) or not all(isinstance(fields.get(k), str) and fields.get(k)
                                               for k in ("state", "nonce", "verifier")):
        return None
    exp = fields.get("exp")
    if not isinstance(exp, (int, float)) or isinstance(exp, bool) or now >= exp:
        return None
    return fields


def _gstate_cookie(cfg: ServerConfig, value: str, max_age: int) -> str:
    """The state cookie: Secure when the public URL is https (a team server on loopback may be plain http)."""
    secure = "; Secure" if cfg.public_url.startswith("https://") else ""
    return f"{cfg.google_state_cookie}={value}; Max-Age={max_age}; Path={GOOGLE_PATH}; SameSite=Lax{secure}; HttpOnly"


def _password_cookie(cfg: ServerConfig, value: str, max_age: int) -> str:
    """The nonce cookie a password-change ticket is bound to: HttpOnly, scoped to the change step, Secure on https."""
    secure = "; Secure" if cfg.public_url.startswith("https://") else ""
    return f"{cfg.password_cookie}={value}; Max-Age={max_age}; Path={PASSWORD_PATH}; SameSite=Lax{secure}; HttpOnly"


def _totp_cookie(cfg: ServerConfig, value: str, max_age: int) -> str:
    """The nonce cookie a TOTP ticket is bound to: HttpOnly, scoped to the code step, Secure on https."""
    secure = "; Secure" if cfg.public_url.startswith("https://") else ""
    return f"{cfg.totp_cookie}={value}; Max-Age={max_age}; Path={TOTP_PATH}; SameSite=Lax{secure}; HttpOnly"


class _UsedStates:
    """The `state` values already redeemed and not yet expired (SHA-256, never the value): each is accepted once."""

    def __init__(self, max_keys: int = ratelimit.MAX_KEYS) -> None:
        self._lock = threading.Lock()
        self._used: dict[str, float] = {}
        self.max_keys = max_keys

    def redeem(self, state: str, exp: float, now: float) -> bool:
        h = hashlib.sha256(state.encode()).hexdigest()
        with self._lock:
            if len(self._used) >= self.max_keys:
                for k in [k for k, e in self._used.items() if e <= now]:
                    del self._used[k]
                while len(self._used) >= self.max_keys:     # all live: the ones closest to expiring go first
                    del self._used[min(self._used, key=self._used.get)]
            if h in self._used:
                return False
            self._used[h] = exp
            return True


def mount(app: FastAPI, cfg: ServerConfig) -> None:
    """Add the sign-in and sign-out routes. `app.state` holds `cfg`, `keys`, `sessionmaker` and `backoff`."""
    passwords.dummy_hash()      # made now, so the first unknown-email sign-in costs no more than any other
    client = google_client() if cfg.signin.google_domain else None     # read once, at start (B14)
    google_on = client is not None and not cfg.single_user
    join_on = cfg.signin.join and not cfg.single_user          # requests to join: a team server's only

    @app.get("/signin")
    def signin_page(request: Request, next: str = "/", error: str = "") -> HTMLResponse:
        key = app.state.keys.session
        live = gate.current_session(request) is not None
        token = sessions.csrf_for(request.cookies.get(cfg.session_cookie), key) if live else None
        fresh = token is None
        token = token or sessions.presession_token(key)
        page = _page(cfg, csrf=token, nonce=request.state.csp_nonce, next_path=safe_next(next), google=google_on,
                     join=join_on, error=error)
        response = HTMLResponse(page, headers={"cache-control": "no-store"})
        if fresh:
            _set_cookies(response, request, cfg, session=None, csrf=token)
        return response

    @app.post("/signin")
    def signin(request: Request, body: SignIn) -> JSONResponse:
        # require_csrf (app-wide) has already checked the header against the pre-session or session token.
        backoff: ratelimit.Backoff = app.state.backoff
        ip = gate.client_ip(request, cfg)
        by_address, by_account = ratelimit.address_key(ip), ratelimit.account_key(body.email)
        slot = backoff.attempt(by_address, by_account)      # counted before bcrypt: parallel guesses get one slot
        if slot.wait:
            return JSONResponse({"error": f"too many failed sign-ins: try again in {slot.wait} seconds"}, 429,
                                headers={"retry-after": str(slot.wait), "cache-control": "no-store"})
        with app.state.sessionmaker() as s:
            email = body.email.strip().lower()         # an email or a username, looked up case-folded in either
            acct = s.scalar(select(Account).where(or_(Account.email == email, Account.username == email))) \
                if email else None
            real = acct.password_hash if acct is not None and acct.method in _SIGNS_IN else None
            ok = passwords.verify(body.password, real or passwords.dummy_hash()) and real is not None
            # A pending account (a request to join) answers its right password as a wrong one, and stays counted:
            # else join-then-sign-in would tell whether an email was free (fix round 1 ruling, overriding a 403).
            pending = ok and acct.state == "pending"
            if not ok or pending:                   # the failure is already counted, for both keys
                audit.record(s, "signin_failed", acct, ip=ip, email=email, **({"reason": "pending"} if pending else {}))
                return JSONResponse({"error": WRONG}, 401, headers={"cache-control": "no-store"})
            backoff.ok(by_account)                  # the right password: not a guess, for either key
            backoff.refund(slot, by_address)
            if acct.state != "active":
                audit.record(s, "signin_failed", acct, ip=ip, reason=acct.state)
                return JSONResponse({"error": _STATE_MESSAGE.get(acct.state, "this account cannot sign in")}, 403,
                                    headers={"cache-control": "no-store"})
            if acct.must_change_password:          # an admin reset it: the temporary password only changes it
                return _change_step(acct)
            if totp.asks(acct, cfg):               # the right password alone sets no session (Task 29)
                return _code_step(acct)
            return _finish(request, s, acct, ip, body.next)

    def _change_step(acct: Account) -> JSONResponse:
        """The answer to a right temporary password: a ticket good only for `POST /signin/password`."""
        nonce = secrets.token_urlsafe(32)
        ticket = totp.ticket(app.state.keys.session, f"{acct.id}:{_password_tag(acct)}", "password",
                             bind=totp.bind_hash(nonce))
        response = JSONResponse({"change_password": True, "ticket": ticket}, headers={"cache-control": "no-store"})
        response.headers.append("set-cookie", _password_cookie(cfg, nonce, totp.TICKET_S))
        return response

    @app.post(PASSWORD_PATH)
    def signin_password(request: Request, body: NewPassword) -> JSONResponse:
        # require_csrf (app-wide) has checked the pre-session token, as for POST /signin.
        no_store = {"cache-control": "no-store"}
        fields = totp.read_ticket(app.state.keys.session, body.ticket, "password")
        nonce = request.cookies.get(cfg.password_cookie)
        if fields is None or "bind" not in fields or not nonce \
                or not sessions.same(fields["bind"], totp.bind_hash(nonce)):
            return JSONResponse({"error": TICKET_GONE}, 401, headers=no_store)
        ip = gate.client_ip(request, cfg)
        account_id, _, tag = fields["account"].partition(":")
        with app.state.sessionmaker() as s:
            uid = _uuid(account_id)
            acct = s.get(Account, uid) if uid is not None else None
            if acct is None or acct.state != "active" or acct.method not in _SIGNS_IN \
                    or not acct.must_change_password or not sessions.same(tag, _password_tag(acct)):
                audit.record(s, "signin_failed", acct, ip=ip, reason="password_ticket")
                return JSONResponse({"error": TICKET_GONE}, 401, headers=no_store)
            problem = passwords.problem(body.password, acct.email)
            if problem:
                return JSONResponse({"error": problem}, 400, headers=no_store)
            if passwords.verify(body.password, acct.password_hash):
                return JSONResponse({"error": "choose a new password, not the temporary one"}, 400, headers=no_store)
            old_hash = acct.password_hash
            won = s.execute(update(Account).where(Account.id == acct.id, Account.password_hash == old_hash,
                                                  Account.must_change_password.is_(True))
                            .values(password_hash=passwords.hash_password(body.password),
                                    must_change_password=False)).rowcount == 1
            s.commit()
            if not won:                             # another tab changed it first: this ticket is spent
                return JSONResponse({"error": TICKET_GONE}, 401, headers=no_store)
            s.refresh(acct)
            audit.record(s, "password_changed", acct, ip=ip, target=acct.user_id, via="reset")
            response = _code_step(acct) if totp.asks(acct, cfg) else _finish(request, s, acct, ip, body.next)
            response.headers.append("set-cookie", _password_cookie(cfg, "", 0))
            return response

    def _code_step(acct: Account) -> JSONResponse:
        """The answer to a right password when a code is needed: a ticket that grants nothing but the code step. An
        admin with no secret yet enrols now (the live owner's path): a new secret travels in the ticket and is stored
        only when a code proves the app has it."""
        key = app.state.keys.session
        nonce = secrets.token_urlsafe(32)           # the browser half: an HttpOnly cookie, its hash in the ticket
        bound = {"bind": totp.bind_hash(nonce), "last_step": acct.totp_last_step}
        if acct.totp_secret:
            out = {"totp": True, "ticket": totp.ticket(key, acct.id, "signin", **bound)}
        else:
            secret = totp.new_secret()
            out = {"totp_enroll": True, "ticket": totp.ticket(key, acct.id, "enroll", secret, **bound),
                   "secret": secret, "uri": totp.uri(secret, acct.email, cfg.instance)}
        response = JSONResponse(out, headers={"cache-control": "no-store"})
        response.headers.append("set-cookie", _totp_cookie(cfg, nonce, totp.TICKET_S))
        return response

    def _finish(request: Request, s, acct: Account, ip: str | None, next_path: str, *,
                with_code: bool = False) -> JSONResponse:
        key = app.state.keys.session
        old = request.cookies.get(cfg.session_cookie)
        if old:
            sessions.revoke(s, old, key)        # rotate: the id a browser held before signing in is dead
        cookie, csrf = sessions.issue(s, acct, key)
        audit.record(s, "signin", acct, ip=ip, **({"totp": True} if with_code else {}))
        response = JSONResponse({"ok": True, "next": safe_next(next_path)}, headers={"cache-control": "no-store"})
        _set_cookies(response, request, cfg, session=cookie, csrf=csrf)
        return response

    @app.post(TOTP_PATH)
    def signin_totp(request: Request, body: TotpCode) -> JSONResponse:
        # require_csrf (app-wide) has checked the pre-session token, as for POST /signin.
        no_store = {"cache-control": "no-store"}
        keys = app.state.keys
        fields = totp.read_ticket(keys.session, body.ticket, "signin") \
            or totp.read_ticket(keys.session, body.ticket, "enroll")
        nonce = request.cookies.get(cfg.totp_cookie)
        if fields is None or "bind" not in fields or not nonce \
                or not sessions.same(fields["bind"], totp.bind_hash(nonce)):     # a ticket only beside its cookie
            return JSONResponse({"error": TICKET_GONE}, 401, headers=no_store)
        backoff: ratelimit.Backoff = app.state.backoff
        ip = gate.client_ip(request, cfg)
        by_address, by_account = totp_keys(ip, fields["account"])
        slot = backoff.attempt(by_address, by_account)
        if slot.wait:
            return JSONResponse({"error": f"too many wrong codes: try again in {slot.wait} seconds"}, 429,
                                headers={"retry-after": str(slot.wait), **no_store})
        enrolling = fields["purpose"] == "enroll"
        with app.state.sessionmaker() as s:
            account_id = _uuid(fields["account"])
            acct = s.get(Account, account_id) if account_id is not None else None
            # Still active and still asked; at enrolment still a must-have admin without a secret, else still
            # enrolled; and no code accepted since the ticket was made. Otherwise the ticket is spent.
            last = -1 if acct is None or acct.totp_last_step is None else acct.totp_last_step
            if acct is None or acct.state != "active" or last != fields["step"] \
                    or not (totp.required(acct, cfg) and not acct.totp_secret if enrolling
                            else totp.asks(acct, cfg) and acct.totp_secret):
                audit.record(s, "signin_failed", acct, ip=ip, reason="totp_ticket")
                return JSONResponse({"error": TICKET_GONE}, 401, headers=no_store)
            secret = fields.get("secret") if enrolling else totp.unseal(keys.token, acct.id, acct.totp_secret)
            if not secret:
                audit.record(s, "signin_failed", acct, ip=ip, reason="totp_secret")
                return JSONResponse({"error": TICKET_GONE}, 401, headers=no_store)
            step = totp.verify(secret, body.code, int(time.time()), acct.totp_last_step)
            sealed = totp.seal(keys.token, acct.id, secret) if enrolling else None
            if step is None or not store_code_step(s, acct, step, sealed, issued=fields["step"]):
                audit.record(s, "signin_failed", acct, ip=ip, reason="totp")
                return JSONResponse({"error": CODE_WRONG}, 401, headers=no_store)
            backoff.ok(by_account)
            backoff.refund(slot, by_address)
            if enrolling:
                audit.record(s, "totp_enrolled", acct, ip=ip, via="signin")
            response = _finish(request, s, acct, ip, body.next, with_code=True)
            response.headers.append("set-cookie", _totp_cookie(cfg, "", 0))
            return response

    join_limit = ratelimit.RateLimiter(*join.PER_ADDRESS)
    app.state.join_limit = join_limit

    @app.post(JOIN_PATH)
    def join_request(request: Request, body: join.JoinRequest) -> JSONResponse:
        # require_csrf (app-wide) has already checked the pre-session (or session) token.
        if not join_on:
            raise HTTPException(404, "Not Found")
        key = ratelimit.address_key(gate.client_ip(request, cfg))
        if not join_limit.allow(key):
            wait = join_limit.retry_after(key) or join.PER_ADDRESS[1]
            return JSONResponse({"error": "too many requests to join from this address: try again later"}, 429,
                                headers={"retry-after": str(wait), "cache-control": "no-store"})
        with app.state.sessionmaker() as s:
            try:
                message = join.request(s, body, cfg)
            except join.Refused as e:
                return JSONResponse({"error": str(e)}, 400, headers={"cache-control": "no-store"})
        return JSONResponse({"message": message}, headers={"cache-control": "no-store"})

    used_states = _UsedStates()
    redirect_uri = cfg.public_url.rstrip("/") + GOOGLE_CALLBACK

    def _not_configured() -> None:
        if not google_on:
            raise HTTPException(404, "Not Found")

    @app.get(GOOGLE_PATH)
    def google_start(next: str = "/") -> RedirectResponse:
        _not_configured()
        endpoints: google.Endpoints = app.state.google_endpoints
        state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        challenge = _b64(hashlib.sha256(verifier.encode("ascii")).digest())
        query = urlencode({
            "client_id": client[0], "redirect_uri": redirect_uri, "response_type": "code",
            "scope": "openid email profile", "state": state, "nonce": nonce, "code_challenge": challenge,
            "code_challenge_method": "S256", "hd": cfg.signin.google_domain, "prompt": "select_account",
        })
        value = _pack_state(app.state.keys.session, {"state": state, "nonce": nonce, "verifier": verifier,
                                                     "next": safe_next(next), "exp": int(time.time()) + GSTATE_S})
        response = RedirectResponse(f"{endpoints.authorize}?{query}", 303, headers={"cache-control": "no-store"})
        response.headers.append("set-cookie", _gstate_cookie(cfg, value, GSTATE_S))
        return response

    @app.get(GOOGLE_CALLBACK)
    def google_callback(request: Request, code: str = "", state: str = "") -> RedirectResponse:
        _not_configured()
        backoff: ratelimit.Backoff = app.state.backoff
        ip = gate.client_ip(request, cfg)
        by_address = ratelimit.address_key(ip)
        key = app.state.keys.session

        def answer(location: str) -> RedirectResponse:
            response = RedirectResponse(location, 303, headers={"cache-control": "no-store"})
            response.headers.append("set-cookie", _gstate_cookie(cfg, "", 0))       # the state is used up either way
            return response

        def refused(code: str, fields: dict | None) -> RedirectResponse:
            # Back to the sign-in page with the refusal, keeping `next` so a retry (password or Google) still ends
            # where it started (the consent page of an OAuth sign-in). Only a `next` from a cookie whose signature
            # verified, checked again by `safe_next`; anything else, and `/`, is left out.
            nxt = safe_next(fields.get("next")) if fields else "/"
            query = {"error": code, **({"next": nxt} if nxt != "/" else {})}
            return answer("/signin?" + urlencode(query))

        slot = backoff.attempt(by_address)
        if slot.wait:
            with app.state.sessionmaker() as s:
                audit.record(s, "signin_failed", None, ip=ip, method="google", reason="wait")
            return refused("wait", _unpack_state(key, request.cookies.get(cfg.google_state_cookie), time.time()))
        acct = identity = fields = None
        with app.state.sessionmaker() as s:
            try:
                now = time.time()
                fields = _unpack_state(key, request.cookies.get(cfg.google_state_cookie), now)
                if fields is None or not sessions.same(state, fields["state"]) \
                        or not used_states.redeem(fields["state"], fields["exp"], now):
                    raise google.GoogleRefused("state")
                if not code or len(code) > 2048:
                    raise google.GoogleRefused("token")
                endpoints: google.Endpoints = app.state.google_endpoints
                id_token = google.exchange_code(endpoints, code, fields["verifier"], redirect_uri, client)
                identity = google.verify_id_token(
                    id_token, client[0], cfg.signin.google_domain, jwks=google.jwks_for(endpoints.jwks, id_token),
                    issuers=endpoints.issuers, nonce=fields["nonce"])
                acct = google.sign_in(s, identity, cfg)
            except google.GoogleRefused as e:
                s.rollback()
                if e.code == "inactive" and identity is not None:      # name the account that was refused
                    acct = s.scalar(select(Account).where(Account.email == identity.email))
                audit.record(s, "signin_failed", acct, ip=ip, method="google", reason=e.code)
                return refused(e.code, fields)
            backoff.refund(slot, by_address)
            old = request.cookies.get(cfg.session_cookie)
            if old:
                sessions.revoke(s, old, key)        # rotate, as POST /signin does
            cookie, csrf = sessions.issue(s, acct, key)
            audit.record(s, "signin", acct, ip=ip, method="google")
        response = answer(safe_next(fields.get("next")))
        _set_cookies(response, request, cfg, session=cookie, csrf=csrf)
        return response

    if cfg.laptop:
        @app.get(LAUNCH_PATH, response_model=None)
        def signin_launch(request: Request, t: str = "") -> HTMLResponse | RedirectResponse:
            """The one-time link `dockitchen start` prints (laptop mode only; elsewhere this path is a 404). The token
            stays out of the access log (`install_access_log_filter` drops every query string)."""
            from dockitchen.server import laptop
            ip = gate.client_ip(request, cfg)
            with app.state.sessionmaker() as s:
                acct = laptop.owner(s)
                if acct is None or not laptop.redeem_launch_token(cfg.state_dir, t, time.time()):
                    # Any web page can send this GET to loopback: at most one row a minute per address, so it cannot
                    # grow the audit table. No backoff: a 256-bit token is not guessed, and a lockout would let that
                    # page keep the owner out.
                    if not audit._throttled((ip or "?", "launch_failed", None), time.monotonic()):
                        audit.record(s, "signin_failed", None, ip=ip, method="launch")
                    return HTMLResponse(_launch_spent_page(), 403, headers={"cache-control": "no-store"})
                # No TOTP step (`totp.asks`): the link is proof of the terminal on this computer, which is the
                # factor a loopback owner has; the owner has no password to pair a code with.
                key = app.state.keys.session
                old = request.cookies.get(cfg.session_cookie)
                if old:
                    sessions.revoke(s, old, key)
                cookie, csrf = sessions.issue(s, acct, key)
                audit.record(s, "signin", acct, ip=ip, method="launch")
            response = RedirectResponse("/", 303, headers={"cache-control": "no-store", "referrer-policy": "no-referrer"})
            _set_cookies(response, request, cfg, session=cookie, csrf=csrf)
            return response

    @app.post("/signout")
    def signout(request: Request, ws=Depends(gate.require_session)) -> JSONResponse:
        key = app.state.keys.session
        with app.state.sessionmaker() as s:
            sessions.revoke(s, request.cookies.get(cfg.session_cookie), key)
            audit.record(s, "signout", ws.account, ip=gate.client_ip(request, cfg))
        response = JSONResponse({"ok": True, "next": "/signin"}, headers={"cache-control": "no-store"})
        _set_cookies(response, request, cfg, session="", csrf="", max_age=0)
        return response
