"""The 413's drain (middleware.BodyLimit): it reads an oversized body only when that lets the client read the answer.
Skipped for `Expect: 100-continue` (reading would invite the body) and for a Content-Length past the drain cap (the
reset would come anyway); capped in bytes and in time. The cap is the path's own limit plus DRAIN_MAX (0.7.2), so a
body just over a large limit (an image upload's 10 MB) is drained too."""
from __future__ import annotations

import asyncio
import socket
import time

import pytest

from dockitchen import portable
from dockitchen.server import middleware

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")


def run_413(headers: list[tuple[bytes, bytes]], receive):
    sent: list[dict] = []

    async def send(m):
        sent.append(m)

    async def app(scope, receive, send):
        raise AssertionError("the app must not run")

    scope = {"type": "http", "method": "POST", "path": "/mcp", "headers": headers}
    asyncio.run(middleware.BodyLimit(app)(scope, receive, send))
    return sent


def test_expect_100_continue_gets_413_with_no_100_and_no_read(served):
    s = served()
    with socket.create_connection(("127.0.0.1", s["port"]), timeout=15) as c:
        c.sendall(f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{s['port']}\r\nContent-Type: application/json\r\n"
                  f"Content-Length: {middleware.MAX_BODY + 10}\r\nExpect: 100-continue\r\n\r\n".encode())
        data = b""
        while chunk := c.recv(65536):
            data += chunk
    assert data.startswith(b"HTTP/1.1 413"), data[:200]
    assert b"100 Continue" not in data


def test_expect_100_continue_never_reads_the_body():
    async def receive():
        raise AssertionError("receive must not be called")

    sent = run_413([(b"content-length", str(middleware.MAX_BODY + 10).encode()), (b"expect", b"100-continue")],
                   receive)
    assert sent[0]["status"] == 413


def test_content_length_past_the_drain_cap_is_not_drained():
    async def receive():
        raise AssertionError("receive must not be called")

    sent = run_413([(b"content-length", str(middleware.drain_cap(middleware.MAX_BODY) + 1).encode())], receive)
    assert sent[0]["status"] == 413


def test_a_body_just_over_the_upload_limit_is_drained():
    """0.7.2: the cap counts from the path's own limit. It was DRAIN_MAX in all (8 MB), under the upload's 10 MB limit,
    so no oversized upload was ever drained and a client still sending saw a reset instead of the 413."""
    assert middleware._worth_draining([(b"content-length", str(middleware.UPLOAD_BODY + 1000).encode())],
                                      middleware.drain_cap(middleware.UPLOAD_BODY))


def test_a_body_within_the_cap_is_drained_before_the_answer():
    chunks = [{"type": "http.request", "body": b"x" * 1000, "more_body": True}] * 3 + [
        {"type": "http.request", "body": b"", "more_body": False}]
    seen = []

    async def receive():
        seen.append(1)
        return chunks[len(seen) - 1]

    sent = run_413([(b"content-length", str(middleware.MAX_BODY + 10).encode())], receive)
    assert sent[0]["status"] == 413 and len(seen) == 4


def test_drain_stops_at_the_byte_cap():
    reads = []

    async def receive():
        reads.append(1)
        return {"type": "http.request", "body": b"x" * (1024 * 1024), "more_body": True}

    cap = middleware.drain_cap(middleware.MAX_BODY)
    asyncio.run(middleware._drain(receive, cap))
    assert cap // (1024 * 1024) <= len(reads) <= cap // (1024 * 1024) + 1


def test_drain_stops_at_the_time_cap(monkeypatch):
    monkeypatch.setattr(middleware, "DRAIN_SECONDS", 0.3)

    async def receive():                 # a slow client: one tiny chunk a second
        await asyncio.sleep(1)
        return {"type": "http.request", "body": b"x", "more_body": True}

    t = time.monotonic()
    asyncio.run(middleware._drain(receive, middleware.drain_cap(middleware.MAX_BODY)))
    assert 0.25 <= time.monotonic() - t < 0.9
