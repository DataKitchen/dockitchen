"""A fake blog service on 127.0.0.1 for the destination base's tests (0.7 P3). Not a recorder: P4's recorded-HTTP
helper is the one plugin authors use.

    POST /api/posts             {title, slug, html, status, tags} -> 201 {id, url, edit_url, status}
    PUT  /api/posts/<id>        the same -> 200, or 404 when there is no such post
    POST /api/posts/<id>/unpublish  -> 200 {..., status: draft}
    POST /api/images            multipart, one file -> 201 {url}

`seen` lists every request ({method, path, auth, ctype, body}); `script` is a list of (status, headers, body) answers
given before the real one, one per request (to test rate limits and errors)."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeService:
    def __init__(self):
        self.seen: list[dict] = []
        self.posts: dict[str, dict] = {}
        self.images: dict[str, bytes] = {}
        self.script: list[tuple[int, dict, bytes]] = []
        svc = self

        class H(BaseHTTPRequestHandler):
            def _do(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                ctype = self.headers.get("Content-Type") or ""
                body = json.loads(raw) if ctype.startswith("application/json") and raw else raw
                svc.seen.append({"method": self.command, "path": self.path, "auth": self.headers.get("Authorization"),
                                 "ctype": ctype, "body": body})
                if svc.script:
                    status, headers, out = svc.script.pop(0)
                    return self._send(status, out, headers)
                status, out = svc.handle(self.command, self.path, body)
                self._send(status, json.dumps(out).encode())

            def _send(self, status, out, headers=None):
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            do_POST = do_PUT = do_GET = do_DELETE = _do

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}/"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def _post(self, pid: str, body: dict) -> dict:
        p = {"id": pid, "status": body.get("status", "draft"), "title": body.get("title"), "html": body.get("html"),
             "edit_url": f"{self.url}edit/{pid}"}
        if p["status"] == "published":
            p["url"] = f"{self.url}p/{body.get('slug')}/"
        self.posts[pid] = p
        return p

    def handle(self, method: str, path: str, body):
        parts = [p for p in path.split("?")[0].split("/") if p]
        if method == "POST" and parts == ["api", "posts"]:
            return 201, self._post(f"p{len(self.posts) + 1}", body)
        if method == "PUT" and parts[:2] == ["api", "posts"] and len(parts) == 3:
            if parts[2] not in self.posts:
                return 404, {"errors": [{"message": "Post not found"}]}
            return 200, self._post(parts[2], body)
        if method == "POST" and parts[:2] == ["api", "posts"] and parts[3:] == ["unpublish"]:
            if parts[2] not in self.posts:
                return 404, {"message": "Post not found"}
            p = self.posts[parts[2]]
            p["status"] = "draft"
            p.pop("url", None)
            return 200, p
        if method == "POST" and parts == ["api", "images"]:
            name = f"img{len(self.images) + 1}"
            self.images[name] = body
            return 201, {"url": f"{self.url}content/{name}.png"}
        return 404, {"message": f"no route {method} {path}"}

    def close(self):
        self.srv.shutdown()
