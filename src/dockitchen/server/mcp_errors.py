# Ported from dataops-testgen testgen/mcp/exceptions.py (Apache-2.0, DataKitchen, Inc.)
"""The MCP's error boundary. `MCPUserError` (and its subclasses) carry a safe message the person sees as an `isError`
tool result. Anything else is unexpected: its traceback is logged and the client gets a neutral message, so no
internal detail (a path, a query, a token) leaves the server in an error."""
from __future__ import annotations

import functools
import logging

LOG = logging.getLogger("dockitchen.server.mcp")

NEUTRAL = "An unexpected error occurred on the server."


class MCPUserError(Exception):
    """A safe, user-facing error: `str(e)` is the tool result's text."""


class MCPPermissionDenied(MCPUserError):
    """The account's role does not allow this tool."""


def error_result(message: str) -> dict:
    """An `isError` tool result holding `message` as its object's `error`."""
    from dockitchen import mcp_tools
    return mcp_tools.result({"error": message, "code": 2})


def mcp_error_handler(fn):
    """Wrap an async MCP handler: `MCPUserError` becomes an error result with its message, any other exception a
    logged traceback and an error result with `NEUTRAL`."""
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except MCPUserError as e:
            return error_result(str(e))
        except Exception:       # noqa: BLE001 - the boundary: never let an internal error reach the client
            LOG.exception("unhandled error in MCP handler %s", fn.__name__)
            return error_result(NEUTRAL)
    return wrapper
