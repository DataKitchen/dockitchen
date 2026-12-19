"""The workspace's web site in the single-user server (Step 2.5, Design call 12).

When the workspace has `site/`, `dockitchen serve --single-user` builds it with `dockitchen site build --out <tmp>/dockitchen-app-XXXX/site`
(a child process; the output is outside the workspace, in a private 0700 folder from `tempfile.mkdtemp`) and serves the result on a second 127.0.0.1 listener: GET and
HEAD only, the same Host check as the app (its own port), no cookie, no API. Task 11 rebuilds it after a publish and
on `site/` changes (`build` again into the same folder).
"""
from __future__ import annotations

import mimetypes
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from dockitchen import portable

SITE = "site"


def _allowed_hosts(port: int) -> frozenset[str]:
    """The `Host` values this listener answers: its own address and port, nothing else (DNS rebinding)."""
    return frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})


_servers: dict[int, ThreadingHTTPServer] = {}
_built: dict[Path, Path] = {}       # workspace root -> the folder its site was last built into (`build`)


def make_root() -> Path:
    """A new private folder (mode 0700, a name nobody can predict) for one app's site build, outside every workspace.
    The app builds into `<root>/site` and removes only this folder when it stops."""
    return Path(tempfile.mkdtemp(prefix="dockitchen-app-"))


def build(root: Path, out: Path) -> bool:
    """Build the workspace's site into `out` (a child process). False when the workspace has no `site/` or the build
    failed (one stderr line)."""
    root = Path(root)
    if not (root / SITE).is_dir():
        return False
    out.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "DOCKITCHEN_WORKSPACE": str(root)}
    p = subprocess.run(portable.dockitchen_cmd("site", "build", "--out", str(out)), cwd=root,
                       env=portable.dockitchen_env(env),
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                       encoding="utf-8", errors="replace")
    _built[root.resolve()] = Path(out)
    if p.returncode != 0:
        last = (p.stderr.strip().splitlines() or [""])[-1][:300]
        print(f"dockitchen serve: the site did not build (exit {p.returncode}): {last}", file=sys.stderr, flush=True)
        return False
    return True


def served_out(root: Path) -> Path | None:
    """The folder a site listener in this process serves for workspace `root` (Task 11 rebuilds into it), or None
    when none serves that workspace's site."""
    out = _built.get(Path(root).resolve())
    if out is None:
        return None
    for httpd in list(_servers.values()):
        if Path(getattr(httpd.RequestHandlerClass, "out", "")) == out:
            return out
    return None


class _Handler(BaseHTTPRequestHandler):
    server_version = "DocKitchen"
    sys_version = ""
    out: Path = Path(".")

    def log_message(self, format, *args):     # noqa: A002 - quiet: the terminal shows only the link lines
        pass

    def _send(self, status: int, body: bytes, ctype: str, head: bool) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
                     ("Cross-Origin-Resource-Policy", "same-origin"), ("X-Frame-Options", "SAMEORIGIN"),
                     ("Cache-Control", "no-cache")):
            self.send_header(k, v)
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _text(self, status: int, text: str, head: bool = False) -> None:
        self._send(status, (text + "\n").encode("utf-8"), "text/plain; charset=utf-8", head)

    def _file(self, head: bool) -> None:
        port = self.server.server_address[1]
        if self.headers.get("Host") not in _allowed_hosts(port) or len(self.headers.get_all("Host") or []) > 1:
            return self._text(421, "this site answers only at its own address", head)
        rel = unquote(urlsplit(self.path).path).lstrip("/")
        base = self.out.resolve()
        target = (base / rel).resolve()
        if target != base and base not in target.parents:
            return self._text(404, "not found", head)
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            return self._text(404, "not found", head)
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype, head)

    def do_GET(self):
        self._file(head=False)

    def do_HEAD(self):
        self._file(head=True)

    def _refuse(self):
        self._text(405, "this site is read-only")

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _refuse


def serve(out: Path) -> int | None:
    """Serve `out` on a new 127.0.0.1 port (a daemon thread): the port, or None when there is nothing to serve."""
    if not Path(out).is_dir():
        return None
    handler = type("SiteHandler", (_Handler,), {"out": Path(out)})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    port = httpd.server_address[1]
    _servers[port] = httpd
    threading.Thread(target=httpd.serve_forever, name=f"dockitchen-site-{port}", daemon=True).start()
    return port


def stop(port: int | None, root: Path | None = None) -> None:
    """Stop the site listener on `port` (when there is one), and remove `root`, the folder `make_root` made."""
    httpd = _servers.pop(port, None) if port else None
    if httpd is not None:
        httpd.shutdown()
        httpd.server_close()
    if root is not None:
        shutil.rmtree(Path(root), ignore_errors=True)
