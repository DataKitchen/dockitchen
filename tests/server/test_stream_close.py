"""0.7.1: a stream (`/api/events`) whose reader is cancelled while its next chunk is being made on a worker thread.
On the personal server every restart with the web app open logged "ValueError: generator already executing" twice:
uvicorn cancelled the stream after its graceful wait, `_chunks` closed the generator while the worker thread was still
inside `next()`, the close raised, and the generator's `finally` (which unsubscribes the stream) never ran then."""
from __future__ import annotations

import asyncio
import threading

from dockitchen.server import web


def test_a_cancelled_stream_closes_its_generator_after_the_pending_chunk():
    release, inside, closed = threading.Event(), threading.Event(), threading.Event()

    def chunks():
        try:
            yield b"one"
            inside.set()
            release.wait(10)        # the worker thread is in here when the reader is cancelled
            yield b"two"
        finally:
            closed.set()

    async def main():
        body = web._chunks(chunks())
        assert await body.__anext__() == b"one"
        task = asyncio.ensure_future(body.__anext__())
        while not inside.is_set():
            await asyncio.sleep(0.01)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass                    # the cancellation comes through as itself, not as a ValueError from close()
        assert not closed.is_set()  # the thread still holds the generator
        release.set()
        for _ in range(500):
            if closed.is_set():
                break
            await asyncio.sleep(0.01)

    asyncio.run(main())
    assert closed.is_set(), "the generator was never closed"


def test_a_stream_that_ends_or_whose_reader_leaves_at_a_yield_is_closed_at_once():
    closed = threading.Event()

    def chunks():
        try:
            yield b"one"
            yield b"two"
        finally:
            closed.set()

    async def main():
        body = web._chunks(chunks())
        assert await body.__anext__() == b"one"
        await body.aclose()         # the reader went away between chunks: no thread holds the generator
        assert closed.is_set()

    asyncio.run(main())


def test_an_mcp_stream_ends_cleanly_when_its_app_stops():
    """0.7.2: an MCP client's open SSE stream (the GET channel of a streamable-HTTP session) ends as soon as the app's
    stop begins (`mcp_http` stopping event, set by serve's signal handler), with a clean end of stream, without
    depending on sse-starlette spotting uvicorn's exit: uvicorn's graceful shutdown waits for every open connection."""
    import anyio
    from dockitchen.server import mcp_http

    stopping = threading.Event()

    async def events():
        while True:
            await anyio.sleep(0.05)
            yield {"data": "tick"}

    async def endpoint(scope, receive, send):
        await mcp_http._KeepAliveResponse(events())(scope, receive, send)

    app = mcp_http._PerApp(endpoint, keepalive_s=30, stopping=stopping)
    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        await anyio.sleep(3600)         # the client never leaves
        return {"type": "http.disconnect"}

    async def main():
        threading.Timer(0.3, stopping.set).start()
        with anyio.fail_after(5):
            await app({"type": "http", "method": "GET", "path": "/mcp", "headers": []}, receive, send)

    anyio.run(main)
    assert sent[0]["type"] == "http.response.start"
    assert sent[-1] == {"type": "http.response.body", "body": b"", "more_body": False}


def test_the_sse_exit_hook_mcp_http_overrides_still_exists():
    """0.7.2 server/CLI review: mcp_http's `_KeepAliveResponse` ends an MCP stream at stop by overriding sse-starlette's
    private `_listen_for_exit_signal_with_grace`. Renamed or dropped by an sse-starlette upgrade, the override would go
    dead without a word and a stop would wait on every open MCP stream again: this fails first."""
    import inspect

    import sse_starlette.sse as sse
    from dockitchen.server import mcp_http
    name = "_listen_for_exit_signal_with_grace"
    assert inspect.iscoroutinefunction(getattr(sse.EventSourceResponse, name, None)), f"sse-starlette has no {name}"
    assert f"self.{name}" in inspect.getsource(sse.EventSourceResponse), f"sse-starlette no longer calls {name}"
    assert name in vars(mcp_http._KeepAliveResponse)
