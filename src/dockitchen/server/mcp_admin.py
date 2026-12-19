"""The admin MCP tools on a team server (Task 31): four `admin_*` tools over `admin_ops`, listed and callable only for an
account whose role, read from the database on this call, is `admin`. A single-user server offers none.

Each tool is a plain function under a decorator (`admin_tool`) that registers it and checks the role. Every rule (the actor is an active admin, the last
admin, no acting on oneself, what may be approved or disabled) is `admin_ops`'s, which also writes the audit row naming
the actor and the target; nothing here decides one. `server/mcp_http.py` lists these for an admin only and refuses an
`admin_*` call from anyone else before it reaches `call` (audited as `denied`); `call` checks the role again.

An `account` argument is a user id or an email. `admin_delete_account` is confirmed by the person first
(`mcp_confirm`): by elicitation when the client offers it, else by a token returned in the first call's error. Every
result names the instance, errors included; an `AdminError` (or a refused field) becomes an `MCPUserError` carrying its
message.
"""
from __future__ import annotations

import logging
import uuid
from typing import Callable

from sqlalchemy import func, or_, select

from dockitchen import mcp_tools
from dockitchen.engine.templates_lib import check_schema
from dockitchen.server import admin_ops, audit, mcp_confirm, workers
from dockitchen.server.mcp_errors import MCPPermissionDenied, MCPUserError
from dockitchen.server.models import Account
from dockitchen.server.verifier import CallingAccount

LOG = logging.getLogger("dockitchen.server.mcp")

PREFIX = "admin_"
NEEDS_ADMIN = "{name} needs the admin role"
EMAIL_MAX = 320

A_ACCOUNT = {"type": "string", "minLength": 1, "maxLength": EMAIL_MAX,
             "description": "the account: its user id or its email"}
A_USER_ID = {"type": "string", "pattern": r"^[a-z0-9][a-z0-9._-]{0,63}$",
             "description": "a new user id for the account (lowercase letters, digits, '.', '_' and '-')"}
A_STATE = {"type": "string", "enum": list(admin_ops.STATES), "description": "only accounts in this state"}
A_TOKEN = {"type": "string", "pattern": r"^[A-Za-z0-9_-]{1,64}$",
           "description": "the token an earlier call's error gave, once the person has confirmed"}

TOOLS: dict[str, dict] = {}
_RUN: dict[str, Callable] = {}


def _obj(properties: dict, required: tuple[str, ...] = ()) -> dict:
    out = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        out["required"] = list(required)
    return out


def admin_tool(name: str, description: str, schema: dict, *, read_only: bool):
    """Register `fn` as the admin tool `name`, run only for a caller whose role is `admin`."""
    def register(fn):
        def checked(who: CallingAccount, *args, **kwargs):
            if who is None or who.role != "admin":
                raise MCPPermissionDenied(NEEDS_ADMIN.format(name=name))
            return fn(who, *args, **kwargs)
        TOOLS[name] = {"name": name, "description": description, "inputSchema": schema,
                       "annotations": {"readOnlyHint": read_only}}
        _RUN[name] = checked
        return checked
    return register


def listing() -> list[dict]:
    """`tools/list`'s entries for the admin tools, shaped as `mcp_tools.listing(versioned=True)`'s."""
    return [{**t, "annotations": dict(t["annotations"])} for t in TOOLS.values()]


# ---- helpers (run on a worker thread, in one database session)

def _actor(d, who: CallingAccount) -> Account:
    try:
        me = d.get(Account, uuid.UUID(who.id))
    except ValueError:
        me = None
    if me is None:
        raise admin_ops.NotAdmin(admin_ops.NOT_ADMIN)
    return admin_ops._actor(d, me)          # the active-admin check is admin_ops's, against the row as it is now


def _account(d, value: str) -> Account:
    """The account named by user id or email; NotFound otherwise."""
    value = value.strip()
    # Every write lowercases an email (accounts.create, google.verify_id_token); lower() on both sides keeps it so regardless.
    acct = d.scalar(select(Account).where(or_(Account.user_id == value,
                                              func.lower(Account.email) == value.lower())))
    if acct is None:
        raise admin_ops.NotFound("no such account")
    return acct


def _row(d, acct: Account) -> dict:
    return admin_ops.account_row(d, acct).record()


# ---- the tools

@admin_tool("admin_list_accounts",
            "List the server's accounts (admin only): each one's user id, email, name, sign-in method, role, state "
            "(pending, active or disabled), who approved it, when it last signed in and how many live tokens it has. "
            "Pending requests to join come first. Give `state` for only those accounts.",
            _obj({"state": A_STATE}), read_only=True)
def admin_list_accounts(who: CallingAccount, d, arguments: dict) -> dict:
    _actor(d, who)
    return {"accounts": [r.record() for r in admin_ops.list_accounts(d, state=arguments.get("state"))]}


@admin_tool("admin_approve_request",
            "Approve a pending request to join (admin only): the account becomes an active user, approved by you. "
            "Give `user_id` to rename it first.",
            _obj({"account": A_ACCOUNT, "user_id": A_USER_ID}, ("account",)), read_only=False)
def admin_approve_request(who: CallingAccount, d, arguments: dict) -> dict:
    me = _actor(d, who)
    acct = admin_ops.approve(d, me, _account(d, arguments["account"]).id, arguments.get("user_id"))
    return {"account": _row(d, acct)}


@admin_tool("admin_disable_account",
            "Disable an account (admin only): it can no longer sign in, and its sessions, personal access tokens and "
            "OAuth tokens end at once. The last admin, or your own account, cannot be disabled.",
            _obj({"account": A_ACCOUNT}, ("account",)), read_only=False)
def admin_disable_account(who: CallingAccount, d, arguments: dict) -> dict:
    me = _actor(d, who)
    acct = _account(d, arguments["account"])
    admin_ops.disable(d, me, acct.id)
    return {"account": _row(d, d.get(Account, acct.id, populate_existing=True))}


@admin_tool("admin_delete_account",
            "Delete an account (admin only), once the person confirms: its sessions and tokens go with it; the audit "
            "log and its jobs keep its user id. The last admin, or your own account, cannot be deleted. A client "
            "that cannot ask the person gets an error carrying a token: show the question to the person and, if they "
            "say yes, call again with the same arguments and `confirm_token`.",
            _obj({"account": A_ACCOUNT, "confirm_token": A_TOKEN}, ("account",)), read_only=False)
def admin_delete_account(who: CallingAccount, d, arguments: dict) -> dict:
    """Phase one of a delete: what would be deleted, for the question (`mcp_confirm`). `call` deletes once confirmed."""
    me = _actor(d, who)
    acct = _account(d, arguments["account"])
    if acct.id == me.id:
        raise admin_ops.AdminError(admin_ops.SELF.format(what="delete"))
    return {"target": acct.id, "user_id": acct.user_id, "email": acct.email, "role": acct.role, "state": acct.state}


def _delete(who: CallingAccount, d, target: uuid.UUID) -> dict:
    me = _actor(d, who)
    acct = d.get(Account, target, populate_existing=True)
    if acct is None:
        raise admin_ops.NotFound("no such account")
    user_id = acct.user_id
    admin_ops.delete(d, me, acct.id)
    return {"deleted": user_id}


# ---- the entry point

def _translate(fn, *args):
    """Run `fn` in a fresh database session; `admin_ops`' refusals become user errors with their message."""
    try:
        return fn(*args)
    except admin_ops.NotAdmin as e:
        raise MCPPermissionDenied(str(e)) from None
    except admin_ops.NotFound:
        raise MCPUserError("no such account") from None
    except admin_ops.AdminError as e:      # only its message is safe to show; any other error is the neutral one
        raise MCPUserError(str(e)) from None


def _in_session(sessionmaker, fn, who, *args):
    def work():
        with sessionmaker() as d:
            return _translate(fn, who, d, *args)
    return work


async def call(name: str, arguments: dict, who: CallingAccount, sessionmaker, session, *, instance: str,
               related_request_id=None) -> dict:
    """Run admin tool `name` for `who`: a tool result naming `instance`. Raises `MCPUserError` (the role refused is
    `MCPPermissionDenied`, audited as `denied`) for anything refused; nothing has changed then. `session` is the MCP
    `ServerSession` (a delete asks the person through it)."""
    if name not in TOOLS:
        raise MCPUserError(f"unknown tool: {name}")
    if who is None or who.role != "admin":
        await workers.run_on_worker_thread(
            lambda: audit.record_denied(sessionmaker, who, reason="admin tool without the admin role", tool=name,
                                        via="mcp"))
        raise MCPPermissionDenied(NEEDS_ADMIN.format(name=name))
    arguments = arguments or {}
    errs = check_schema(arguments, TOOLS[name]["inputSchema"], "arguments")
    errs += [f"arguments.{k}: may not hold a NUL character" for k, v in arguments.items()
             if isinstance(v, str) and "\x00" in v]
    if errs:
        raise MCPUserError("; ".join(errs))
    LOG.info("admin tool %s called by %s", name, who.user_id)
    out = await workers.run_on_worker_thread(_in_session(sessionmaker, _RUN[name], who, arguments))
    if name == "admin_delete_account":
        target = out["target"]
        await mcp_confirm.confirm(
            session, operation_id=f"delete:{target}:{out['role']}:{out['state']}:by:{who.id}",
            scope=f"delete:{target}:by:{who.id}", token=arguments.get("confirm_token"),
            related_request_id=related_request_id,
            prompt=(f"Delete the account {out['user_id']} ({out['email']}, {out['role']}, {out['state']}) on "
                    f"{instance}? Its sessions and tokens end; the audit log keeps its user id. This cannot be "
                    "undone."))
        out = await workers.run_on_worker_thread(_in_session(sessionmaker, _delete, who, target))
    return mcp_tools.result({**out, "instance": instance})
