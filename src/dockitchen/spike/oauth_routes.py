# Ported from dataops-testgen testgen/api/oauth/routes.py and testgen/api/oauth/metadata.py (Apache-2.0, DataKitchen, Inc.)
"""OAuth endpoints: metadata, register (loopback public clients only), authorize (sign-in, then a consent page with
Allow or Deny under a CSRF token), token, revoke."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import html
import json
import logging
import secrets
import time
from ipaddress import ip_address
from urllib.parse import urlencode, urlparse

from authlib.oauth2.rfc6749 import OAuth2Error, OAuth2Request
from authlib.oauth2.rfc6749.requests import BasicOAuth2Payload
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import select

from dockitchen.spike import config
from dockitchen.spike.auth import AuthError, create_signin_token, decode, SIGNIN_AUD, verify_password
from dockitchen.spike.db import db_session, get_current_session
from dockitchen.spike.models import Account, OAuth2Client, OAuth2ClientAuthMethod
from dockitchen.spike.oauth_server import SpikeAuthorizationServer

LOG = logging.getLogger("dockitchen.spike")
SECRET_KEYS = {"code", "code_verifier", "code_challenge", "refresh_token", "token", "password", "csrf", "state",
               "access_token", "client_secret"}
AUTHORIZE_KEYS = ("response_type", "client_id", "redirect_uri", "scope", "state", "code_challenge",
                  "code_challenge_method", "resource")

metadata_router = APIRouter()
router = APIRouter(prefix="/oauth", dependencies=[Depends(db_session, scope="function")])
_server: SpikeAuthorizationServer | None = None


def init_routes(server: SpikeAuthorizationServer) -> None:
    global _server
    _server = server


def log_request(what: str, data: dict) -> None:
    """Record what a client sent (secrets redacted) in the request log: the spike's evidence."""
    safe = {k: ("<redacted>" if k in SECRET_KEYS else v) for k, v in data.items()}
    line = json.dumps({"t": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "what": what, **safe})
    LOG.info(line)
    config.REQUEST_LOG.parent.mkdir(parents=True, exist_ok=True)
    with config.REQUEST_LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


# --- metadata ---

@metadata_router.get("/.well-known/oauth-authorization-server")
def authorization_server_metadata():
    base = config.BASE_URL
    return JSONResponse({
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "revocation_endpoint": f"{base}/oauth/revoke",
        "registration_endpoint": f"{base}/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "code_challenge_methods_supported": ["S256"],
    })


# --- helpers ---

async def _form_body(request: Request) -> dict:
    return dict(await request.form())


async def _json_body(request: Request) -> dict:
    body = await request.body()
    if not body:
        return {}
    try:
        return json.loads(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid JSON: {exc}") from exc


def _oauth2_request(request: Request, body: dict) -> OAuth2Request:
    headers = {k.title(): v for k, v in request.headers.items()}
    req = OAuth2Request(method=request.method, uri=str(request.url), body=body, headers=headers)
    req.payload = BasicOAuth2Payload(body)
    return req


def _signed_in(request: Request) -> Account | None:
    token = request.cookies.get(config.SIGNIN_COOKIE)
    if not token:
        return None
    try:
        return Account.get(decode(token, SIGNIN_AUD, "signin")["sub"])
    except AuthError:
        return None


def _csrf(request: Request, client_id: str) -> str:
    """Bound to this browser's sign-in cookie and the client: a page from another origin cannot know it."""
    msg = f"consent|{request.cookies.get(config.SIGNIN_COOKIE, '')}|{client_id}".encode()
    return hmac.new(config.token_key(), msg, hashlib.sha256).hexdigest()


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    return origin is None or origin == config.BASE_URL


def _headers() -> dict[str, str]:
    return {"X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
            # No form-action: Chrome applies it to the redirect after the consent post, and that redirect goes to
            # the client's loopback callback, so form-action 'self' silently blocks the sign-in.
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"}


def _hidden(params: dict) -> str:
    return "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(str(v))}">'
                   for k, v in params.items())


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(f"""<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>body{{font-family:system-ui;max-width:28rem;margin:4rem auto}}button{{padding:.5rem 1rem;margin-right:.5rem}}
input[type=text],input[type=password]{{display:block;width:100%;margin:.25rem 0 1rem}}</style></head>
<body><h1>{html.escape(title)}</h1>{body}</body></html>""", status_code=status, headers=_headers())


def _authorize_params(source) -> dict:
    return {k: source.get(k) for k in AUTHORIZE_KEYS if source.get(k) not in (None, "")}


def _check_resource(resource: str | None) -> str | None:
    if resource and resource.rstrip("/") != config.MCP_URL:
        return f"resource must be {config.MCP_URL}"
    return None


# --- authorize ---

@router.get("/authorize")
def authorize_get(request: Request):
    params = _authorize_params(request.query_params)
    log_request("authorize", {**params, "resource_sent": "resource" in params})
    if problem := _check_resource(params.get("resource")):
        return _page("Cannot sign in", f"<p>{html.escape(problem)}</p>", 400)
    try:
        grant = _server.get_consent_grant(_oauth2_request(request, params))
    except OAuth2Error as e:
        return _page("Cannot sign in", f"<p>{html.escape(e.error)}: {html.escape(e.description or '')}</p>", 400)
    user = _signed_in(request)
    if user is None:
        return _page("Sign in to DocKitchen", f"""<form method="post" action="/oauth/signin">{_hidden(params)}
<label>Username<input type="text" name="username" autocomplete="username"></label>
<label>Password<input type="password" name="password" autocomplete="current-password"></label>
<button type="submit" id="signin">Sign in</button></form>""")
    client = grant.client
    name = client.client_metadata.get("client_name") or client.client_id
    registered = dt.datetime.fromtimestamp(client.client_id_issued_at, dt.UTC).strftime("%Y-%m-%d")
    return _page("Allow access?", f"""<p><b>{html.escape(name)}</b>, registered {registered}, wants to use DocKitchen
as <b>{html.escape(user.username)}</b>.</p><form method="post" action="/oauth/consent">{_hidden(params)}
<input type="hidden" name="csrf" value="{_csrf(request, client.client_id)}">
<button type="submit" name="decision" value="allow" id="allow">Allow</button>
<button type="submit" name="decision" value="deny" id="deny">Deny</button></form>""")


@router.post("/signin")
def signin(request: Request, body: dict = Depends(_form_body)):  # noqa: B008
    if not _same_origin(request):
        return _page("Cannot sign in", "<p>bad origin</p>", 403)
    params = _authorize_params(body)
    user = Account.get(body.get("username", ""))
    if not user or not verify_password(body.get("password", ""), user.password):
        log_request("signin_failed", {"username": body.get("username", "")})
        return _page("Sign in to DocKitchen", f"""<p>Wrong username or password.</p>
<form method="post" action="/oauth/signin">{_hidden(params)}
<label>Username<input type="text" name="username"></label><label>Password<input type="password" name="password">
</label><button type="submit" id="signin">Sign in</button></form>""", 401)
    response = RedirectResponse(f"/oauth/authorize?{urlencode(params)}", status_code=303)
    response.set_cookie(config.SIGNIN_COOKIE, create_signin_token(user.username), max_age=config.SIGNIN_EXPIRES_IN,
                        httponly=True, samesite="lax", secure=config.BASE_URL.startswith("https"), path="/oauth")
    return response


@router.post("/consent")
def consent(request: Request, body: dict = Depends(_form_body)):  # noqa: B008
    params = _authorize_params(body)
    user = _signed_in(request)
    if user is None or not _same_origin(request):
        return _page("Cannot sign in", "<p>Sign in again.</p>", 403)
    if not hmac.compare_digest(body.get("csrf", ""), _csrf(request, params.get("client_id", ""))):
        return _page("Cannot sign in", "<p>The form expired. Start the sign-in again.</p>", 403)
    if problem := _check_resource(params.get("resource")):
        return _page("Cannot sign in", f"<p>{html.escape(problem)}</p>", 400)
    req = _oauth2_request(request, params)
    try:
        grant = _server.get_consent_grant(req, end_user=user)
    except OAuth2Error as e:
        return _page("Cannot sign in", f"<p>{html.escape(e.error)}</p>", 400)
    allow = body.get("decision") == "allow"
    log_request("consent", {"client_id": params.get("client_id"), "decision": "allow" if allow else "deny"})
    status, payload, headers = _server.create_authorization_response(req, grant_user=user if allow else None,
                                                                     grant=grant)
    headers = dict(headers)
    if status == 302:
        return RedirectResponse(headers["Location"], status_code=302)
    return JSONResponse(payload, status_code=status, headers=headers)


# --- token, revoke, register ---

@router.post("/token")
def token(request: Request, body: dict = Depends(_form_body)):  # noqa: B008
    log_request("token", {**body, "resource_sent": "resource" in body})
    if problem := _check_resource(body.get("resource")):
        return JSONResponse({"error": "invalid_target", "error_description": problem}, status_code=400)
    status, payload, headers = _server.create_token_response(_oauth2_request(request, body))
    return JSONResponse(payload, status_code=status, headers=dict(headers))


@router.post("/revoke")
def revoke(request: Request, body: dict = Depends(_form_body)):  # noqa: B008
    status, payload, headers = _server.create_endpoint_response("revocation", _oauth2_request(request, body))
    return JSONResponse(payload or {}, status_code=status, headers=dict(headers))


def _loopback_redirect(uri: str) -> bool:
    try:
        p = urlparse(uri)
        host = p.hostname or ""
        loop = host == "localhost" or ip_address(host).is_loopback
    except ValueError:
        return False
    return p.scheme == "http" and loop and not p.username and not p.password


@router.post("/register")
def register(body: dict = Depends(_json_body)):  # noqa: B008
    log_request("register", {"client_name": body.get("client_name"), "redirect_uris": body.get("redirect_uris"),
                             "token_endpoint_auth_method": body.get("token_endpoint_auth_method"),
                             "grant_types": body.get("grant_types"), "scope": body.get("scope")})
    if body.get("token_endpoint_auth_method", "none") != OAuth2ClientAuthMethod.NONE:
        return JSONResponse({"error": "invalid_client_metadata",
                             "error_description": "only public clients (token_endpoint_auth_method none)"}, 400)
    uris = body.get("redirect_uris") or []
    if not uris or not all(isinstance(u, str) and _loopback_redirect(u) for u in uris):
        return JSONResponse({"error": "invalid_redirect_uri",
                             "error_description": "redirect URIs must be http on a loopback address"}, 400)
    client = OAuth2Client(client_id=secrets.token_hex(12), client_secret=None, client_id_issued_at=int(time.time()))
    client.set_client_metadata({
        "client_name": str(body.get("client_name", ""))[:100],
        "grant_types": ["authorization_code", "refresh_token"],
        "redirect_uris": uris,
        "response_types": ["code"],
        "scope": body.get("scope", ""),
        "token_endpoint_auth_method": "none",
    })
    get_current_session().add(client)
    return JSONResponse({"client_id": client.client_id, "client_id_issued_at": client.client_id_issued_at,
                         **client.client_metadata}, status_code=201)


def ensure_account() -> None:
    """The one hard-coded account (spike only)."""
    from dockitchen.spike.auth import hash_password
    session = get_current_session()
    if session.scalars(select(Account).where(Account.username == config.ACCOUNT)).first() is None:
        session.add(Account(username=config.ACCOUNT, password=hash_password(config.PASSWORD)))
