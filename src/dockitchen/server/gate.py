"""The server's front door, after the body limit and the security headers: `HostGate` (the Host must be this
instance's), `HttpsOnly` (the trusted proxy's forwarded headers, and the HTTPS-only rule) and `RequestGate` (the 2.5
refusals: OPTIONS, cross-site requests, a foreign Origin, and a change without Origin or JSON). Then the FastAPI
dependencies every route runs through: `require_session`, `require_csrf` (on every route, set app-wide) and
`require_role`.

HttpsOnly decides whether a request came over https; the HSTS header itself is written by
`middleware.SecurityHeaders`, which reads the decision from `scope["state"]["hsts"]`.

`MACHINE_PATHS` are called by Claude Code, not a browser: form-encoded, with no Origin and no CSRF header. They skip
the Origin, CSRF and form-content-type checks and nothing else (C4); PKCE, the one-time code, the client checks and the
rate limits protect them. They are matched exactly.

`/mcp` (and below it) is called by Claude Code with a bearer token, never a cookie, and sends no Origin: it skips the
Origin-required and JSON-only rules (the MCP transport checks its own content types, Task 19) but a foreign Origin or a
cross-site `Sec-Fetch-Site` is still refused. With no cookie there is nothing for a CSRF token to protect.
"""
from __future__ import annotations

import ipaddress
import json
import re
from urllib.parse import quote, urlsplit

from fastapi import Depends, HTTPException, Request
from starlette.types import ASGIApp, Receive, Scope, Send

from dockitchen.server import audit, sessions
from dockitchen.server.config import ServerConfig, is_loopback
from dockitchen.server.models import WebSession

MACHINE_PATHS = ("/oauth/register", "/oauth/token", "/oauth/revoke")
PRESESSION_PATHS = ("/signin", "/signin/join", "/signin/totp", "/signin/password")   # the writes a browser makes before it has a session (double submit)
CSRF_HEADER = "X-DocKitchen-CSRF"
SAFE = ("GET", "HEAD")
ONCE = (b"origin", b"sec-fetch-site", b"content-type", b"content-length", b"x-dockitchen-csrf")
_ROLE_RANK = {"user": 0, "admin": 1}

_IP = ipaddress.IPv4Address | ipaddress.IPv6Address
_NO_HEADER = object()     # no X-Forwarded-For: the client is the proxy's peer address
_UNKNOWN = object()       # X-Forwarded-For had no valid untrusted address right of garbage


def _ip(value: str) -> _IP | None:
    try:
        return ipaddress.ip_address(value.strip().strip("[]"))
    except ValueError:
        return None


def trusted_proxies(cfg: ServerConfig) -> frozenset[_IP]:
    """The proxy addresses whose X-Forwarded-* headers count: `trusted_proxies`, plus the older one-value
    `trusted_proxy` (comma-separated allowed). Raises ValueError on an entry that is not an IP address."""
    raw = [*cfg.trusted_proxies, *(s for s in (cfg.trusted_proxy or "").split(",") if s.strip())]
    out = set()
    for entry in raw:
        ip = _ip(entry)
        if ip is None:
            raise ValueError(f"trusted proxy {entry!r} is not an IP address")
        out.add(ip)
    return frozenset(out)


def local_plain(cfg: ServerConfig) -> bool:
    """Single-user on a loopback host with no proxy: the one setup served over plain http (C3)."""
    return cfg.single_user and is_loopback(cfg.host) and not trusted_proxies(cfg)


def allowed_origins(cfg: ServerConfig) -> frozenset[str]:
    """The Origin values a browser on this instance's own pages sends: the public URL's scheme, host and port (the
    port left out when it is the scheme's default), and in single-user loopback mode `http://127.0.0.1:<port>` and
    `http://localhost:<port>`."""
    out: set[str] = set()
    if cfg.public_url:
        u = urlsplit(cfg.public_url)
        host = (u.hostname or "").lower()
        if host and u.scheme in ("http", "https"):
            host = f"[{host}]" if ":" in host else host
            default = 443 if u.scheme == "https" else 80
            port = u.port or default
            out.add(f"{u.scheme}://{host}:{port}")
            if port == default:
                out.add(f"{u.scheme}://{host}")
    if local_plain(cfg):
        out |= {f"http://127.0.0.1:{cfg.port}", f"http://localhost:{cfg.port}"}
    return frozenset(out)


def allowed_hosts(cfg: ServerConfig) -> frozenset[str]:
    """The Host values this instance answers: its public URL's host and port (bare too when the port is the
    scheme's default), and in single-user loopback mode `127.0.0.1:<port>` and `localhost:<port>`."""
    out: set[str] = set()
    if cfg.public_url:
        u = urlsplit(cfg.public_url)
        host = (u.hostname or "").lower()
        if host:
            host = f"[{host}]" if ":" in host else host
            default = 443 if u.scheme == "https" else 80
            port = u.port or default
            out.add(f"{host}:{port}")
            if port == default:
                out.add(host)
    if local_plain(cfg):
        out |= {f"127.0.0.1:{cfg.port}", f"localhost:{cfg.port}"}
    return frozenset(out)


async def _denied(scope: Scope, reason: str) -> None:
    """The audit row for a request the gate refused (C23): the app's own session factory, the client's address, the
    method and path. Throttled per address and reason (`audit.record_denied`); never raises."""
    app = scope.get("app")
    maker = getattr(getattr(app, "state", None), "sessionmaker", None)
    client = scope.get("client")
    try:
        from starlette.concurrency import run_in_threadpool
        await run_in_threadpool(lambda: audit.record_denied(
            maker, None, reason=reason, who=(client[0] if client else "unknown"), method=scope.get("method"),
            path=scope.get("path", "")[:200]))
    except Exception:       # noqa: BLE001
        pass


async def _refuse(scope: Scope, send: Send, status: int, message: str, extra: list | None = None) -> None:
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    body = json.dumps({"error": message}).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
               (b"cache-control", b"no-store"), *(extra or [])]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def _header_values(scope: Scope, name: bytes) -> list[str]:
    return [v.decode("latin-1") for k, v in scope.get("headers", []) if k.lower() == name]


def _canon_host(value: str) -> str:
    """Lowercase, and one trailing dot of a fully qualified name dropped (`h.` and `h.:443` are `h`, `h:443`)."""
    host = value.strip().lower()
    m = re.fullmatch(r"(\[[^\]]*\]|[^:\[\]]*)(:\d*)?", host)
    if not m:
        return host
    name, port = m.group(1), m.group(2) or ""
    if name.endswith(".") and not name.endswith(".."):
        name = name[:-1]
    return name + port


class HostGate:
    """421 to any Host but this instance's (DNS rebinding); 400 when Host is sent more than once or the request target
    is not a path."""

    def __init__(self, app: ASGIApp, allowed) -> None:
        self.app = app
        self.allowed = frozenset(h.lower() for h in allowed)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        hosts = _header_values(scope, b"host")
        if len(hosts) > 1:
            await _refuse(scope, send, 400, "the Host header is sent more than once")
            return
        if not scope.get("path", "/").startswith("/"):      # an absolute-form target (`GET http://other/x`): uvicorn
            await _refuse(scope, send, 400, "the request target must be a path")        # hands over the whole URL
            return
        if not hosts or _canon_host(hosts[0]) not in self.allowed:
            await _refuse(scope, send, 421, "this server answers only at its own address")
            return
        await self.app(scope, receive, send)


class HttpsOnly:
    """The HTTPS-only rule.

    X-Forwarded-Proto and X-Forwarded-For count only when the request comes straight from a trusted proxy: then the
    scheme is the forwarded one and the client is the rightmost forwarded address that is not a trusted proxy.
    From anywhere else they are ignored. Then:
    - over https, the request goes on and the response carries HSTS;
    - over http, `/mcp` gets 403 and every other path a 308 to the same URL on https;
    - except in single-user loopback mode (`local_plain`) for a request arriving on loopback: plain http is served as
      is, `/mcp` included, with no redirect and no HSTS (C3).
    """

    def __init__(self, app: ASGIApp, *, trusted: frozenset = frozenset(), local_plain: bool = False) -> None:
        self.app = app
        self.trusted = frozenset(trusted)
        self.local_plain = local_plain

    def _forwarded_client(self, scope: Scope):
        """The client a trusted proxy forwarded: walk X-Forwarded-For from the right (the entry the nearest proxy
        added), skip trusted proxies, and take the first valid address that is not one. An unparsable entry ends the
        walk: everything to its left is the client's own claim. Returns the address, `_NO_HEADER` when there is no
        X-Forwarded-For, or `_UNKNOWN` when no valid untrusted address lies right of the garbage (the client is then
        unknown: `request.client` is None, never the proxy's own, loopback, address)."""
        chain = [p.strip() for v in _header_values(scope, b"x-forwarded-for") for p in v.split(",") if p.strip()]
        if not chain:
            return _NO_HEADER
        last_trusted = None
        for entry in reversed(chain):
            ip = _ip(entry)
            if ip is None:
                return _UNKNOWN
            if ip not in self.trusted:
                return str(ip)
            last_trusted = ip
        return str(last_trusted)            # every hop is a trusted proxy: the leftmost one is the client

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        peer = _ip(client[0]) if client else None
        scheme = scope.get("scheme", "http")
        if peer is not None and peer in self.trusted:
            protos = [p.strip().lower() for v in _header_values(scope, b"x-forwarded-proto") for p in v.split(",")]
            if protos and protos[-1] in ("http", "https"):
                scheme = protos[-1]
                if scope["type"] == "websocket":
                    scheme = "wss" if scheme == "https" else "ws"
            forwarded = self._forwarded_client(scope)
            if forwarded is _UNKNOWN:
                client = None
            elif forwarded is not _NO_HEADER:
                client = (forwarded, 0)
            scope = {**scope, "scheme": scheme, "client": client}
        if scheme in ("https", "wss"):
            scope.setdefault("state", {})["hsts"] = True
            await self.app(scope, receive, send)
            return
        if self.local_plain and peer is not None and peer.is_loopback:
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path == "/mcp" or path.startswith("/mcp/"):
            await _refuse(scope, send, 403, "the MCP endpoint is served over https only")
            return
        host = _header_values(scope, b"host")[0].strip()        # HostGate, outside, made sure there is one
        raw = scope.get("raw_path")
        target = raw.split(b"?")[0].decode("latin-1") if raw else quote(path)
        qs = scope.get("query_string", b"")
        location = f"https://{host}{target}" + (f"?{qs.decode('latin-1')}" if qs else "")
        await _refuse(scope, send, 308, "this server is served over https", [(b"location", location.encode())])


def _top_level_link(scope: Scope) -> bool:
    def one(name: bytes) -> str:
        return ((_header_values(scope, name) or [""])[0]).strip().lower()
    return (scope["type"] == "http" and scope.get("method") in SAFE and one(b"sec-fetch-mode") == "navigate"
            and one(b"sec-fetch-dest") == "document")


# The site preview's capability URLs (`preview_cap`, Task 33 fix round 1). A sandboxed preview page has an opaque
# origin, so its own image, stylesheet and script requests arrive cross-site (and, from a module script, with
# `Origin: null`) and without the session cookie. A GET or HEAD under this exact prefix skips the cross-site and Origin
# refusals; the route serves it only for a valid capability and never changes anything. Nothing else is exempt.
PREVIEW_CAP_PREFIX = "/preview/c/"


def _preview_cap_read(scope: Scope) -> bool:
    return (scope["type"] == "http" and scope.get("method") in SAFE
            and scope.get("path", "").startswith(PREVIEW_CAP_PREFIX))


def _bearer_path(path: str) -> bool:
    return path == "/mcp" or path.startswith("/mcp/")


class RequestGate:
    """The 2.5 refusals, kept for every path but the exact `MACHINE_PATHS`, which skip only the Origin and
    form-content-type checks here (and CSRF in `require_csrf`):
    - a security header sent more than once: 400;
    - OPTIONS: 403, so no CORS preflight ever succeeds (and no `Access-Control-*` header is ever sent);
    - `Sec-Fetch-Site` other than `same-origin` or `none`: 403, except a top-level link followed from another site
      (GET or HEAD with `Sec-Fetch-Mode: navigate` and `Sec-Fetch-Dest: document`: Slack, webmail, a sign-in
      provider's redirect). That is safe because a GET changes nothing and the session cookie is SameSite=Lax;
      a cross-site fetch, form post, frame or subresource is still refused;
    - an `Origin` that is not this instance's: 403;
    - the one exception to the two rules above: a GET or HEAD under `PREVIEW_CAP_PREFIX` (the site preview's
      capability URLs, read only, which a sandboxed preview page requests cross-site with `Origin: null`);
    - every method but GET and HEAD: `Origin` present and `Content-Type: application/json`, else 403. A form post
      cannot carry a JSON content type, so no HTML form on another site, or this one, can make a change. `/mcp`
      (bearer only, see the module docstring) skips this rule alone;
    - the same changes may not be chunked (`Transfer-Encoding`): 400, as in 2.5. The browser's `fetch` sends a
      Content-Length, and the body limit is then known before a byte is read.
    """

    def __init__(self, app: ASGIApp, *, origins) -> None:
        self.app = app
        self.origins = frozenset(o.lower() for o in origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        names = [k.lower() for k, _ in scope.get("headers", [])]
        repeated = next((n for n in ONCE if names.count(n) > 1), None)
        if repeated:
            await _refuse(scope, send, 400, f"the {repeated.decode()} header is sent more than once")
            return
        method = scope.get("method", "GET")
        if method == "OPTIONS":
            await _denied(scope, "cross-origin request (OPTIONS)")
            await _refuse(scope, send, 403, "cross-origin requests are refused")
            return
        cap_read = _preview_cap_read(scope)
        site = (_header_values(scope, b"sec-fetch-site") or [None])[0]
        if not cap_read and site is not None and site.strip().lower() not in ("same-origin", "none") and not _top_level_link(scope):
            await _denied(scope, "cross-site request")
            await _refuse(scope, send, 403, "cross-site requests are refused")
            return
        path = scope.get("path", "")
        machine = scope["type"] == "http" and path in MACHINE_PATHS
        bearer = _bearer_path(path)
        origin = (_header_values(scope, b"origin") or [None])[0]
        if not machine and not cap_read and origin is not None and origin.strip().lower() not in self.origins:
            await _denied(scope, "request from another origin")
            await _refuse(scope, send, 403, "requests from another origin are refused")
            return
        if scope["type"] == "websocket" and origin is None:
            await _refuse(scope, send, 403, "a websocket needs the Origin header")
            return
        if scope["type"] == "http" and method not in SAFE and not machine and not bearer:
            if origin is None:
                await _denied(scope, "change without an Origin header")
                await _refuse(scope, send, 403, "a change needs the Origin header")
                return
            ctype = (_header_values(scope, b"content-type") or [""])[0]
            if ctype.split(";")[0].strip().lower() != "application/json":
                await _denied(scope, "change that is not JSON")
                await _refuse(scope, send, 403, "a change needs Content-Type: application/json")
                return
            if _header_values(scope, b"transfer-encoding"):
                await _refuse(scope, send, 400, "a chunked body is refused: send Content-Length")
                return
        await self.app(scope, receive, send)


def client_ip(request: Request, cfg: ServerConfig) -> str | None:
    """The client's address for rate limits: the socket peer, or the address the trusted proxy forwarded (HttpsOnly
    has already put it in `request.client`). None when it is unknown: the caller limits that as one strict bucket
    (`ratelimit.UNKNOWN`). Never a reason to trust a request: a loopback value here may be the proxy's own."""
    client = request.client
    return client.host if client is not None and client.host else None


def current_session(request: Request) -> WebSession | None:
    """The request's live session (loaded once per request), or None. Always None under `/mcp`: the MCP takes a
    bearer token only, so its routes can never be signed in by a cookie (and they skip CSRF)."""
    state = request.state
    if getattr(state, "dk_session_loaded", False):
        return state.dk_session
    if _bearer_path(request.url.path):
        state.dk_session, state.dk_session_loaded = None, True
        return None
    app = request.app
    cookie = request.cookies.get(app.state.cfg.session_cookie)
    ws = None
    if cookie:
        with app.state.sessionmaker() as s:
            ws = sessions.load(s, cookie, app.state.keys.session)
    state.dk_session, state.dk_session_loaded = ws, True
    return ws


def _is_page(request: Request) -> bool:
    path = request.url.path
    return request.method in SAFE and not (path == "/api" or path.startswith("/api/") or _bearer_path(path))


def require_session(request: Request) -> WebSession:
    """A live session, else 401 for the API and any write, and for a page a 303 to `/signin?next=<the page>`."""
    ws = current_session(request)
    if ws is None:
        if _is_page(request):
            target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            raise HTTPException(303, "sign in first", headers={"Location": "/signin?next=" + quote(target, safe=""),
                                                               "Cache-Control": "no-store"})
        raise HTTPException(401, "sign in first")
    request.state.account = ws.account
    return ws


def require_csrf(request: Request) -> None:
    """Every method but GET and HEAD carries `X-DocKitchen-CSRF` equal to the session's token, else 403. With no
    session, only `POST /signin` and `POST /signin/join` may go on (with or without a live session), with the pre-session token `GET /signin` set: the header equals the CSRF
    cookie, and the server signed it (double submit). The exact `MACHINE_PATHS` skip this check (C4), and so does
    `/mcp`, which takes a bearer token and never a cookie. Set on every route app-wide, so no write can forget it."""
    path = request.url.path
    if request.method in SAFE or path in MACHINE_PATHS or _bearer_path(path):
        return
    app = request.app
    cfg, key = app.state.cfg, app.state.keys.session
    given = request.headers.get(CSRF_HEADER)
    live = current_session(request) is not None
    if live and sessions.same(given, sessions.csrf_for(request.cookies.get(cfg.session_cookie), key)):
        return
    # /signin also takes the pre-session token while a session is live: a tab opened before signing in elsewhere.
    if (path in PRESESSION_PATHS and sessions.presession_ok(given, key)
            and sessions.same(given, request.cookies.get(cfg.csrf_cookie))):
        return
    who = current_session(request)
    audit.record_denied(app.state.sessionmaker, who.account if who is not None else None, reason="missing or wrong CSRF token",
                        who=client_ip(request, cfg), method=request.method, path=path[:200])
    raise HTTPException(403, f"a change needs the {CSRF_HEADER} header")


def require_role(role: str, route: str | None = None):
    """A dependency: a live session whose account has `role` or a higher one (admin over user), else 403 and a
    `denied` row. `route`: the route's pattern, so each route's refusal is recorded (throttled per account, reason and
    route: a bounded set, unlike the raw path)."""
    if role not in _ROLE_RANK:
        raise ValueError(f"unknown role {role!r}")

    def check(request: Request, ws: WebSession = Depends(require_session)) -> WebSession:
        if _ROLE_RANK.get(ws.account.role, -1) < _ROLE_RANK[role]:
            audit.record_denied(request.app.state.sessionmaker, ws.account, reason=f"needs the {role} role",
                                method=request.method, path=request.url.path[:200], throttle=route)
            raise HTTPException(403, f"this needs the {role} role")
        return ws
    return check
