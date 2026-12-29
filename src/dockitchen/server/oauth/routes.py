# Ported from dataops-testgen testgen/api/oauth/routes.py (Apache-2.0, DataKitchen, Inc.)
"""The OAuth endpoints over HTTP: register, authorize (a consent page, then the decision), token and revoke. The
logic is the instance's `AuthorizationServer` (`server.py`); these routes parse, limit and answer.

- `POST /oauth/register` (RFC 7591), a machine path (C4: JSON or form-encoded, no Origin, no CSRF):
  - only public clients (`token_endpoint_auth_method` "none", which must be sent: RFC 7591's default is a secret),
    only the loopback redirect URIs `redirects.is_loopback_redirect` accepts (at most `MAX_REDIRECT_URIS`), only the
    authorization-code and refresh grants;
  - at most `cfg.registration_per_hour` registrations an hour per client address (`gate.client_ip`, so behind the
    trusted proxy the forwarded address, never the proxy's own; requests whose client is unknown share one bucket).
    Not in the spec: kept as defence in depth (decision C29);
  - bounded rows. Claude Code registers a new client every time someone signs in, and anyone may call this, so:
    `MAX_UNUSED_CLIENTS` (500) clients that never got a token (`first_token_at` NULL; a client that once did stays
    used after its tokens are pruned). At that cap, unused clients older than
    `UNUSED_GRACE_S` (an hour: a sign-in takes minutes and a code lives five) are deleted first; if the cap still
    holds, the registration gets 503 rather than evicting a client someone may be signing in with right now.
    `MAX_CLIENTS` (5000) rows in all is a ceiling no real team reaches. Housekeeping deletes unused clients after
    24 hours (`housekeeping.delete_unused_clients`), so a flood clears by itself.
- `GET /oauth/authorize`: no session, a 303 to `/signin?next=<this URL>`; a session, the request is validated and the
  consent page shown (`consent.py`), every time: no code is ever issued without the person's click. A wrong request
  gets an error page, never a redirect.
- `POST /oauth/authorize`: the consent page's `fetch`: a JSON body (the authorize parameters and `decision`, "allow"
  or "deny"), the session, and the CSRF header (`gate.require_csrf`, app-wide; a form post never gets here, C4). The
  answer is JSON naming the redirect, which the page follows.
- `POST /oauth/token` and `POST /oauth/revoke`, machine paths: form-encoded (or JSON), each parameter once.
  `TOKEN_PER_MINUTE` requests a minute per address, shared by both: far above what any client sends, a cap on
  guessing. `resource` is checked against `cfg.mcp_url` by the server, at authorize and at token.

Tokens, codes, verifiers and the CSRF token are never logged.
"""
from __future__ import annotations

import json
import logging
import secrets
import threading
import unicodedata
from urllib.parse import parse_qs, urlsplit

from authlib.oauth2.rfc6749.errors import OAuth2Error
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import delete, func, select
from starlette.concurrency import run_in_threadpool

from dockitchen.server import audit, gate, ratelimit, sessions
from dockitchen.server.config import ServerConfig
from dockitchen.server.models import Account, WebSession
from dockitchen.server.oauth import consent, redirects, tokens
from dockitchen.server.oauth.models import OAuth2Client, OAuth2ClientAuthMethod
from dockitchen.server.oauth.server import AuthorizationServer

LOG = logging.getLogger("dockitchen.server")

AUTHORIZE_KEYS = ("response_type", "client_id", "redirect_uri", "scope", "state", "code_challenge",
                  "code_challenge_method", "resource")
GRANT_TYPES = ("authorization_code", "refresh_token")
LIST_KEYS = ("redirect_uris", "grant_types", "response_types")     # may repeat in a form-encoded registration
MAX_REDIRECT_URIS = 5
MAX_CLIENT_NAME = 200
MAX_UNUSED_CLIENTS = 500
MAX_CLIENTS = 5000
UNUSED_GRACE_S = 3600
TOKEN_PER_MINUTE = 60
NO_STORE = {"cache-control": "no-store"}
STATE_TOO_LONG = f"state is longer than {redirects.MAX_STATE} bytes"


def _error(status: int, error: str, description: str | None = None, headers: dict | None = None) -> JSONResponse:
    body = {"error": error}
    if description:
        body["error_description"] = description
    return JSONResponse(body, status, headers={**NO_STORE, **(headers or {})})


async def _read(request: Request) -> dict | None:
    """The body as a dict: a JSON object, or a form (a key sent more than once becomes a list). None when it is
    neither, or a form carries a file."""
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype == "application/json":
        try:
            data = json.loads(await request.body())
        except ValueError:
            return None
        return data if isinstance(data, dict) else None
    try:
        form = await request.form()
    except Exception:       # noqa: BLE001 - any body starlette cannot read as a form
        return None
    out: dict = {}
    for key in form:
        values = form.getlist(key)
        if not all(isinstance(v, str) for v in values):
            return None
        out[key] = values if len(values) > 1 or key in LIST_KEYS else values[0]
    return out


def _flat(data: dict | None) -> dict[str, str] | None:
    """Every value a string (each parameter once), else None."""
    if data is None or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
        return None
    return data


def _authorize_params(source) -> dict[str, str]:
    return {k: source[k] for k in AUTHORIZE_KEYS if isinstance(source.get(k), str) and source[k] != ""}


def _clean_name(value) -> str | None:
    """The client's display name with control and format characters dropped; None when it is not a string or too
    long. The consent page escapes it as well."""
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > MAX_CLIENT_NAME:
        return None
    return "".join(c for c in value if not unicodedata.category(c).startswith("C")).strip()


def _client_metadata(body: dict) -> tuple[dict | None, JSONResponse | None]:
    """The metadata to store for a registration, or the refusal (RFC 7591 errors)."""
    if body.get("token_endpoint_auth_method") != OAuth2ClientAuthMethod.NONE:
        return None, _error(400, "invalid_client_metadata",
                            "token_endpoint_auth_method must be \"none\": only public clients may register")
    uris = body.get("redirect_uris")       # a list: JSON arrays, and a form's LIST_KEYS (`_read`)
    if (not isinstance(uris, list) or not uris or len(uris) > MAX_REDIRECT_URIS
            or not all(redirects.is_loopback_redirect(u) for u in uris)):
        return None, _error(400, "invalid_redirect_uri",
                            "redirect_uris must be 1 to 5 loopback callbacks: http://127.0.0.1:<port>/..., "
                            "http://localhost:<port>/... or http://[::1]:<port>/...")
    grants = body.get("grant_types", list(GRANT_TYPES))
    responses = body.get("response_types", ["code"])
    if (not isinstance(grants, list) or not grants or not set(grants) <= set(GRANT_TYPES)
            or not isinstance(responses, list) or responses != ["code"]):
        return None, _error(400, "invalid_client_metadata",
                            "grant_types may be authorization_code and refresh_token; response_types only code")
    name = _clean_name(body.get("client_name"))
    scope = body.get("scope", "")
    if name is None or not isinstance(scope, str) or len(scope) > 1000:
        return None, _error(400, "invalid_client_metadata", f"client_name is text of at most {MAX_CLIENT_NAME} "
                            "characters, and scope is text")
    return {"client_name": name, "grant_types": list(GRANT_TYPES), "redirect_uris": list(uris),
            "response_types": ["code"], "scope": scope, "token_endpoint_auth_method": "none"}, None


def _limited(limiter: ratelimit.RateLimiter, key: str, what: str) -> JSONResponse | None:
    if limiter.allow(key):
        return None
    wait = limiter.retry_after(key)
    LOG.warning("%s refused: over %d in %ds from %s", what, limiter.n, int(limiter.per_s), key)
    return _error(429, "invalid_request", f"too many requests: try again in {wait} seconds",
                  {"retry-after": str(wait)})


def mount(app: FastAPI, cfg: ServerConfig, server: AuthorizationServer) -> None:
    """Add the `/oauth` routes. `app.state` holds `cfg`, `keys` and `sessionmaker`; `server` is kept as
    `app.state.oauth` (the MCP verifies its bearer tokens with it, Task 19)."""
    app.state.oauth = server
    registration = ratelimit.RateLimiter(cfg.registration_per_hour, 3600)
    token_calls = ratelimit.RateLimiter(TOKEN_PER_MINUTE, 60)
    app.state.oauth_limits = {"registration": registration, "token": token_calls}
    rows_lock = threading.Lock()        # the row caps are checked and the client added as one step

    def sessionmaker():
        return app.state.sessionmaker()

    # ---- register

    def _store(metadata: dict, key: str) -> JSONResponse:
        unused = OAuth2Client.first_token_at.is_(None)
        now = tokens.now()
        with rows_lock, sessionmaker() as s:
            n_unused = s.scalar(select(func.count()).select_from(OAuth2Client).where(unused))
            if n_unused >= MAX_UNUSED_CLIENTS:
                gone = s.execute(delete(OAuth2Client).where(unused, OAuth2Client.client_id_issued_at
                                                            < now - UNUSED_GRACE_S)).rowcount
                s.commit()
                n_unused -= gone
                LOG.warning("client registration: %d unused clients at the cap, deleted %d over an hour old",
                            n_unused + gone, gone)
            total = s.scalar(select(func.count()).select_from(OAuth2Client))
            if n_unused >= MAX_UNUSED_CLIENTS or total >= MAX_CLIENTS:
                LOG.warning("client registration refused from %s: %d unused clients, %d in all", key, n_unused, total)
                return _error(503, "temporarily_unavailable", "too many clients are registered: try again later",
                              {"retry-after": str(UNUSED_GRACE_S)})
            client = OAuth2Client(client_id=secrets.token_urlsafe(18), client_secret=None, client_id_issued_at=now)
            client.set_client_metadata(metadata)
            s.add(client)
            s.commit()
            LOG.info("registered OAuth client %s (%r) from %s", client.client_id, metadata["client_name"], key)
            return JSONResponse({"client_id": client.client_id, "client_id_issued_at": now, **metadata}, 201,
                                headers=NO_STORE)

    @app.post("/oauth/register")
    async def register(request: Request) -> JSONResponse:
        key = ratelimit.address_key(gate.client_ip(request, cfg))
        if refused := _limited(registration, key, "client registration"):
            return refused
        body = await _read(request)
        if body is None:
            return _error(400, "invalid_client_metadata", "the body must be a JSON object or a form")
        metadata, refusal = _client_metadata(body)
        if refusal is not None:
            return refusal
        return await run_in_threadpool(_store, metadata, key)

    # ---- authorize

    def _duplicated(request: Request) -> bool:
        return any(len(request.query_params.getlist(k)) > 1 for k in AUTHORIZE_KEYS)

    @app.get("/oauth/authorize")
    def authorize_page(request: Request, ws: WebSession = Depends(gate.require_session)):
        nonce = request.state.csp_nonce
        if _duplicated(request):
            return consent.error_page(cfg, "invalid_request", "a parameter is sent more than once", nonce=nonce)
        params = _authorize_params(request.query_params)
        if redirects.state_too_long(params):
            return consent.error_page(cfg, "invalid_request", STATE_TOO_LONG, nonce=nonce)
        with sessionmaker() as s:
            try:
                grant = server.consent_grant(s, params)
            except OAuth2Error as e:
                LOG.info("authorization request refused: %s (client_id=%s)", e.error, params.get("client_id"))
                if e.error == "invalid_client":
                    return consent.error_page(cfg, e.error, None, nonce=nonce, advice=consent.CLIENT_GONE)
                return consent.error_page(cfg, e.error, e.description, nonce=nonce)
            account = s.get(Account, ws.account_id)
            csrf = sessions.csrf_for(request.cookies.get(cfg.session_cookie), app.state.keys.session)
            return consent.page(cfg, client=grant.client, account=account, params=params, csrf=csrf, nonce=nonce)

    async def _decision_body(request: Request) -> dict | None:
        return await _read(request)

    @app.post("/oauth/authorize")
    def authorize_decide(body: dict | None = Depends(_decision_body),
                         ws: WebSession = Depends(gate.require_session)) -> JSONResponse:
        # RequestGate let only a JSON post with Origin through, and require_csrf checked the session's token.
        if body is None or body.get("decision") not in ("allow", "deny"):
            return _error(400, "invalid_request", "decision must be \"allow\" or \"deny\"")
        allow = body["decision"] == "allow"
        params = _authorize_params(body)
        if redirects.state_too_long(params):
            return _error(400, "invalid_request", STATE_TOO_LONG)
        with sessionmaker() as s:
            account = s.get(Account, ws.account_id)
            status, payload, headers = server.authorization_response(s, params, account if allow else None)
            location = dict(headers).get("Location") if status == 302 else None
            if location is None:
                return JSONResponse(payload or {"error": "invalid_request"}, status if status != 302 else 400,
                                    headers=NO_STORE)
            sent = parse_qs(urlsplit(location).query)
            outcome = "code" if "code" in sent else (sent.get("error") or ["unknown"])[0]
            audit.record(s, "oauth_consent", account, client_id=params.get("client_id"),
                         decision="allow" if allow else "deny", outcome=outcome)
            s.commit()
        return JSONResponse({"redirect": location}, headers=NO_STORE)

    # ---- token and revoke

    def _answer(status: int, payload, headers) -> JSONResponse:
        return JSONResponse(payload if payload is not None else {}, status,
                            headers={**{k.lower(): v for k, v in headers}, **NO_STORE})

    async def _machine(request: Request, what: str, respond) -> JSONResponse:
        """The limit first, then the body (each parameter once), then the server's answer on a worker thread."""
        if refused := _limited(token_calls, ratelimit.address_key(gate.client_ip(request, cfg)), what):
            return refused
        form = _flat(await _read(request))
        if form is None:
            return _error(400, "invalid_request", "a form with each parameter once")
        headers = dict(request.headers)

        def work() -> JSONResponse:
            with sessionmaker() as s:
                return _answer(*respond(s, form, headers))
        return await run_in_threadpool(work)

    @app.post("/oauth/token")
    async def token(request: Request) -> JSONResponse:
        return await _machine(request, "token request", server.token_response)

    @app.post("/oauth/revoke")
    async def revoke(request: Request) -> JSONResponse:
        return await _machine(request, "revocation request", server.revocation_response)
