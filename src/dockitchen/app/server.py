"""The app's HTTP server (Step 2.5, Design calls 1-3): a standard-library ThreadingHTTPServer on 127.0.0.1 only.

    app = App(root, port=0)     # port 0: the OS picks one
    app.start()                 # serves on a daemon thread; app.link is http://127.0.0.1:<port>/?t=<token>
    app.stop()

Every request goes through `security.check` first (the bootstrap `GET /?t=<token>` through `security.bootstrap`),
then: `/api/...` to a registered route (JSON); `/static/...` to a file of the static folder; another registered
route (the canvas, Task 4); a page path (`routes.PAGES`) to the shell. Every response carries `security.headers`
with its own nonce, and HTML gets that nonce on every `<script>`. The request line is never logged (it can hold the
token).
"""
from __future__ import annotations

import json
import mimetypes
import re
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from dockitchen.app import bridge, routes, security, site, watch
from dockitchen.app.routes import ApiError, Raw, Request, Stream

HOST = "127.0.0.1"
_TOKEN_META = re.compile(r'<meta\s+name="dk-token"[^>]*>', re.I)
FALLBACK_SHELL = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="dk-token"><title>DocKitchen</title>
<!--DK:PAGES--></head><body><main id="main"><p>DocKitchen's pages are not installed.</p></main></body></html>
"""


class _HTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    # HTTP/1.0: one connection per request, and a page load opens one for each of its scripts and styles at once.
    # socketserver's listen backlog of 5 overflows then, and macOS resets the connections past it (a script that
    # never loads: `DK is not defined`).
    request_queue_size = 128
    app: "App"

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return          # the browser went away
        print(f"dockitchen app: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)


class App:
    def __init__(self, root: Path, port: int = 0, token: str | None = None, static: Path | None = None,
                 with_site: bool = True):
        self.root = Path(root).resolve()
        self.token = token or security.new_token()
        self.static = Path(static) if static is not None else routes.STATIC
        self.with_site = with_site
        self.stopping = threading.Event()
        self.httpd = _HTTPServer((HOST, port), Handler)      # OSError when the port is taken
        self.httpd.app = self
        self.port: int = self.httpd.server_address[1]
        self.site_port: int | None = None
        self.site_out: Path | None = None
        self.site_root: Path | None = None
        self._thread: threading.Thread | None = None
        bridge.set_root(self.root)

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}/"

    @property
    def link(self) -> str:
        return f"{self.url}?t={self.token}"

    @property
    def site_url(self) -> str | None:
        return f"http://{HOST}:{self.site_port}/" if self.site_port else None

    def start(self) -> "App":
        """Load the API modules, build and serve the site (when there is one), start the watcher and serve."""
        routes.load_api_modules()
        if self.with_site and (self.root / site.SITE).is_dir():
            self.site_root = site.make_root()
            out = self.site_root / "site"
            if site.build(self.root, out):
                self.site_out, self.site_port = out, site.serve(out)
        watch.start(self.stopping)
        self._thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.2},
                                        name=f"dockitchen-app-{self.port}", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.stopping.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        if self.site_root is not None:
            site.stop(self.site_port, self.site_root)
            self.site_port = self.site_root = None


def _shell(app: App) -> str:
    f = app.static / "index.html"
    text = f.read_text(encoding="utf-8") if f.is_file() else FALLBACK_SHELL
    tags = routes.asset_tags("pages", app.static)
    text = text.replace(routes.MARKER, routes.MARKER + ("\n" + tags if tags else ""), 1)
    return _TOKEN_META.sub(f'<meta name="dk-token" content="{app.token}">', text, count=1)


class Handler(BaseHTTPRequestHandler):
    server_version = "DocKitchen"
    sys_version = ""
    protocol_version = "HTTP/1.0"
    server: _HTTPServer

    def log_message(self, format, *args):     # noqa: A002 - never log: a request line can hold the token
        pass

    # --- responses ---

    def _send(self, status: int, body: bytes, ctype: str, nonce: str, api: bool, extra: dict | None = None) -> None:
        if ctype.startswith("text/html"):
            body = security.add_nonce(body.decode("utf-8"), nonce).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in {**security.headers(nonce, api), **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, obj: dict, nonce: str) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", nonce, api=True)

    def _refused(self, status: int, reason: str, path: str, nonce: str) -> None:
        if status == 401 and self.command in security.SAFE and not path.startswith("/api/"):
            self._send(401, security.UNAUTHORIZED_PAGE.encode("utf-8"), "text/html; charset=utf-8", nonce, api=True)
        else:
            self._json(status, {"error": reason}, nonce)

    def send_error(self, code, message=None, explain=None):
        """http.server's own errors (a bad request line, an unknown method) with the app's headers."""
        self.close_connection = True
        try:
            self._json(code, {"error": message or self.responses.get(code, ("error",))[0]}, security.new_nonce())
        except OSError:
            pass

    # --- requests ---

    def do_GET(self):
        self._handle()

    do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_GET

    def _handle(self) -> None:
        app = self.server.app
        nonce = security.new_nonce()
        method = self.command
        url = urlsplit(self.path)
        path = url.path
        if url.scheme or url.netloc or not path.startswith("/"):
            return self._json(400, {"error": "the request target must be a path"}, nonce)
        query = parse_qs(url.query, keep_blank_values=True)
        if method in security.SAFE and path == "/" and "t" in query:
            err = security.check(method, path, self.headers, app.token, app.port, cookie_required=False)
            if err:
                return self._refused(*err, path, nonce)
            if not security.bootstrap(url.query, app.token):
                return self._refused(401, security.OPEN_THE_LINK, path, nonce)
            return self._send(303, b"", "text/plain; charset=utf-8", nonce, api=True,
                              extra={"Location": "/", "Set-Cookie": security.set_cookie(app.token, app.port)})
        err = security.check(method, path, self.headers, app.token, app.port)
        if err:
            return self._refused(*err, path, nonce)
        try:
            body = self._body(method)
            self._dispatch(app, method, path, {k: v[0] for k, v in query.items()}, body, nonce)
        except ApiError as e:
            self._json(e.status, e.json(), nonce)
        except (ConnectionError, TimeoutError):
            raise
        except Exception as e:  # noqa: BLE001 - a handler's bug is a 500, never a dropped connection
            traceback.print_exc(file=sys.stderr)
            self._json(500, {"error": f"internal error: {type(e).__name__}"}, nonce)

    def _body(self, method: str) -> dict | None:
        if method in security.SAFE:
            return None
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        if not raw.strip():
            return None
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "the body is not JSON") from None
        if not isinstance(body, dict):
            raise ApiError(400, "the body must be a JSON object")
        return body

    def _dispatch(self, app: App, method: str, path: str, query: dict, body: dict | None, nonce: str) -> None:
        if path.startswith("/api/"):
            handler, params = routes.match(method, path)
            return self._result(handler(Request(method, path, params, query, body, app, nonce, self.headers.get('Range', ''))), nonce, api=True)
        if path.startswith("/static/"):
            if method not in security.SAFE:
                raise ApiError(405, f"{method} is not allowed here")
            return self._static(app, path[len("/static/"):], nonce)
        try:
            handler, params = routes.match(method, path)
        except ApiError as e:
            if e.status != 404:
                raise
        else:
            return self._result(handler(Request(method, path, params, query, body, app, nonce, self.headers.get('Range', ''))), nonce, api=False)
        if method in security.SAFE and routes.page(path) is not None:
            return self._send(200, _shell(app).encode("utf-8"), "text/html; charset=utf-8", nonce, api=False,
                              extra={"Cache-Control": "no-store"})
        raise ApiError(404, f"nothing at {path}")

    def _static(self, app: App, rel: str, nonce: str) -> None:
        if not re.fullmatch(routes.PARAMS["path"], rel):
            raise ApiError(404, "no such file")
        base = app.static.resolve()
        target = (base / rel).resolve()
        if base not in target.parents or not target.is_file() or target.name.startswith("."):
            raise ApiError(404, "no such file")
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype, nonce, api=False, extra={"Cache-Control": "no-cache"})

    def _result(self, out, nonce: str, api: bool) -> None:
        if isinstance(out, Stream):
            return self._stream(out, nonce)
        if isinstance(out, Raw):
            return self._send(out.status, out.body, out.content_type, nonce, api=api, extra=out.headers)
        if isinstance(out, tuple):
            status, obj = out
            return self._json(status, obj, nonce)
        if isinstance(out, dict):
            return self._json(200, out, nonce)
        raise TypeError(f"a handler returned {type(out).__name__}")

    def _stream(self, out: Stream, nonce: str) -> None:
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", out.content_type)
        for k, v in security.headers(nonce, api=True).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command == "HEAD":
            return
        chunks = iter(out.chunks)
        try:
            for chunk in chunks:
                self.wfile.write(chunk)
                self.wfile.flush()
        except (ConnectionError, TimeoutError, OSError):
            pass
        finally:
            close = getattr(chunks, "close", None)
            if close:
                close()
