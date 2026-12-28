"""Step 2.6 M2, Task 31: the admin MCP tools on a team server (`server/mcp_admin.py`, `server/mcp_confirm.py`).

An admin's token lists the 43 tools and four `admin_*` ones; a user's lists the 43 and is refused an admin tool by
name ("<tool> needs the admin role"), audited as `denied`. The role is read from the database on every call, so a
role change takes effect on the next one. Every operation goes through `admin_ops` (its last-admin lock, its audit rows
naming actor and target). `admin_delete_account` is confirmed by the person: by elicitation when the client offers it,
else by a token returned in the first call's error, good once, for that account and caller, for 300 seconds. Every
result names the instance, errors included."""
from __future__ import annotations

import asyncio
import re
import time

import pytest
from sqlalchemy import select

from dockitchen import portable
from dockitchen.server import admin_ops, mcp_http
from dockitchen.server.models import Account, AuditRecord

from .harness import OWNER_EMAIL
from .mcp_helpers import sdk_session
from .test_admin import BOSS, BOSS_PW, USER, account, actions, add, db, mcp

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

ADMIN_TOOLS = {"admin_list_accounts", "admin_approve_request", "admin_disable_account", "admin_delete_account"}
OTHER = "other@example.org"
TOKEN_RE = re.compile(r"`confirm_token` set to `([^`]+)`")


def run(coro):
    return asyncio.run(coro)


async def _names(url, token, **kw) -> list[str]:
    async with sdk_session(url, token, verify=False, **kw) as (session, _):
        return [t.name for t in (await session.list_tools()).tools]


async def _call(url, token, name, arguments, **kw):
    async with sdk_session(url, token, verify=False, **kw) as (session, _):
        return await session.call_tool(name, arguments)


def call(srv, token, name, **arguments):
    return run(_call(srv["url"], token, name, arguments))


def denied_rows(srv) -> list[AuditRecord]:
    with db(srv) as d:
        return list(d.scalars(select(AuditRecord).where(AuditRecord.action == "denied")))


def test_user_token_denied_admin_tool(served_team):
    srv = served_team()
    user = add(srv)
    token = srv["pat"](user)
    names = run(_names(srv["url"], token))
    assert len(names) == 43 and not [n for n in names if n.startswith("admin_")]
    res = call(srv, token, "admin_list_accounts")
    assert res.isError
    assert res.structuredContent["error"] == "admin_list_accounts needs the admin role"
    assert res.structuredContent["instance"] == "team"
    (row,) = [r for r in denied_rows(srv) if r.fields.get("tool") == "admin_list_accounts"]
    assert row.user_id == user.user_id and row.fields["via"] == "mcp"


def test_admin_tools_listed_for_admin_only(served_team):
    srv = served_team()
    names = run(_names(srv["url"], srv["pat"]()))
    assert len(names) == 47 and ADMIN_TOOLS <= set(names)
    res = call(srv, srv["pat"](), "admin_list_accounts")
    assert not res.isError, res.content
    out = res.structuredContent
    assert out["instance"] == "team"
    assert OWNER_EMAIL in [a["email"] for a in out["accounts"]]
    assert not [k for a in out["accounts"] for k in a if "hash" in k or "secret" in k]


def test_role_change_takes_effect_on_next_call(served_team):
    srv = served_team()
    boss = add(srv, BOSS, password=BOSS_PW, enrolled=True)
    token = srv["pat"](boss)

    async def go():
        async with sdk_session(srv["url"], token, verify=False) as (session, _):
            assert len((await session.list_tools()).tools) == 43
            with db(srv) as d:
                admin_ops.set_role(d, d.get(Account, srv["owner"].id), boss.id, "admin")
            assert len((await session.list_tools()).tools) == 47
            assert not (await session.call_tool("admin_list_accounts", {})).isError
            with db(srv) as d:
                admin_ops.set_role(d, d.get(Account, srv["owner"].id), boss.id, "user")
            assert len((await session.list_tools()).tools) == 43
            res = await session.call_tool("admin_list_accounts", {})
            assert res.isError and "needs the admin role" in res.structuredContent["error"]

    run(go())


def _token_of(res) -> str:
    assert res.isError, res.content
    m = TOKEN_RE.search(res.structuredContent["error"])
    assert m, res.structuredContent["error"]
    return m.group(1)


def test_delete_requires_confirmation(served_team, monkeypatch):
    srv = served_team()
    a = add(srv)
    b = add(srv, OTHER)
    owner = srv["pat"]()
    first = call(srv, owner, "admin_delete_account", account=a.user_id)
    assert first.structuredContent["instance"] == "team"
    assert "Nothing was deleted" in first.structuredContent["error"]
    t1 = _token_of(first)
    assert account(srv, USER) is not None
    # a token issued for another account
    res = call(srv, owner, "admin_delete_account", account=b.user_id, confirm_token=t1)
    assert res.isError and "Nothing was deleted" in res.structuredContent["error"]
    assert account(srv, OTHER) is not None
    # that token, now used, no longer confirms the account it was issued for
    res = call(srv, owner, "admin_delete_account", account=a.user_id, confirm_token=t1)
    assert res.isError and account(srv, USER) is not None
    # a fresh token deletes it (the account named by email this time)
    t2 = _token_of(call(srv, owner, "admin_delete_account", account=USER))
    res = call(srv, owner, "admin_delete_account", account=a.user_id, confirm_token=t2)
    assert not res.isError, res.content
    assert res.structuredContent == {"deleted": a.user_id, "instance": "team", "tool_set": mcp_http.tool_set()}
    assert account(srv, USER) is None
    (row,) = actions(srv, "account_deleted")
    assert row.user_id == srv["owner"].user_id and row.fields["target"] == a.user_id
    # a token past its 300 seconds
    from dockitchen.server import mcp_confirm
    t3 = _token_of(call(srv, owner, "admin_delete_account", account=b.user_id))
    real = time.monotonic
    monkeypatch.setattr(mcp_confirm, "_clock", lambda: real() + mcp_confirm.TOKEN_TTL_S + 1)
    res = call(srv, owner, "admin_delete_account", account=b.user_id, confirm_token=t3)
    assert res.isError and account(srv, OTHER) is not None


def test_delete_self_refused_before_asking(served_team):
    srv = served_team()
    add(srv, BOSS, role="admin", password=BOSS_PW, enrolled=True)
    res = call(srv, srv["pat"](), "admin_delete_account", account=OWNER_EMAIL)
    assert res.isError and "another admin" in res.structuredContent["error"]
    assert not TOKEN_RE.search(res.structuredContent["error"])
    assert account(srv, OWNER_EMAIL) is not None


def _elicit(answer):
    import mcp.types as types
    asked = []

    async def callback(_ctx, params):
        asked.append(params)
        return types.ElicitResult(**answer)

    return callback, asked


def test_delete_elicitation_decline_keeps_account(served_team):
    srv = served_team()
    a = add(srv)
    callback, asked = _elicit({"action": "decline"})
    res = run(_call(srv["url"], srv["pat"](), "admin_delete_account", {"account": a.user_id},
                    elicitation_callback=callback))
    assert len(asked) == 1 and a.user_id in asked[0].message
    assert res.isError and res.structuredContent["instance"] == "team"
    assert "did not confirm" in res.structuredContent["error"]
    assert not TOKEN_RE.search(res.structuredContent["error"])
    assert account(srv, USER) is not None
    assert not actions(srv, "account_deleted")


def test_delete_elicitation_accept_deletes(served_team):
    srv = served_team()
    a = add(srv)
    callback, asked = _elicit({"action": "accept", "content": {"confirm": True}})
    res = run(_call(srv["url"], srv["pat"](), "admin_delete_account", {"account": a.user_id},
                    elicitation_callback=callback))
    assert len(asked) == 1
    assert not res.isError, res.content
    assert account(srv, USER) is None
    # accepted with the box cleared: nothing is deleted
    b = add(srv, OTHER)
    callback, _ = _elicit({"action": "accept", "content": {"confirm": False}})
    res = run(_call(srv["url"], srv["pat"](), "admin_delete_account", {"account": b.user_id},
                    elicitation_callback=callback))
    assert res.isError and account(srv, OTHER) is not None


def test_admin_approve_and_disable_over_mcp(served_team):
    srv = served_team()
    pending = add(srv, approved=False)
    pat = srv["pat"](pending)
    assert mcp(srv, pat).status_code == 403
    owner = srv["pat"]()
    listed = call(srv, owner, "admin_list_accounts", state="pending").structuredContent
    assert [r["email"] for r in listed["accounts"]] == [USER]
    res = call(srv, owner, "admin_approve_request", account=USER, user_id="una")
    assert not res.isError, res.content
    out = res.structuredContent
    assert out["instance"] == "team"
    assert (out["account"]["user_id"], out["account"]["state"], out["account"]["role"]) == ("una", "active", "user")
    assert mcp(srv, pat).status_code == 200
    (row,) = actions(srv, "account_approved")
    assert row.user_id == srv["owner"].user_id and row.fields["target"] == "una"
    res = call(srv, owner, "admin_approve_request", account="una")
    assert res.isError and res.structuredContent["error"] == "only a pending request can be approved"
    assert res.structuredContent["instance"] == "team"
    res = call(srv, owner, "admin_disable_account", account="una")
    assert not res.isError, res.content
    r = mcp(srv, pat)
    assert r.status_code == 403 and r.json() == {"error": "account not active"}
    assert account(srv, USER).state == "disabled"
    res = call(srv, owner, "admin_disable_account", account="nobody@example.org")
    assert res.isError and res.structuredContent["error"] == "no such account"


def test_admin_tool_arguments_checked(served_team):
    srv = served_team()
    owner = srv["pat"]()
    res = call(srv, owner, "admin_list_accounts", state="gone")
    assert res.isError and "arguments.state" in res.structuredContent["error"]
    res = call(srv, owner, "admin_disable_account", account="una\x00")
    assert res.isError and "NUL" in res.structuredContent["error"]
    res = call(srv, owner, "admin_disable_account")
    assert res.isError and "account" in res.structuredContent["error"]
    assert res.structuredContent["instance"] == "team"


def test_last_admin_cannot_be_disabled_over_mcp(served_team):
    srv = served_team()
    res = call(srv, srv["pat"](), "admin_disable_account", account=OWNER_EMAIL)
    assert res.isError and res.structuredContent["error"] == admin_ops.LAST_ADMIN
    assert account(srv, OWNER_EMAIL).state == "active"


def test_delete_elicitation_accept_without_confirm_is_no(served_team):
    """Fail closed: an accept whose content has no `confirm` key deletes nothing."""
    srv = served_team()
    a = add(srv)
    callback, asked = _elicit({"action": "accept", "content": {}})
    res = run(_call(srv["url"], srv["pat"](), "admin_delete_account", {"account": a.user_id},
                    elicitation_callback=callback))
    assert len(asked) == 1
    assert res.isError and "Nothing was deleted" in res.structuredContent["error"]
    assert account(srv, USER) is not None


def test_delete_token_of_another_admin_refused(served_team):
    srv = served_team()
    a = add(srv)
    boss = add(srv, BOSS, role="admin", password=BOSS_PW, enrolled=True)
    t = _token_of(call(srv, srv["pat"](), "admin_delete_account", account=a.user_id))
    res = call(srv, srv["pat"](boss), "admin_delete_account", account=a.user_id, confirm_token=t)
    assert res.isError and "Nothing was deleted" in res.structuredContent["error"]
    assert account(srv, USER) is not None


def test_delete_token_refused_after_target_changed(served_team):
    srv = served_team()
    a = add(srv)
    owner = srv["pat"]()
    t = _token_of(call(srv, owner, "admin_delete_account", account=a.user_id))
    with db(srv) as d:
        admin_ops.disable(d, d.get(Account, srv["owner"].id), a.id)
    res = call(srv, owner, "admin_delete_account", account=a.user_id, confirm_token=t)
    assert res.isError and "changed after the person was asked" in res.structuredContent["error"]
    assert account(srv, USER) is not None


def test_unexpected_value_error_is_neutral(served_team, monkeypatch):
    """Only an AdminError's message reaches the client; any other ValueError is the neutral error."""
    from dockitchen.server import mcp_errors

    def boom(*_a, **_k):
        raise ValueError("internal detail /var/secret")
    srv = served_team()
    monkeypatch.setattr(admin_ops, "list_accounts", boom)
    res = call(srv, srv["pat"](), "admin_list_accounts")
    assert res.isError and res.structuredContent["error"] == mcp_errors.NEUTRAL
    assert res.structuredContent["instance"] == "team"


def test_account_email_matched_case_insensitively(served_team):
    srv = served_team()
    add(srv, approved=False)
    res = call(srv, srv["pat"](), "admin_approve_request", account=USER.upper())
    assert not res.isError, res.content
    assert account(srv, USER).state == "active"
