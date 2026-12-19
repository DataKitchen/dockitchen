# Ported from dataops-testgen testgen/mcp/workers.py (Apache-2.0, DataKitchen, Inc.)
"""Run the MCP's synchronous handler code (a tool call, a token check) on worker threads, bounded by one limit."""
from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any, TypeVar

import anyio

from dockitchen.server.db import POOL_MAX_OVERFLOW, POOL_SIZE

T = TypeVar("T")


@functools.cache
def limiter() -> anyio.CapacityLimiter:
    """At most this many MCP handlers on threads at once: the database pool's size and overflow (15)."""
    return anyio.CapacityLimiter(POOL_SIZE + POOL_MAX_OVERFLOW)


async def run_on_worker_thread(fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """Call `fn` on a worker thread once the limiter has room, and return its result. The caller's context (which
    carries the authenticated account) is copied to the thread."""
    async with limiter():
        return await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs))
