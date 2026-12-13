"""Server-sent events (Step 2.5, Design call 6): `GET /api/events` streams `event: <type>\\ndata: <json>\\n\\n`, and a
`: ping` comment every `PING` seconds when nothing else was sent.

Types: `jobs`, `doc` `{doc}`, `docs`, `templates`, `settings`, `site`, `trust` `{pending}`. Anything in the process
publishes with `publish(type, **data)` (the watcher does, `watch.py`); each open stream has its own bounded queue
(`subscribe`), and a stream that falls behind loses events rather than holding memory. An event never carries a
secret: only names (documents, jobs) and counts.
"""
from __future__ import annotations

import json
import queue
import re
import threading
import time
from typing import Iterator

PING = 15.0         # seconds between pings on a quiet stream
QUEUE = 256         # events one stream may fall behind by
_TYPE = re.compile(r"[a-z][a-z0-9_-]{0,31}")

_subs: list[queue.Queue] = []
_lock = threading.Lock()


def publish(type: str, **data) -> None:
    """Send one event to every open stream."""
    if not _TYPE.fullmatch(type):
        raise ValueError(f"not an event type: {type!r}")
    with _lock:
        subs = list(_subs)
    for q in subs:
        try:
            q.put_nowait((type, data))
        except queue.Full:
            pass


def subscribe() -> queue.Queue:
    q: queue.Queue = queue.Queue(maxsize=QUEUE)
    with _lock:
        _subs.append(q)
    return q


def unsubscribe(q: queue.Queue) -> None:
    with _lock:
        if q in _subs:
            _subs.remove(q)


def encode(type: str, data: dict) -> bytes:
    return f"event: {type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")


def stream(stop: threading.Event) -> Iterator[bytes]:
    """One subscriber's events, a ping when it has been quiet for `PING` seconds, until `stop` is set or the reader
    goes away (the server stops iterating: `finally` unsubscribes)."""
    q = subscribe()
    try:
        yield b": connected\n\n"
        last = time.monotonic()
        while not stop.is_set():
            wait = max(0.0, min(0.5, PING - (time.monotonic() - last)))
            try:
                kind, data = q.get(timeout=wait)
            except queue.Empty:
                if time.monotonic() - last >= PING:
                    last = time.monotonic()
                    yield b": ping\n\n"
                continue
            last = time.monotonic()
            yield encode(kind, data)
    finally:
        unsubscribe(q)
