"""`GET /signin` (the page), `POST /signin` (a `fetch` JSON post with the CSRF header, never a form post: C4) and
`POST /signout`.

Sign-in answers the same way, after the same work, whether the email is unknown, the account has no password, or the
password is wrong: one bcrypt verify each (against a dummy hash when there is nothing real to check), one message.
Failures back off per address and per account (`ratelimit.Backoff`): a delay that grows to 5 minutes, never a lockout.
The slot is reserved before bcrypt runs (`Backoff.attempt`), so parallel guesses cannot share one open window.
A success rotates the session id (the old session, if any, is revoked) and only then sets the cookies.
"""
from __future__ import annotations

import html
import re
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from dockitchen.server import audit, gate, passwords, ratelimit, sessions
from dockitchen.server.config import ServerConfig
from dockitchen.server.models import Account

PAGE = Path(__file__).resolve().parent.parent / "app" / "static" / "signin.html"
WRONG = "the email or password is wrong"
_STATE_MESSAGE = {"pending": "your request to join is waiting for an admin's approval",
                  "disabled": "this account is disabled"}
_SIGNS_IN = ("password", "local")      # methods that sign in with a password; Google accounts sign in with Google
_NEXT = re.compile(r"/(?![/\\])[\x21-\x7e]*")


class SignIn(BaseModel):
    # Bounded, so neither a backoff key nor a bcrypt input can be made huge (422 past the bound, for any email).
    email: str = Field(max_length=320)
    password: str = Field(max_length=1024)
    next: str = Field("/", max_length=2048)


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


def _page(cfg: ServerConfig, *, csrf: str, nonce: str, next_path: str) -> str:
    named = cfg.instance != "default"
    values = {
        "csrf": csrf, "nonce": nonce, "next": next_path,
        "instance_title": f" ({cfg.instance})" if named else "",
    }
    out = PAGE.read_text(encoding="utf-8")
    for k, v in values.items():
        out = out.replace("{{" + k + "}}", html.escape(v, quote=True))
    heading = f' <span class="dk-instance">{html.escape(cfg.instance)}</span>' if named else ""
    return out.replace("{{instance_heading}}", heading)


def mount(app: FastAPI, cfg: ServerConfig) -> None:
    """Add the sign-in and sign-out routes. `app.state` holds `cfg`, `keys`, `sessionmaker` and `backoff`."""
    passwords.dummy_hash()      # made now, so the first unknown-email sign-in costs no more than any other

    @app.get("/signin")
    def signin_page(request: Request, next: str = "/") -> HTMLResponse:
        key = app.state.keys.session
        live = gate.current_session(request) is not None
        token = sessions.csrf_for(request.cookies.get(cfg.session_cookie), key) if live else None
        fresh = token is None
        token = token or sessions.presession_token(key)
        page = _page(cfg, csrf=token, nonce=request.state.csp_nonce, next_path=safe_next(next))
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
        key = app.state.keys.session
        with app.state.sessionmaker() as s:
            email = body.email.strip().lower()
            acct = s.scalar(select(Account).where(Account.email == email)) if email else None
            real = acct.password_hash if acct is not None and acct.method in _SIGNS_IN else None
            ok = passwords.verify(body.password, real or passwords.dummy_hash()) and real is not None
            if not ok:                              # the failure is already counted, for both keys
                audit.record(s, "signin_failed", acct, ip=ip, email=email)
                return JSONResponse({"error": WRONG}, 401, headers={"cache-control": "no-store"})
            backoff.ok(by_account)                  # the right password: not a guess, for either key
            backoff.refund(slot, by_address)
            if acct.state != "active":
                audit.record(s, "signin_failed", acct, ip=ip, reason=acct.state)
                return JSONResponse({"error": _STATE_MESSAGE.get(acct.state, "this account cannot sign in")}, 403,
                                    headers={"cache-control": "no-store"})
            old = request.cookies.get(cfg.session_cookie)
            if old:
                sessions.revoke(s, old, key)        # rotate: the id a browser held before signing in is dead
            cookie, csrf = sessions.issue(s, acct, key)
            audit.record(s, "signin", acct, ip=ip)
        response = JSONResponse({"ok": True, "next": safe_next(body.next)}, headers={"cache-control": "no-store"})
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
