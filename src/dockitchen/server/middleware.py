# Ported from dataops-testgen testgen/server/middleware.py (Apache-2.0, DataKitchen, Inc.)
"""The server's ASGI middleware: the one home of the request body limit, the security headers and the CSP nonce.

Both are plain ASGI, not BaseHTTPMiddleware, so a streaming response (the MCP's and the live updates' text/event-stream)
passes through a chunk at a time: `BodyLimit` reads only request messages, and `SecurityHeaders` touches only
`http.response.start` and forwards every body message as it comes. No other module sets a CSP or a security header.
"""
from __future__ import annotations

import asyncio
import re
import secrets

from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY = 1024 * 1024          # bytes in a request body
IMAGE_ADD_BODY = 14_000_000     # bytes in an image.add body: 10 MB of image as base64 (4/3) plus the JSON
_IMAGE_ADD = re.compile(r"/api/docs/[a-z0-9][a-z0-9-]*/image\.add")    # a document name, as mcp_tools.DOC
UPLOAD_BODY = 10_000_000        # bytes in an image upload (`PUT /mcp/upload/<id>`): the raw image, images_store's limit
_UPLOAD = re.compile(r"/mcp/upload/u[A-Za-z0-9_-]{16}")     # an upload id, as uploads.ID_RE

CSP = ("default-src 'self'; script-src 'self' 'nonce-{nonce}'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'")
# The site preview (Task 33, B16 (10)): the workspace's built site is content this server did not write, served on the
# app's own origin. Without `allow-same-origin` the page runs in an opaque origin: its script cannot read this origin's
# cookies or storage, and a fetch to /api or /mcp is cross-origin, so it can neither read an answer nor pass the gate.
PREVIEW_CSP = ("sandbox allow-scripts allow-popups allow-forms; default-src 'self' data: blob: 'unsafe-inline'; "
               "img-src * data:; frame-ancestors 'self'")
PREVIEW_PATH = "/preview"
# Laptop mode's demo site at `/site/` (0.5.3): the writer's own pages, served on the app's origin. No script runs at
# all (`script-src 'none'` and a `sandbox` without `allow-scripts`), no form posts, no frames, no fetch: a page there
# cannot read anything of this origin's or call /api with the session. `allow-same-origin` keeps the page's own
# images and styles loading with the session cookie (it only matters together with scripts, which are off).
SITE_PATH = "/site"
SITE_CSP = ("sandbox allow-same-origin allow-popups allow-popups-to-escape-sandbox; default-src 'none'; "
            "script-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; font-src 'self' data:; "
            "media-src 'self' https:; connect-src 'none'; frame-src 'none'; object-src 'none'; form-action 'none'; "
            "base-uri 'none'; frame-ancestors 'none'")
# The capability URLs under it (`preview_cap`) are requested by an opaque-origin page, which `same-origin` CORP would
# refuse: they carry `Cross-Origin-Resource-Policy: cross-origin` (they hold only what the cap already grants).
PREVIEW_CAP_PREFIX = "/preview/c/"
STATIC_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
    (b"x-frame-options", b"SAMEORIGIN"),
)
HSTS = b"max-age=31536000"
# Pages a frame could trick someone into clicking through: the OAuth consent page and the sign-in page get
# `frame-ancestors 'none'` and `X-Frame-Options: DENY` instead of the same-origin defaults.
NO_FRAME_PATHS = ("/oauth/authorize", "/signin")
OWNED = {b"content-security-policy", b"strict-transport-security", *(k for k, _ in STATIC_HEADERS)}


def body_limit(path: str) -> int:
    """The most bytes a request body to `path` may have: `IMAGE_ADD_BODY` only for exactly `/api/docs/<doc>/image.add`,
    `UPLOAD_BODY` only for exactly `/mcp/upload/<id>`."""
    if _IMAGE_ADD.fullmatch(path):
        return IMAGE_ADD_BODY
    return UPLOAD_BODY if _UPLOAD.fullmatch(path) else MAX_BODY


def is_preview(path: str) -> bool:
    """Is `path` the site preview (`/preview` or anything under `/preview/`)?"""
    return path == PREVIEW_PATH or path.startswith(PREVIEW_PATH + "/")


def is_site(path: str) -> bool:
    """Is `path` laptop mode's demo site (`/site` or anything under `/site/`)?"""
    return path == SITE_PATH or path.startswith(SITE_PATH + "/")


def new_nonce() -> str:
    return secrets.token_urlsafe(16)


def security_headers(nonce: str, *, path: str = "", hsts: bool = False, site: bool = False) -> list[tuple[bytes, bytes]]:
    """The headers every response carries: the CSP with `nonce`, the static set, HSTS when the request came over
    https (HttpsOnly decides, through `scope["state"]["hsts"]`), and `Cache-Control: no-store` under /api. The
    `NO_FRAME_PATHS` refuse every frame, their own origin's too; the site preview gets `PREVIEW_CSP` instead of the
    app's policy (still one CSP header), and with `site` (a laptop server) `/site/` gets `SITE_CSP`."""
    csp = (SITE_CSP if site and is_site(path) else PREVIEW_CSP if is_preview(path) else CSP.format(nonce=nonce))
    static = STATIC_HEADERS
    if path in NO_FRAME_PATHS:
        csp = csp.replace("frame-ancestors 'self'", "frame-ancestors 'none'")
        static = tuple((k, b"DENY" if k == b"x-frame-options" else v) for k, v in STATIC_HEADERS)
    if path.startswith(PREVIEW_CAP_PREFIX):
        static = tuple((k, b"cross-origin" if k == b"cross-origin-resource-policy" else v) for k, v in static)
    out = [(b"content-security-policy", csp.encode()), *static]
    if hsts:
        out.append((b"strict-transport-security", HSTS))
    if path == "/api" or path.startswith("/api/"):
        out.append((b"cache-control", b"no-store"))
    return out


_SANDBOX_LOOSENERS = (b"allow-scripts", b"allow-same-origin")


def _strict_sandbox(policy: bytes) -> bool:
    """Is `policy` a `sandbox` policy that lets nothing run: it starts with the `sandbox` directive and names neither
    `allow-scripts` nor `allow-same-origin` anywhere (either would let an uploaded SVG run script as this origin)."""
    low = policy.lower().strip()
    return low.split(b";")[0].split()[:1] == [b"sandbox"] and not any(t in low for t in _SANDBOX_LOOSENERS)


def _state(scope: Scope) -> dict:
    return scope.setdefault("state", {})


DRAIN_MAX = 8 * 1024 * 1024     # bytes past the path's limit an oversized body may have and still be read (and thrown
                                # away) before the 413 is sent (0.7.2: past the limit, not in all: an image upload's
                                # limit is 10 MB, so a cap of 8 MB in all never drained one and macOS clients saw a reset)
DRAIN_SECONDS = 5.0             # the most time that reading may take


async def _drain(receive: Receive, cap: int) -> None:
    """Read (and discard) what the client is still sending, up to `cap` bytes (`drain_cap`) and `DRAIN_SECONDS`.

    The 413 closes the connection. A server that closes a socket holding unread request bytes makes the kernel answer
    with a reset, and a client still writing its body then sees "connection reset" instead of the 413. Reading the
    body first lets the client finish sending, so it reads the answer."""
    seen = 0

    async def read() -> None:
        nonlocal seen
        while seen <= cap:
            message = await receive()
            if message["type"] != "http.request":
                return
            seen += len(message.get("body", b""))
            if not message.get("more_body"):
                return

    try:
        await asyncio.wait_for(read(), DRAIN_SECONDS)
    except asyncio.TimeoutError:
        pass


_413_BODY = b'{"error":"the request body is too large"}'


def drain_cap(limit: int) -> int:
    """The most bytes of an oversized body read before its 413: the path's limit plus `DRAIN_MAX`."""
    return limit + DRAIN_MAX


def _worth_draining(headers, cap: int) -> bool:
    """Draining helps only a client that is already sending. `Expect: 100-continue` waits for permission first (the
    first read would grant it and invite the body), and a Content-Length past `cap` cannot be read in full, so the
    reset would come anyway: both get the 413 at once."""
    for k, v in headers:
        if k == b"expect" and v.strip().lower() == b"100-continue":
            return False
        if k == b"content-length":
            try:
                if int(v) > cap:
                    return False
            except ValueError:
                pass
    return True


async def _send_413(scope: Scope, receive: Receive, send: Send, limit: int) -> None:
    cap = drain_cap(limit)
    if _worth_draining(scope.get("headers", []), cap):
        await _drain(receive, cap)
    # BodyLimit sits outside SecurityHeaders, so its one response carries the headers itself.
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(_413_BODY)).encode()),
               (b"connection", b"close"),
               *security_headers(new_nonce(), path=scope.get("path", ""), hsts=bool(_state(scope).get("hsts")))]
    await send({"type": "http.response.start", "status": 413, "headers": headers})
    await send({"type": "http.response.body", "body": _413_BODY})


class BodyLimit:
    """Refuse a request body over `body_limit(path)` with 413.

    Content-Length is checked up front; a body without one is counted as it arrives and, past the limit, the app sees
    a disconnect. Only `http.request` messages are inspected, so response streams pass through untouched."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        limit = body_limit(scope.get("path", ""))
        for k, v in scope.get("headers", []):
            if k == b"content-length":
                try:
                    too_big = int(v) > limit
                except ValueError:
                    too_big = False
                if too_big:
                    await _send_413(scope, receive, send, limit)
                    return

        received = 0
        exceeded = False

        async def limited_receive() -> Message:
            nonlocal received, exceeded
            if exceeded:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    exceeded = True
                    return {"type": "http.disconnect"}
            return message

        await self.app(scope, limited_receive, send)


class SecurityHeaders:
    """Make a fresh CSP nonce per request into `request.state.csp_nonce`, and set the CSP (with that nonce) and the
    other security headers on every response, replacing any copy the app set: each is sent exactly once. The one policy
    a route may set itself is a strict `sandbox` one (an uploaded SVG: no script, no frame access, never
    `allow-scripts` or `allow-same-origin`), which stands in for ours. `site` (a laptop server): `/site/` gets
    `SITE_CSP`."""

    def __init__(self, app: ASGIApp, site: bool = False) -> None:
        self.app = app
        self.site = site

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        state = _state(scope)
        nonce = state["csp_nonce"] = new_nonce()

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                ours = security_headers(nonce, path=scope.get("path", ""), hsts=bool(state.get("hsts")),
                                        site=self.site)
                own_csp = next((v for k, v in message.get("headers", [])
                                if k.lower() == b"content-security-policy" and _strict_sandbox(v)), None)
                if own_csp is not None:     # a route may only tighten: a strict `sandbox` policy (user SVG) replaces ours
                    ours = [(k, own_csp if k == b"content-security-policy" else v) for k, v in ours]
                kept = [(k, v) for k, v in message.get("headers", []) if k.lower() not in OWNED]
                if any(k.lower() == b"cache-control" for k, _ in kept):     # a route's own Cache-Control wins
                    ours = [(k, v) for k, v in ours if k != b"cache-control"]
                message = {**message, "headers": kept + ours}
            await send(message)

        await self.app(scope, receive, send_wrapper)
