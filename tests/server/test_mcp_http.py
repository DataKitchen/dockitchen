"""Step 2.6 M1, Task 19: the MCP over streamable HTTP at /mcp, behind OAuth access tokens, running jobs through the
server's executor, with the skill text served by the server.

Every test runs a real `served` instance (uvicorn in a thread, embedded Postgres, the fake backend) and reaches it
over HTTP: the `mcp` SDK client where the client's view matters, raw HTTP where the status line and headers do."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import select, update

from dockitchen import __version__, jobs, mcp_tools, portable
from dockitchen.server import accounts, mcp_http
from dockitchen.server.busy import BudgetExceeded
from dockitchen.server.models import Account, Job
from dockitchen.server.oauth.models import OAuth2Token
from dockitchen.server.verifier import CallingAccount
from server.mcp_helpers import ACCEPT, Raw, VersionedRaw, sdk_session, token_for
from server.conftest import OWNER_PASSWORD

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

DRAFT = "## Intro\n\nA new draft.\n\n## FAQ\n\nQ and A.\n"
USER_PASSWORD = "another horse battery"


def add_user(s: dict, email: str = "pat@example.com", name: str = "Pat Doe", role: str = "user") -> Account:
    with s["app"].state.sessionmaker() as db:
        return accounts.create(db, email, name, "password", role, password=USER_PASSWORD, approved_by="owner")


def set_state(s: dict, account_id, state: str) -> None:
    with s["app"].state.sessionmaker() as db:
        db.execute(update(Account).where(Account.id == account_id).values(state=state))
        db.commit()


def raw_post(url: str, body, token: str | None = None, **headers) -> httpx.Response:
    h = {"Accept": ACCEPT, "Content-Type": "application/json", **headers}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return httpx.post(url + "/mcp", content=json.dumps(body), headers=h, timeout=30)


INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}


def run(coro):
    return asyncio.run(coro)


def answers(responses):
    with open(responses, "w") as f:
        json.dump([f"<text>{DRAFT}</text>"] * 4, f)


# ---- authentication

def test_anonymous_call_401_with_resource_metadata(served):
    s = served()
    url = s["url"]
    r = raw_post(url, INIT)
    assert r.status_code == 401
    header = r.headers["www-authenticate"]
    assert header.startswith("Bearer ")
    meta = f"{url}/.well-known/oauth-protected-resource/mcp"
    assert f'resource_metadata="{meta}"' in header
    doc = httpx.get(meta).json()        # Task 18's route, the only one
    assert doc["resource"] == url + "/mcp" and doc["authorization_servers"] == [url]
    for bad in ("not-a-jwt", "dkp_default_abcdef"):       # a bad token, and a personal token (stub: none valid yet)
        r = raw_post(url, INIT, token=bad)
        assert r.status_code == 401 and f'resource_metadata="{meta}"' in r.headers["www-authenticate"]


def test_list_tools_requires_token(served):
    s = served()
    url = s["url"]
    r = raw_post(url, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert r.status_code == 401
    raw = Raw(url, token_for(s))
    try:
        raw.initialize()
        names = [t["name"] for t in raw.request("tools/list")["result"]["tools"]]
        assert names == list(mcp_tools.TOOLS)
        raw.token = None                        # the same session, no token: refused
        assert raw.post({"jsonrpc": "2.0", "id": 9, "method": "tools/list"}).status_code == 401
    finally:
        raw.close()


def test_admin_tools_listed_only_for_admins(served, monkeypatch):
    s = served()
    user = add_user(s)
    fake = {"name": "admin_list_accounts", "description": "Every account.", "inputSchema": {"type": "object"},
            "annotations": {"readOnlyHint": True}}
    real = mcp_tools.listing
    monkeypatch.setattr(mcp_tools, "listing", lambda versioned=False: [*real(versioned), fake])

    async def names(token):
        async with sdk_session(s["url"], token) as (session, _):
            return [t.name for t in (await session.list_tools()).tools]
    assert "admin_list_accounts" in run(names(token_for(s)))
    assert "admin_list_accounts" not in run(names(token_for(s, user.id)))
    # and the role is checked at call time, against the account read on this request
    monkeypatch.setitem(mcp_tools.TOOLS, "admin_list_accounts", mcp_tools.TOOLS["claims"])
    raw = Raw(s["url"], token_for(s, user.id))
    try:
        raw.initialize()
        r = raw.tool("admin_list_accounts")
        assert r["isError"] and "admin role" in r["structuredContent"]["error"]
    finally:
        raw.close()


def test_initialize_reports_version_and_instructions(served):
    s = served("team")
    from importlib import resources
    skill = resources.files("dockitchen").joinpath("data/agents/SKILL.md").read_text()
    body = skill.split("\n---", 1)[1]

    async def go():
        async with sdk_session(s["url"], token_for(s)) as (_, init):
            return init
    init = run(go())
    assert init.serverInfo.version == __version__
    assert init.serverInfo.name == "dockitchen-team"
    assert "instance 'team'" in init.instructions and __version__ in init.instructions
    assert "job_status" in init.instructions
    assert "# DocKitchen" in init.instructions and body.strip()[:200] in init.instructions
    assert "name: dockitchen" not in init.instructions      # the front matter is dropped


def test_every_result_names_instance(served, monkeypatch):
    s = served("team")

    async def go():
        async with sdk_session(s["url"], token_for(s)) as (session, _):
            return [await session.call_tool(name, args) for name, args in
                    (("list_documents", {}), ("status", {"doc": "draft-ready"}), ("status", {"doc": "nope"}),
                     ("status", {"doc": "--yes"}), ("claims", {}))]
    results = run(go())
    assert [r.isError for r in results] == [False, False, True, True, False]

    # the server's own error results name it too: an admin tool asked by a user, a requester the account cannot be,
    # an unexpected error, and (in process, below) a call with no account at all
    monkeypatch.setitem(mcp_tools.TOOLS, "admin_list_accounts", mcp_tools.TOOLS["claims"])
    user = add_user(s)
    blank = add_raw_account(s, user_id="---", email="blank@example.com")

    def one(account_id, name, **args):
        raw = Raw(s["url"], token_for(s, account_id))
        try:
            raw.initialize()
            return raw.tool(name, **args)
        finally:
            raw.close()
    denied = one(user.id, "admin_list_accounts")
    assert denied["isError"] and "admin role" in denied["structuredContent"]["error"]
    refused = one(blank.id, "claims")
    assert refused["isError"] and "cannot run" in refused["structuredContent"]["error"]

    def boom(*a, **k):
        raise RuntimeError("internal detail /secret/path")
    monkeypatch.setattr(mcp_tools, "call", boom)
    crashed = one(s["owner"].id, "claims")
    assert crashed["isError"] and "/secret/path" not in json.dumps(crashed)
    monkeypatch.undo()

    srv = mcp_http.build_server(s["cfg"], s["app"].state.executor)
    import mcp.types as types
    req = types.CallToolRequest(params=types.CallToolRequestParams(name="claims", arguments={}))
    anonymous = run(srv.request_handlers[types.CallToolRequest](req)).root
    assert anonymous.isError and "signed-in account" in anonymous.structuredContent["error"]

    as_dicts = [r.model_dump() for r in results] + [denied, refused, crashed, anonymous.model_dump()]
    for r in as_dicts:
        assert r["structuredContent"]["instance"] == "team", r
        assert json.loads(r["content"][0]["text"])["instance"] == "team", r


def add_raw_account(s: dict, user_id: str, email: str, name: str = "Blank") -> Account:
    """An active account written straight to the table, bypassing `accounts.create`'s id rule (an older or imported
    row)."""
    with s["app"].state.sessionmaker() as db:
        acct = Account(user_id=user_id, email=email, name=name, method="password", role="user", state="active")
        db.add(acct)
        db.commit()
        return acct


def test_bad_origin_refused(served):
    s = served()
    url = s["url"]
    token = token_for(s)
    assert raw_post(url, INIT, token=token, Origin="https://evil.example").status_code == 403
    assert raw_post(url, INIT, token=token, **{"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert httpx.options(url + "/mcp", headers={"Authorization": f"Bearer {token}"}).status_code == 403
    assert raw_post(url, INIT, token=token, Origin=url).status_code == 200        # its own origin is fine
    assert raw_post(url, INIT, token=token).status_code == 200                    # Claude Code sends none


def test_failed_bearer_rate_limited(served):
    s = served()
    url = s["url"]
    good = token_for(s)
    for _ in range(3):
        assert raw_post(url, INIT).status_code == 401           # no bearer at all: discovery, not counted
    for i in range(mcp_http.BEARER_FAILURES):
        assert raw_post(url, INIT, token=f"guess-{i}").status_code == 401, i
    r = raw_post(url, INIT, token="guess-again")
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    assert raw_post(url, INIT, token=good).status_code == 429   # the address waits, whatever it sends
    s["app"].state.mcp_bearer_limiter.reset()
    assert raw_post(url, INIT, token=good).status_code == 200


def test_disabled_account_next_call_403(served):
    """Deviation from the brief's name (`..._401`), accepted by the controller: a live token whose account is no
    longer active gets 403 (signing in again cannot help); a bad, revoked or expired token gets 401."""
    s = served()
    user = add_user(s)
    raw = Raw(s["url"], token_for(s, user.id))
    try:
        raw.initialize()
        assert raw.tool("claims")["isError"] is False
        set_state(s, user.id, "disabled")
        r = raw.post({"jsonrpc": "2.0", "id": 50, "method": "tools/call", "params": {"name": "claims"}})
        assert r.status_code == 403 and r.json() == {"error": "account not active"}
        assert "www-authenticate" not in r.headers
        set_state(s, user.id, "active")
        assert raw.tool("claims")["isError"] is False             # no cached refusal either
        with s["app"].state.sessionmaker() as db:                  # revoke every token: 401 on the next call
            db.execute(update(OAuth2Token).values(access_revoked_at=1))
            db.commit()
        r = raw.post({"jsonrpc": "2.0", "id": 51, "method": "tools/call", "params": {"name": "claims"}})
        assert r.status_code == 401 and "resource_metadata" in r.headers["www-authenticate"]
    finally:
        raw.close()
    set_state(s, user.id, "pending")                       # a pending account: 403 too
    with s["app"].state.sessionmaker() as db:
        acct = db.get(Account, user.id)
    from dockitchen.server.oauth import tokens
    with s["app"].state.sessionmaker() as db:
        tok, jti, exp = tokens.mint_access(s["app"].state.keys.token, user.id, s["cfg"].mcp_url)
        import uuid
        db.add(OAuth2Token(id=uuid.uuid4(), client_id=_any_client(db), account_id=acct.id, family_id=uuid.uuid4(),
                           scope="", aud=s["cfg"].mcp_url, jti=jti, issued_at=exp - tokens.ACCESS_TTL_S,
                           expires_in=tokens.ACCESS_TTL_S, family_issued_at=exp - tokens.ACCESS_TTL_S))
        db.commit()
    assert raw_post(s["url"], INIT, token=tok).status_code == 403


def _any_client(db) -> str:
    from dockitchen.server.oauth.models import OAuth2Client
    return db.scalars(select(OAuth2Client.client_id)).first()


def test_token_for_other_instance_refused(served):
    """Two instances on one host: a token whose `aud` is the other instance's /mcp is refused, even when both
    instances' token keys are the same (only `aud` differs, C10)."""
    a, b = served("one"), served("two")
    tok_a = token_for(a)
    assert raw_post(a["url"], INIT, token=tok_a).status_code == 200
    r = raw_post(b["url"], INIT, token=tok_a)
    assert r.status_code == 401 and f'{b["url"]}/.well-known/oauth-protected-resource/mcp' in r.headers[
        "www-authenticate"]
    # same key on both: re-sign A's claims with B's key; aud still names A's /mcp, so B refuses it
    import jwt
    claims = jwt.decode(tok_a, a["app"].state.keys.token, algorithms=["HS256"], audience=a["cfg"].mcp_url)
    forged = jwt.encode(claims, b["app"].state.keys.token, algorithm="HS256")
    assert raw_post(b["url"], INIT, token=forged).status_code == 401


# ---- tools and jobs

def test_tool_runs_as_requester(served, tmp_path):
    s = served()
    user = add_user(s, "pat.doe@example.com", "Pat Doe")
    answers(tmp_path / "responses-default.json")
    raw = VersionedRaw(s["url"], token_for(s, user.id))
    try:
        raw.initialize()
        r = raw.tool("draft", doc="draft-ready", instruction="Redraft it for buyers.")
        assert r["isError"] is False, r
        job = r["structuredContent"]["job"]
        st = raw.wait(job)
        assert st["status"] == "done", st
    finally:
        raw.close()
    root = s["cfg"].workspace
    rec = json.loads((root / jobs.DIR / job / "job.json").read_text())["requester"]
    assert rec == {"user_id": "patdoe", "name": "Pat Doe", "email": "pat.doe@example.com", "via": "mcp",
                   "account": "pat.doe"}
    with s["app"].state.sessionmaker() as db:
        row = db.get(Job, job)
        assert (row.requester_id, row.via) == ("pat.doe", "mcp")      # the account's unique id, not the short form
    raw = VersionedRaw(s["url"], token_for(s, user.id))
    try:                                    # a claim always commits: the commit is the requester's
        raw.initialize()
        assert raw.tool("claim", doc="draft-ready", note="mine")["isError"] is False
    finally:
        raw.close()
    log = subprocess.run(["git", "log", "-1", "--format=%an <%ae>%n%B"], cwd=root, capture_output=True,
                         text=True).stdout
    assert log.startswith("Pat Doe <pat.doe@example.com>"), log
    assert "Requested-by: Pat Doe <pat.doe@example.com> (mcp)" in log


def test_client_cannot_choose_the_requester(served):
    """Arguments naming someone else change nothing: the schema refuses them, and the requester is the token's."""
    s = served()
    raw = VersionedRaw(s["url"], token_for(s))
    try:
        raw.initialize()
        r = raw.tool("draft", doc="draft-ready", instruction="x", requester="mallory")
        assert r["isError"] and "requester" in r["structuredContent"]["error"]
    finally:
        raw.close()


def test_requester_fails_closed():
    from dockitchen.server.mcp_errors import MCPUserError
    with pytest.raises(MCPUserError):
        mcp_http.requester_for(None)
    with pytest.raises(MCPUserError):
        mcp_http.requester_for(CallingAccount(id="1", user_id="eve", name="Eve\nRequested-by: Chris",
                                              email="eve@example.com", role="user"))
    r = mcp_tools.call("draft", {"doc": "alpha", "instruction": "x"}, ".", requester=None,
                       submit=lambda req: pytest.fail("submitted without a requester"))
    assert r["isError"] and "account" in r["structuredContent"]["error"]


def _who(user_id: str) -> CallingAccount:
    return CallingAccount(id=user_id, user_id=user_id, name=user_id, email=f"{user_id}@example.com", role="user")


@pytest.mark.parametrize("a, b", [("pat.doe", "patdoe"), ("abcdefghijklmnopq1", "abcdefghijklmnopq2"),
                                  ("pat-2", "pat2")])
def test_accounts_whose_short_ids_match_keep_separate_budgets(served, a, b):
    """The daily budget and the job's requester key on the account's unique id; the normalized form (`patdoe`,
    16 characters at most) is only the short id steps and git use. One account using its whole day leaves the
    other's untouched."""
    from dockitchen.identity import normalize
    s = served()
    assert normalize(a) == normalize(b)
    ex = s["app"].state.executor
    ex.pause("fake", datetime.now(timezone.utc) + timedelta(hours=1))      # queued rows count at submit
    daily = s["cfg"].budgets.daily_calls

    def ask(user_id, doc, calls):
        return ex.submit(jobs.JobRequest(tool="draft", doc=doc, calls=[["status", doc]], files={},
                                         requester=mcp_http.requester_for(_who(user_id)), backend="fake",
                                         estimate_calls=calls))
    ask(a, "draft-ready", daily)
    with pytest.raises(BudgetExceeded):
        ask(a, "brief-only", 1)                 # a's day is used up
    ask(b, "brief-only", 1)                     # b's is not
    with s["app"].state.sessionmaker() as db:
        assert sorted(r.requester_id for r in db.scalars(select(Job))) == sorted([a, b])


def test_account_whose_id_normalizes_to_nothing_is_refused():
    from dockitchen.server.mcp_errors import MCPUserError
    for uid in ("---", "._-", "\u00e9\u00e9"):
        with pytest.raises(MCPUserError, match="cannot run"):
            mcp_http.requester_for(_who(uid))


def test_job_tool_goes_through_executor(served, tmp_path):
    s = served()
    answers(tmp_path / "responses-default.json")
    seen = []
    ex = s["app"].state.executor
    real = ex.submit

    def spy(req):
        seen.append(req)
        return real(req)
    ex.submit = spy
    raw = VersionedRaw(s["url"], token_for(s))
    try:
        raw.initialize()
        r = raw.tool("review", doc="draft-ready")
        started = r["structuredContent"]
        assert r["isError"] is False and started["status"] == "queued" and "position" in started, r
        assert raw.wait(started["job"])["status"] == "done"
    finally:
        raw.close()
    (req,) = seen
    deadline = time.monotonic() + 30
    while _row(s, started["job"]).status != "done" and time.monotonic() < deadline:     # the executor settles it
        time.sleep(0.1)
    assert req.tool == "review" and req.doc == "draft-ready" and req.backend == "fake"
    assert req.requester.via == "mcp" and req.requester.email == "owner@example.com"
    assert req.estimate_calls >= 1
    row = _row(s, started["job"])
    assert (row.status, row.backend, row.via) == ("done", "fake", "mcp")


def _row(s: dict, job: str) -> Job:
    with s["app"].state.sessionmaker() as db:
        return db.get(Job, job)


def test_busy_result_not_error(served):
    s = served()
    ex = s["app"].state.executor
    ex.stop(drain=False)        # queued rows stay queued (a pause does not hold the fake backend, whose kind is `none`)
    raw = VersionedRaw(s["url"], token_for(s))
    try:
        raw.initialize()
        first = raw.tool("draft", doc="draft-ready", instruction="One.")
        assert first["isError"] is False and first["structuredContent"]["status"] == "queued", first
        second = raw.tool("run_step", doc="draft-ready", step="s001")
        assert second["isError"] is False, second
        busy = second["structuredContent"]
        assert busy["busy"] is True and busy["job"] == first["structuredContent"]["job"]
        assert busy["by"] == "Owner" and busy["via"] == "via Claude Code" and busy["instance"] == "default"
    finally:
        raw.close()
    with s["app"].state.sessionmaker() as db:
        assert len(list(db.scalars(select(Job).where(Job.doc == "draft-ready")))) == 1


def test_busy_comes_before_a_changed_since_you_read_refusal(served, monkeypatch):
    """A live job's own steps make a reader's version stale; the client is told the document is busy, not that it changed."""
    s = served()
    s["app"].state.executor.stop(drain=False)
    raw = VersionedRaw(s["url"], token_for(s))
    try:
        raw.initialize()
        first = raw.tool("draft", doc="draft-ready", instruction="One.")["structuredContent"]
        real = mcp_tools._stale
        monkeypatch.setattr(mcp_tools, "_stale", lambda tool, *a: mcp_tools._error("this document changed since your last read")
                            if tool.name == "run_step" else real(tool, *a))
        second = raw.tool("run_step", doc="draft-ready", step="s001")
        assert second["isError"] is False, second
        assert second["structuredContent"]["busy"] is True
        assert second["structuredContent"]["job"] == first["job"]
    finally:
        raw.close()


def test_budget_exceeded_is_a_tool_result(served):
    s = served()
    ex = s["app"].state.executor

    def over(_req):
        raise BudgetExceeded({"error": "daily budget used", "budget": "daily", "resets_at": "2026-12-19T00:00:00+00:00",
                              "line": "daily budget used", "next": "try again tomorrow"})
    ex.submit = over
    raw = VersionedRaw(s["url"], token_for(s))
    try:
        raw.initialize()
        r = raw.tool("draft", doc="draft-ready", instruction="x")
        assert r["structuredContent"]["budget"] == "daily" and r["structuredContent"]["instance"] == "default"
        assert r["structuredContent"]["resets_at"].startswith("2026-12-19")
    finally:
        raw.close()


def test_token_never_logged(served, caplog):
    s = served()
    caplog.set_level(logging.DEBUG)
    good = token_for(s)
    raw = Raw(s["url"], good)
    try:
        raw.initialize()
        raw.tool("claims")
        raw.tool("status", doc="draft-ready")
    finally:
        raw.close()
    bad = good[:-4] + "AAAA"
    raw_post(s["url"], INIT, token=bad)
    set_state(s, s["owner"].id, "disabled")
    raw_post(s["url"], INIT, token=good)
    text = caplog.text
    assert "tool claims called by owner" in text            # the log is on, and names who called
    for secret in (good, bad, good.split(".")[2]):
        assert secret not in text


def test_sse_keepalive_comment(served):
    """A long-lived stream (the GET stream) carries a `: ping` comment every keep-alive interval (30 s; here 0.3 s),
    through every middleware, unbuffered."""
    assert mcp_http.SSE_KEEPALIVE_S == 30
    s = served(mcp_keepalive_s=0.3)
    raw = Raw(s["url"], token_for(s))
    try:
        raw.initialize()
        got = []
        with httpx.Client(timeout=10) as c, c.stream("GET", s["url"] + "/mcp", headers={
                **raw.headers(), "Accept": "text/event-stream"}) as r:
            assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
            start = time.monotonic()
            for line in r.iter_lines():
                if line.startswith(":"):
                    got.append(time.monotonic() - start)
                    if len(got) == 2:
                        break
        assert len(got) == 2 and got[1] < 5
    finally:
        raw.close()


# ---- Spike A1 as a test

def _browsers_path(monkeypatch) -> None:
    import os
    import pwd
    from pathlib import Path
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    for cache in (real_home / "Library" / "Caches" / "ms-playwright", real_home / ".cache" / "ms-playwright"):
        if cache.is_dir() and "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
            monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(cache))


def test_oauth_end_to_end_sdk_client(served, monkeypatch):
    """Spike A1 as a test. What Claude Code's `/mcp` does, with the SDK's `OAuthClientProvider`: a 401 points at the
    metadata, the client registers, the browser (Chromium) signs in and Allows on the consent page, the code comes
    back to a real loopback listener, the token is exchanged, and `list_documents` answers with this instance's
    documents."""
    pytest.importorskip("playwright.async_api")
    _browsers_path(monkeypatch)
    s = served()
    result = run(_a1(s["url"]))
    names = [d["name"] for d in result.structuredContent["documents"]]
    assert result.isError is False and "draft-ready" in names
    assert result.structuredContent["instance"] == "default"


async def _a1(url: str):
    from mcp import ClientSession
    from mcp.client.auth import OAuthClientProvider
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared.auth import OAuthClientMetadata
    from playwright.async_api import async_playwright

    loop = asyncio.get_running_loop()
    callback: asyncio.Future = loop.create_future()

    async def on_callback(reader, writer):
        line = (await reader.readline()).decode()
        q = parse_qs(urlparse(line.split(" ")[1]).query)
        if not callback.done():
            if "code" in q:
                callback.set_result((q["code"][0], q.get("state", [None])[0]))
            else:
                callback.set_exception(RuntimeError(f"authorization failed: {q}"))
        writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 9\r\nconnection: close\r\n\r\nsigned in")
        await writer.drain()
        writer.close()

    listener = await asyncio.start_server(on_callback, "127.0.0.1", 0)
    redirect = f"http://127.0.0.1:{listener.sockets[0].getsockname()[1]}/callback"

    class Memory:
        tokens = client = None

        async def get_tokens(self):
            return self.tokens

        async def set_tokens(self, t):
            self.tokens = t

        async def get_client_info(self):
            return self.client

        async def set_client_info(self, c):
            self.client = c

    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch()
        except Exception as e:       # noqa: BLE001 - skip only when the binary is missing
            listener.close()
            if "Executable doesn't exist" not in str(e):
                raise
            pytest.skip(f"Playwright browsers not installed: {e}")
        page = await browser.new_page()

        async def redirect_handler(authorize_url: str) -> None:
            await page.goto(authorize_url)
            await page.wait_for_url(re.compile(r".*/signin\?next=.*"))
            await page.fill("input[name=email]", "owner@example.com")
            await page.fill("input[name=password]", OWNER_PASSWORD)
            await page.click("button[type=submit]")
            await page.wait_for_selector("#dk-allow")
            await page.click("#dk-allow")

        async def callback_handler():
            return await asyncio.wait_for(callback, 30)

        auth = OAuthClientProvider(
            server_url=url + "/mcp",
            client_metadata=OAuthClientMetadata(client_name="Claude Code (a1)", redirect_uris=[redirect],
                                                grant_types=["authorization_code", "refresh_token"],
                                                response_types=["code"], token_endpoint_auth_method="none"),
            storage=Memory(), redirect_handler=redirect_handler, callback_handler=callback_handler)
        try:
            async with httpx.AsyncClient(auth=auth, timeout=60) as http, \
                    streamable_http_client(url + "/mcp", http_client=http) as (read, write, _), \
                    ClientSession(read, write) as session:
                await session.initialize()
                return await session.call_tool("list_documents", {})
        finally:
            await browser.close()
            listener.close()


def test_keepalive_interval_is_per_instance(served):
    """One instance's short keep-alive does not change another's in the same process."""
    a = served("one", mcp_keepalive_s=0.3)
    b = served("two")

    def first_comment(s, wait: float):
        raw = Raw(s["url"], token_for(s))
        try:
            raw.initialize()
            with httpx.Client(timeout=httpx.Timeout(10, read=wait)) as c, c.stream(
                    "GET", s["url"] + "/mcp", headers={**raw.headers(), "Accept": "text/event-stream"}) as r:
                for line in r.iter_lines():
                    if line.startswith(":"):
                        return line
        except httpx.ReadTimeout:
            return None
        finally:
            raw.close()
    assert first_comment(a, 5) is not None
    assert first_comment(b, 1.5) is None


def test_unknown_paths_404_without_mcp_auth(served):
    """Only /mcp reaches the MCP app: any other unknown path is the app's own JSON 404, whatever bearer it carries,
    and a bad bearer there never counts toward the MCP's failed-attempt limit."""
    s = served()
    url = s["url"]
    r = httpx.get(url + "/nope")
    assert r.status_code == 404 and r.json() == {"error": "Not Found"}
    for i in range(mcp_http.BEARER_FAILURES + 5):
        r = httpx.get(url + "/nope", headers={"Authorization": f"Bearer guess-{i}"})
        assert r.status_code == 404, r.status_code
    assert raw_post(url, INIT, token="guess").status_code == 401        # not 429: nothing was counted
    user = add_user(s)
    token = token_for(s, user.id)
    set_state(s, user.id, "disabled")
    assert httpx.get(url + "/nope", headers={"Authorization": f"Bearer {token}"}).status_code == 404
