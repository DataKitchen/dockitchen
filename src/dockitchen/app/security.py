"""The app's security gate (Step 2.5, Design call 1).

The server binds 127.0.0.1 only and makes one token per launch (`new_token`). The first page is `GET /?t=<token>`
(`bootstrap`): it sets the cookie `dk_<port>=<token>` (HttpOnly, SameSite=Strict) and redirects to `/`. Then every
request passes `check`, in this order:

1. `Host` is exactly `127.0.0.1:<port>` or `localhost:<port>` (else 421: DNS rebinding);
2. OPTIONS is refused (403; no `Access-Control-*` header is ever sent);
3. `Sec-Fetch-Site`, when sent, is `same-origin` or `none`, and `Origin`, when sent, is this app's (else 403);
4. the cookie holds the token (else 401: "open the app with the link `dockitchen app` printed");
5. every method but GET and HEAD also needs `Origin` present, `Content-Type: application/json`, the header
   `X-DocKitchen-Token` equal to the token (CSRF), and a body of at most `body_limit(path)` bytes (413): 1 MiB, but
   14 MB for exactly `/api/docs/<doc>/image.add` (an upload: 10 MB of image as base64).

Tokens are compared with `hmac.compare_digest`. A security header sent twice is refused (400). Every response carries
`headers(nonce, api)`; the server adds the response's nonce to every `<script>` tag of the HTML it serves
(`add_nonce`), so workspace text must be escaped before it goes into a served HTML page.
"""
from __future__ import annotations

import hmac
import re
import secrets
from http.cookies import CookieError, SimpleCookie
from typing import Mapping
from urllib.parse import parse_qs

TOKEN_HEADER = "X-DocKitchen-Token"
MAX_BODY = 1024 * 1024          # bytes in a request body
IMAGE_ADD_BODY = 14_000_000     # bytes in an image.add body: 10 MB of image as base64 (4/3) plus the JSON (2026-12-14)
_IMAGE_ADD = re.compile(r"/api/docs/[a-z0-9][a-z0-9-]*/image\.add")    # a document name, as mcp_tools.DOC
SAFE = ("GET", "HEAD")
CSP = ("default-src 'self'; script-src 'self' 'nonce-{nonce}'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'")
ONCE = ("host", "origin", "sec-fetch-site", "content-type", "content-length", "x-dockitchen-token")

OPEN_THE_LINK = "Open the app with the link `dockitchen app` printed."
UNAUTHORIZED_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>DocKitchen</title>
<style>body{font:15px/1.5 system-ui,sans-serif;margin:3rem auto;max-width:36rem;padding:0 1rem}</style></head>
<body><h1>DocKitchen</h1><p>Open the app with the link <code>dockitchen app</code> printed.</p>
<p>After a restart the app has a new link: use the one it printed last.</p></body></html>
"""


def new_token() -> str:
    return secrets.token_urlsafe(32)


def new_nonce() -> str:
    return secrets.token_urlsafe(16)


def allowed_hosts(port: int) -> frozenset[str]:
    return frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})


def allowed_origins(port: int) -> frozenset[str]:
    return frozenset(f"http://{h}" for h in allowed_hosts(port))


def cookie_name(port: int) -> str:
    return f"dk_{port}"


def same(given: str | None, token: str) -> bool:
    """Is `given` the token? Constant time (`hmac.compare_digest`) on the UTF-8 bytes."""
    if not isinstance(given, str):
        return False
    return hmac.compare_digest(given.encode("utf-8", "surrogateescape"), token.encode("utf-8"))


def _headers(headers: Mapping[str, str]) -> tuple[dict[str, str], str | None]:
    """The headers with lowercase names, and the name of a security header sent more than once (or None)."""
    items = headers.items() if hasattr(headers, "items") else headers
    out: dict[str, str] = {}
    repeated = None
    for k, v in items:
        k = str(k).lower()
        if k in out and k in ONCE:
            repeated = k
        if k == "cookie" and k in out:
            out[k] = f"{out[k]}; {v}"
        else:
            out[k] = str(v)
    return out, repeated


def cookie_token(headers: Mapping[str, str], port: int) -> str | None:
    """The value of this app's cookie, or None."""
    h, _ = _headers(headers)
    raw = h.get("cookie")
    if not raw:
        return None
    jar = SimpleCookie()
    try:
        jar.load(raw)
    except CookieError:
        return None
    morsel = jar.get(cookie_name(port))
    return morsel.value if morsel is not None else None


def bootstrap(query: str, token: str) -> bool:
    """Does the query `t=<token>` of the first page hold the token (one value, compared in constant time)?"""
    values = parse_qs(query or "", keep_blank_values=True).get("t") or []
    return len(values) == 1 and same(values[0], token)


def set_cookie(token: str, port: int) -> str:
    return f"{cookie_name(port)}={token}; HttpOnly; SameSite=Strict; Path=/"


def body_limit(path: str) -> int:
    """The most bytes a request body to `path` may have: `IMAGE_ADD_BODY` only for exactly `/api/docs/<doc>/image.add`."""
    return IMAGE_ADD_BODY if _IMAGE_ADD.fullmatch(path) else MAX_BODY


def check(method: str, path: str, headers: Mapping[str, str], token: str, port: int, *,
          cookie_required: bool = True) -> tuple[int, str] | None:
    """None when the request may go on, else (status, one-line reason). `cookie_required=False` only for the
    bootstrap page `GET /?t=<token>`, whose token the caller checks with `bootstrap`."""
    h, repeated = _headers(headers)
    if repeated:
        return 400, f"the {repeated} header is sent more than once"
    if h.get("host") not in allowed_hosts(port):
        return 421, "this app answers only at its own address (127.0.0.1 or localhost with its port)"
    if method == "OPTIONS":
        return 403, "cross-origin requests are refused"
    site = h.get("sec-fetch-site")
    if site is not None and site not in ("same-origin", "none"):
        return 403, "cross-site requests are refused"
    origin = h.get("origin")
    if origin is not None and origin not in allowed_origins(port):
        return 403, "requests from another origin are refused"
    if cookie_required and not same(cookie_token(h, port), token):
        return 401, OPEN_THE_LINK
    if method in SAFE:
        return None
    if origin is None:
        return 403, "a change needs the Origin header"
    if h.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return 403, "a change needs Content-Type: application/json"
    if not same(h.get(TOKEN_HEADER.lower()), token):
        return 403, f"a change needs the {TOKEN_HEADER} header"
    if "transfer-encoding" in h:
        return 400, "a chunked body is refused: send Content-Length"
    length = h.get("content-length", "0").strip()
    if not length.isdigit():
        return 400, "Content-Length is not a number"
    limit = body_limit(path)
    if int(length) > limit:
        return 413, f"the body is larger than {limit} bytes"
    return None


def headers(nonce: str, api: bool) -> dict[str, str]:
    """The headers every response carries; `Cache-Control: no-store` for the API."""
    out = {"Content-Security-Policy": CSP.format(nonce=nonce), "X-Content-Type-Options": "nosniff",
           "Referrer-Policy": "no-referrer", "Cross-Origin-Opener-Policy": "same-origin",
           "Cross-Origin-Resource-Policy": "same-origin", "X-Frame-Options": "SAMEORIGIN"}
    if api:
        out["Cache-Control"] = "no-store"
    return out


_SCRIPT = re.compile(r"<script\b([^>]*)>", re.I)
_NONCE_ATTR = re.compile(r"""\snonce\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.I)


def add_nonce(html: str, nonce: str) -> str:
    """Every `<script ...>` tag with `nonce="<nonce>"` (a nonce it had is replaced)."""
    def one(m: re.Match) -> str:
        attrs = _NONCE_ATTR.sub("", m.group(1))
        slash = attrs.endswith("/")
        attrs = attrs[:-1] if slash else attrs
        return f'<script{attrs} nonce="{nonce}"' + ("/>" if slash else ">")
    return _SCRIPT.sub(one, html)
