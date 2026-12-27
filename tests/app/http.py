"""Raw HTTP for the web app's tests: `http.client` with every header under the test's control (a forged Host, no Host,
an evil Origin), signed in as the owner of a `dockitchen serve` server.

`running(root)` starts a single-user server (`tests/server/harness.py`: prepare, create_app, uvicorn in a thread, the
fake backend) on workspace `root`, in this process, and signs in. What `get`, `post`, `cookie` and `write_headers` need
from a server is `.port`, `.cookies` and `.csrf`; `running` and the browser tests' `AppProc` both have them.
"""
from __future__ import annotations

import http.client
import json
import re
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from server.harness import OWNER_EMAIL, OWNER_PASSWORD, serving

CSRF = "X-DocKitchen-CSRF"


@dataclass
class Response:
    status: int
    headers: list[tuple[str, str]]
    body: bytes

    def header(self, name: str) -> str | None:
        return next((v for k, v in self.headers if k.lower() == name.lower()), None)

    def all(self, name: str) -> list[str]:
        return [v for k, v in self.headers if k.lower() == name.lower()]

    @property
    def text(self) -> str:
        return self.body.decode("utf-8")

    def json(self):
        return json.loads(self.body)


def request(port: int, method: str, path: str, headers: dict | list | None = None, body: bytes | str | None = None,
            host: str | None | bool = True, address: str = "127.0.0.1", timeout: float = 15) -> Response:
    """One request. `host=True`: `Host: 127.0.0.1:<port>`; a string: that Host; None/False: no Host header."""
    conn = http.client.HTTPConnection(address, port, timeout=timeout)
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        if host is True:
            conn.putheader("Host", f"127.0.0.1:{port}")
        elif host:
            conn.putheader("Host", host)
        items = headers.items() if isinstance(headers, dict) else (headers or [])
        data = body.encode("utf-8") if isinstance(body, str) else body
        for k, v in items:
            conn.putheader(k, v)
        if data is not None and not any(k.lower() == "content-length" for k, _ in items):
            conn.putheader("Content-Length", str(len(data)))
        conn.endheaders(data)
        r = conn.getresponse()
        return Response(r.status, r.getheaders(), r.read())
    finally:
        conn.close()


def set_cookies(r: Response) -> dict[str, str]:
    """The cookies a response sets: name -> value."""
    out = {}
    for h in r.all("Set-Cookie"):
        name, _, rest = h.partition("=")
        out[name] = rest.split(";", 1)[0]
    return out


def sign_in_raw(port: int, email: str = OWNER_EMAIL, password: str = OWNER_PASSWORD) -> tuple[str, str]:
    """Sign in through the sign-in page's own steps (GET /signin for the pre-session token, then a JSON post with the
    CSRF header): the `Cookie` header value for the session and its CSRF token."""
    page = request(port, "GET", "/signin")
    assert page.status == 200, page.text
    token = re.search(r'<meta name="dk-csrf" content="([^"]+)">', page.text).group(1)
    pre = set_cookies(page)
    r = request(port, "POST", "/signin", {
        "Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json", CSRF: token,
        "Cookie": "; ".join(f"{k}={v}" for k, v in pre.items())},
        json.dumps({"email": email, "password": password}))
    assert r.status == 200, (r.status, r.text)
    got = set_cookies(r)
    csrf = next(v for k, v in got.items() if k.endswith("_csrf"))
    return "; ".join(f"{k}={v}" for k, v in got.items()), csrf


@dataclass
class Session:
    """A signed-in owner of a server on `port`: the Cookie header value and the session's CSRF token."""
    port: int
    cookies: str
    csrf: str

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"


@dataclass
class Live(Session):
    """A server `running` in this process."""
    root: Path = Path(".")
    site: bool | None = None        # the server previews the workspace's site at /preview/
    info: dict | None = None

    @property
    def url(self) -> str:
        return self.origin

    @property
    def site_url(self) -> str | None:
        return f"{self.origin}/preview" if self.site else None

    @property
    def app(self):
        return self.info["app"]


def cookie(app) -> dict:
    return {"Cookie": app.cookies}


def write_headers(app, **extra) -> dict:
    """What the page's fetch sends with a change: the cookies, its Origin, JSON, the CSRF header."""
    return {**cookie(app), "Origin": f"http://127.0.0.1:{app.port}", "Content-Type": "application/json",
            CSRF: app.csrf, **extra}


def get(app, path: str, **kw) -> Response:
    return request(app.port, "GET", path, {**cookie(app), **kw.pop("headers", {})}, **kw)


def preview_get(app, path: str, **kw) -> Response:
    """GET a `/preview/` path as a browser does: the session's 303 to the capability URL (`/preview/c/<cap>/...`),
    followed without the cookie, as a sandboxed page's own requests come."""
    r = get(app, path, **kw)
    loc = r.header("Location") or ""
    if r.status == 303 and loc.startswith("/preview/c/"):
        return request(app.port, "GET", loc, **kw)
    return r


def post(app, path: str, obj=None, **kw) -> Response:
    return request(app.port, "POST", path, write_headers(app, **kw.pop("headers", {})),
                   json.dumps(obj if obj is not None else {}), **kw)


SHELL = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="dk-token"><title>Shell</title>
<script>window.one = 1;</script>
<!--DK:PAGES-->
</head><body><main id="main"></main><script src="/static/core.js"></script>
<script type="module" nonce="stale">window.two = 2;</script></body></html>
"""


def static_dir(base: Path) -> Path:
    """A static folder like Task 2's: a shell with scripts, a core.js, two page modules."""
    d = base / "static"
    (d / "pages").mkdir(parents=True)
    (d / "index.html").write_text(SHELL, encoding="utf-8")
    (d / "core.js").write_text("window.DK = {};\n", encoding="utf-8")
    (d / "pages" / "b.js").write_text("// b\n", encoding="utf-8")
    (d / "pages" / "a.css").write_text("/* a */\n", encoding="utf-8")
    (d / "pages" / "a.js").write_text("// a\n", encoding="utf-8")
    return d


@contextmanager
def running(root: Path, with_site: bool = False, **kw):
    """A `dockitchen serve` server in this process on workspace `root`, signed in as its owner. `with_site`: it also
    previews the workspace's `site/` build at `/preview/` (`.site_url`)."""
    def routes(app) -> None:
        app.state.web.with_site = with_site

    with tempfile.TemporaryDirectory(prefix="dkweb-") as base, serving(Path(base), Path(root), routes=routes, owner_user_id="pat", **kw) as info:
        cookies, csrf = sign_in_raw(info["port"])
        yield Live(info["port"], cookies, csrf, Path(root), info["app"].state.web.site_out is not None, info)
