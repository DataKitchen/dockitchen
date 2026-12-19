# Ported from dataops-testgen testgen/mcp/confirmation.py (Apache-2.0, DataKitchen, Inc.)
"""The person's confirmation for a destructive MCP tool (`admin_delete_account`): `confirm(...)` returns once they
have said yes and raises `MCPUserError` otherwise.

With a client that offers form elicitation, the server asks it (`ServerSession.elicit_form`, a form with one checkbox,
`confirm`, checked by default so Accept alone confirms). Without one, or when the client answers the elicitation with
an error, the first call issues a token and fails with an error carrying it: the assistant shows the question to the
person and, on their yes, calls again with `confirm_token`. A token works once, for the operation it was issued for,
within `TOKEN_TTL_S` seconds. The caller folds who asked into `operation_id` and `scope`, so a token confirms only that
caller's request. A token that reaches the person only through the assistant rules out a delete in a single call, not
an assistant that skips asking.

The pending tokens live in this process's memory: a restart drops them, and the person is asked again.
"""
from __future__ import annotations

import logging
import secrets
import threading
import time
from dataclasses import dataclass
from enum import StrEnum

from mcp.shared.exceptions import McpError

from dockitchen.server.mcp_errors import MCPUserError

LOG = logging.getLogger("dockitchen.server.mcp")

TOKEN_TTL_S = 300
FORM = {"type": "object",
        "properties": {"confirm": {"type": "boolean", "default": True, "title": "Confirm",
                                   "description": "Go ahead with the deletion."}},
        "required": ["confirm"]}

_clock = time.monotonic        # tests move it


@dataclass(frozen=True, slots=True)
class _Pending:
    operation_id: str
    scope: str
    expires_at: float


class _Redemption(StrEnum):
    CONFIRMED = "confirmed"
    CHANGED = "changed"
    REFUSED = "refused"


_pending: dict[str, _Pending] = {}
_pending_lock = threading.Lock()


def _drop_expired(now: float) -> None:
    for token in [token for token, p in _pending.items() if p.expires_at <= now]:
        del _pending[token]


def _issue_token(operation_id: str, scope: str) -> str:
    now = _clock()
    token = secrets.token_urlsafe(16)
    with _pending_lock:
        _drop_expired(now)
        _pending[token] = _Pending(operation_id, scope, now + TOKEN_TTL_S)
    return token


def _redeem_token(token: str, operation_id: str, scope: str) -> _Redemption:
    """Consume `token` and say whether it confirms this operation. A live token issued for another operation in the
    same `scope` is CHANGED: the request acts on the same thing, but it is no longer what was confirmed."""
    now = _clock()
    with _pending_lock:
        _drop_expired(now)
        pending = _pending.pop(token, None)
    if pending is None:
        return _Redemption.REFUSED
    if pending.operation_id == operation_id:
        return _Redemption.CONFIRMED
    if pending.scope == scope:
        return _Redemption.CHANGED
    return _Redemption.REFUSED


def _supports_form_elicitation(session) -> bool:
    params = getattr(session, "client_params", None)
    capability = params.capabilities.elicitation if params is not None else None
    if capability is None:
        return False
    # A capability naming neither mode predates the modes and means form.
    return getattr(capability, "form", None) is not None or getattr(capability, "url", None) is None


async def confirm(session, *, operation_id: str, scope: str, prompt: str, token: str | None,
                  related_request_id=None) -> None:
    """Return once the person has confirmed `operation_id`; raise `MCPUserError` otherwise (nothing done).

    `session` is the MCP `ServerSession` of the call; `prompt` the question naming what is deleted; `scope` what the
    operation acts on (a token issued for another operation in the same scope is refused as a change); `token` the
    `confirm_token` the caller sent, if any. `related_request_id` routes the elicitation on the call's own stream."""
    if token is not None:
        redemption = _redeem_token(token, operation_id, scope)
        if redemption == _Redemption.CHANGED:
            raise MCPUserError("Nothing was deleted. What this request would delete changed after the person was asked "
                               "to confirm it. Call again without `confirm_token` to ask them again.")
        if redemption == _Redemption.REFUSED:
            raise MCPUserError("Nothing was deleted. The confirmation token is invalid, expired, already used, or was "
                               "issued for a different request. Call again without `confirm_token` to get a new one.")
        return

    if _supports_form_elicitation(session):
        try:
            answer = await session.elicit_form(prompt, FORM, related_request_id)
        except McpError as error:
            # The client offered elicitation but answered with an error: a token still lets the person confirm.
            LOG.warning("MCP elicitation failed, falling back to a confirmation token: %s", error.error.message)
        else:
            if answer.action != "accept":
                raise MCPUserError("The person did not confirm. Nothing was deleted.")
            if (answer.content or {}).get("confirm") is not True:      # fail closed: missing or falsy is no
                raise MCPUserError("The person accepted with the confirmation box cleared. Nothing was deleted.")
            return

    issued = _issue_token(operation_id, scope)
    raise MCPUserError(
        f"Confirmation required. Nothing was deleted.\n\n{prompt}\n\n"
        "Show this to the person and ask whether to go ahead. If they confirm, call this tool again with the same "
        f"arguments and `confirm_token` set to `{issued}`. The token works once and expires in "
        f"{TOKEN_TTL_S // 60} minutes.")
