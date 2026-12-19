"""Raw HTTP for the OLD app's tests (`dockitchen app`, `dockitchen.app.server`): `http.client` with every header under
the test's control, and an app started in this process on 127.0.0.1:0. Retired with the old app (Task 25b); the web
app on `dockitchen serve` is tested through `http.py`."""
from __future__ import annotations

import http.client
import json
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

TOKEN = "test-token-0123456789-abcdefghijklmnopqrstu"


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


def cookie(app) -> dict:
    return {"Cookie": f"dk_{app.port}={app.token}"}


def write_headers(app, **extra) -> dict:
    """What the shell sends with a change: the cookie, its Origin, JSON, the CSRF header."""
    return {**cookie(app), "Origin": f"http://127.0.0.1:{app.port}", "Content-Type": "application/json",
            "X-DocKitchen-Token": app.token, **extra}


def get(app, path: str, **kw) -> Response:
    return request(app.port, "GET", path, {**cookie(app), **kw.pop("headers", {})}, **kw)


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
def running(root: Path, static: Path | None = None, token: str = TOKEN, port: int = 0, with_site: bool = False):
    from dockitchen.app.server import App
    app = App(root, port=port, token=token, static=static, with_site=with_site).start()
    try:
        yield app
    finally:
        app.stop()
