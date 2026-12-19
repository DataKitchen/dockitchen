"""The server's front door, after the body limit and the security headers: `HostGate` (the Host must be this
instance's) and `HttpsOnly` (the trusted proxy's forwarded headers, and the HTTPS-only rule).

HttpsOnly decides whether a request came over https; the HSTS header itself is written by
`middleware.SecurityHeaders`, which reads the decision from `scope["state"]["hsts"]`.
"""
from __future__ import annotations

import ipaddress
import json
import re
from urllib.parse import quote, urlsplit

from starlette.types import ASGIApp, Receive, Scope, Send

from dockitchen.server.config import ServerConfig, is_loopback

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


async def _refuse(scope: Scope, send: Send, status: int, message: str, extra: list | None = None) -> None:
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    body = json.dumps({"error": message}).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), *(extra or [])]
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
    """421 to any Host but this instance's (DNS rebinding); 400 when Host is sent more than once."""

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
