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
