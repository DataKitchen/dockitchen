"""0.6.2 review: `PUT /mcp/upload/<id>` checks the id, the token and the expiry before it reads a byte of the body
(a request with no valid token costs no memory), reads the body in chunks and stops past 10 MB, and limits refused
tokens per client address. The route is driven as a bare ASGI app, so each body chunk it asks for is counted."""
from __future__ import annotations

import asyncio
import json

from fastapi import FastAPI

from dockitchen import images_store, uploads
from dockitchen.server import ratelimit, uploads_http

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002"
                    "000001e221bc330000000049454e44ae426082")


def _app(root, limiter=None) -> FastAPI:
    app = FastAPI()
    uploads_http.mount(app, root, limiter)
    return app


def _put(app, upload_id: str, token: str, chunks: list[bytes], client=("203.0.113.7", 5000)) -> tuple[int, dict, int]:
    """(status, JSON body, how many body chunks the route asked for)."""
    pulled = 0
    sent: list[dict] = []

    async def receive():
        nonlocal pulled
        if pulled < len(chunks):
            pulled += 1
            return {"type": "http.request", "body": chunks[pulled - 1], "more_body": pulled < len(chunks)}
        return {"type": "http.disconnect"}

    async def send(msg):
        sent.append(msg)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "PUT", "scheme": "https",
             "path": uploads.PATH + upload_id, "raw_path": (uploads.PATH + upload_id).encode(), "query_string": b"",
             "root_path": "", "client": client, "server": ("testserver", 443),
             "headers": [(uploads.TOKEN_HEADER.lower().encode(), token.encode())]}
    asyncio.run(app(scope, receive, send))
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, json.loads(body or b"{}"), pulled


def test_a_bad_token_gets_403_without_the_body_being_read(tmp_path):
    up = uploads.create(tmp_path, "alpha", "acct")
    app = _app(tmp_path)
    status, body, pulled = _put(app, up["id"], "wrong", [b"x" * 65536] * 4)
    assert status == 403 and pulled == 0, body
    status, _, pulled = _put(app, "not-an-id", up["token"], [b"x" * 65536])
    assert status == 403 and pulled == 0


def test_an_expired_link_gets_410_without_the_body_being_read(tmp_path):
    up = uploads.create(tmp_path, "alpha", "acct", now=0)
    status, _, pulled = _put(_app(tmp_path), up["id"], up["token"], [PNG])
    assert status == 410 and pulled == 0


def test_an_oversize_stream_stops_early(tmp_path):
    up = uploads.create(tmp_path, "alpha", "acct")
    chunk = b"\0" * (1 << 20)
    n = images_store.MAX_IMAGE_BYTES // len(chunk) + 50          # far more than the limit, with no Content-Length
    status, body, pulled = _put(_app(tmp_path), up["id"], up["token"], [chunk] * n)
    assert status == 413, body
    assert pulled <= images_store.MAX_IMAGE_BYTES // len(chunk) + 1
    status, body, _ = _put(_app(tmp_path), up["id"], up["token"], [PNG])
    assert status == 200 and body["type"] == "png"                # the refused body did not use up the token


def test_refused_tokens_are_rate_limited_per_address(tmp_path):
    up = uploads.create(tmp_path, "alpha", "acct")
    app = _app(tmp_path, ratelimit.RateLimiter(3, 600))
    for _ in range(3):
        assert _put(app, up["id"], "wrong", [PNG])[0] == 403
    status, body, pulled = _put(app, up["id"], up["token"], [PNG])
    assert status == 429 and pulled == 0 and "too many" in body["error"]
    status, _, _ = _put(app, up["id"], up["token"], [PNG], client=("198.51.100.9", 5000))
    assert status == 200                                         # another address is not held up
