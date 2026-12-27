"""A local stand-in for a web service that answers from a recorded-HTTP tape (dockitchen.testing.recorded), for tests
that run DocKitchen in another process, where `recorded.replay` cannot reach (0.7 P5).

    with TapeServer("tests/tapes/wordpress/publish_draft_with_image.yaml") as srv:
        ...   # point the destination's url at srv.url; the tape's https://blog.example.com/ is served there

Each request is matched against the next tape entry, as `recorded.replay` matches it; a request that does not match
gets a 599 answer and is kept in `failures`. `check()` raises for a failure or an entry never asked for."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from dockitchen.testing import recorded

TAPE_HOST = "https://blog.example.com/"


class TapeServer:
    def __init__(self, *tapes: str | Path | list):
        entries = []
        for t in tapes:
            entries += recorded._load(t)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self.srv.server_port}/"
        for e in entries:
            e["request"] = {**e["request"], "url": str(e["request"]["url"]).replace(TAPE_HOST, self.url)}
        self.tape = recorded.Tape(entries)
        self._lock = threading.Lock()

    def _handler(self):
        server = self

        class H(BaseHTTPRequestHandler):
            def _do(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                sent = recorded.Sent(self.command, server.url.rstrip("/") + self.path, dict(self.headers.items()), body)
                with server._lock:
                    try:
                        raw = server.tape.answer(sent)
                    except recorded.UnexpectedRequest as e:
                        raw = f"HTTP/1.1 599 Not On Tape\r\nContent-Length: {len(str(e))}\r\n\r\n{e}".encode()
                self.wfile.write(raw)
                self.close_connection = True

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _do

            def log_message(self, *a):
                pass

        return H

    @property
    def requests(self) -> list[recorded.Sent]:
        return self.tape.requests

    def check(self) -> None:
        self.tape.check()

    def __enter__(self) -> TapeServer:
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        self.srv.shutdown()
        self.srv.server_close()
