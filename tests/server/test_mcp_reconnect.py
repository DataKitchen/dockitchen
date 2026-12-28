"""0.7.1: an MCP client that connected before a server upgrade learns that the tool list changed.

A restart (every upgrade has one) forgets every MCP session: a request on a session id from before answers 404, which
per the Streamable HTTP spec makes the client initialize a new session (and list the tools again). For a client that
re-initializes but keeps the tool list and instructions it had, every result carries `tool_set`, the fingerprint of the
server's tools (names and input schemas), and the instructions name the fingerprint they were sent with; `workspace`
also lists the tools this server offers the caller. Every test runs a real `served` instance and restarts its HTTP side
(uvicorn, the MCP session manager) on the same port, state and database, as `systemctl restart` does."""
from __future__ import annotations

import dataclasses
import re

import pytest

from dockitchen import mcp_tools, portable
from dockitchen.server import create_app, mcp_http
from server.harness import start_uvicorn, stop_uvicorn
from server.mcp_helpers import Raw, token_for

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

FINGERPRINT = re.compile(r"tool set is ([0-9a-f]{12})")


def restart(s: dict) -> None:
    """Stop the instance's uvicorn (its lifespan stops the executor and the MCP session manager) and serve a new app
    on the same port, config, keys, executor and database. `s["server"]` becomes the new one."""
    stop_uvicorn(s["server"])
    old = s["app"]
    app = create_app(s["cfg"], executor=old.state.executor, keys=old.state.keys)
    s["app"], s["server"] = app, start_uvicorn(s["cfg"], app)
    s.setdefault("restarted", []).append(s["server"])


@pytest.fixture
def restartable(served):
    started = []

    def start(*args, **kwargs) -> dict:
        s = served(*args, **kwargs)
        started.append(s)
        return s

    yield start
    for s in started:       # the fixture stops the first uvicorn; the restarted ones are this test's
        for srv in s.get("restarted", []):
            stop_uvicorn(srv)


def names(raw: Raw) -> list[str]:
    return [t["name"] for t in raw.request("tools/list")["result"]["tools"]]


def test_restart_forgets_sessions_and_the_client_initializes_again(restartable):
    s = restartable()
    token = token_for(s)
    raw = Raw(s["url"], token)
    try:
        raw.initialize()
        before = names(raw)
        old_session = raw.session_id
        restart(s)
        r = raw.post({"jsonrpc": "2.0", "id": 99, "method": "tools/list"})
        assert r.status_code == 404, r.text          # the spec's signal: start a new session
        g = raw.http.get(raw.url, headers=raw.headers(Accept="text/event-stream"))
        assert g.status_code == 404, g.text           # the SSE stream of the old session too
        raw.session_id = None
        init = raw.initialize()                       # the same token still works: the database kept it
        assert raw.session_id != old_session
        assert names(raw) == before
        assert FINGERPRINT.search(init["result"]["instructions"])
    finally:
        raw.close()


def test_every_result_carries_the_tool_set_of_the_instructions(restartable):
    s = restartable()
    raw = Raw(s["url"], token_for(s))
    try:
        init = raw.initialize()
        fp = FINGERPRINT.search(init["result"]["instructions"]).group(1)
        assert fp == mcp_http.tool_set()
        for name, args in (("list_documents", {}), ("status", {"doc": "draft-ready"}), ("status", {"doc": "nope"}),
                           ("job_status", {"job": "j-nope"})):
            assert raw.tool(name, **args)["structuredContent"]["tool_set"] == fp, name
        ws = raw.tool("workspace")["structuredContent"]
        assert ws["tool_set"] == fp
        assert ws["tools"] == names(raw)              # what tools/list gives this caller
    finally:
        raw.close()


def test_a_client_from_before_the_upgrade_sees_the_tool_list_changed(restartable, monkeypatch):
    """The 0.6.5 -> 0.7.0 case: the client re-initializes after the restart's 404 but keeps the tool list (and the
    instructions) it had. Its results now carry another `tool_set`, and `workspace` names the tool it lacks."""
    s = restartable()
    raw = Raw(s["url"], token_for(s))
    try:
        init = raw.initialize()
        old_fp = FINGERPRINT.search(init["result"]["instructions"]).group(1)
        old_tools = names(raw)
        assert raw.tool("workspace")["structuredContent"]["tool_set"] == old_fp

        new = dataclasses.replace(mcp_tools.TOOLS["workspace"], name="brand_new_tool")      # the upgrade adds a tool
        monkeypatch.setattr(mcp_tools, "_TOOLS", [*mcp_tools._TOOLS, new])
        monkeypatch.setitem(mcp_tools.TOOLS, new.name, new)
        restart(s)

        raw.session_id = None        # after the 404, as Claude Code does; the stale client keeps old_tools and old_fp
        init = raw.initialize()
        ws = raw.tool("workspace")["structuredContent"]
        assert ws["tool_set"] != old_fp
        assert sorted(set(ws["tools"]) - set(old_tools)) == ["brand_new_tool"]
        assert FINGERPRINT.search(init["result"]["instructions"]).group(1) == ws["tool_set"]
        assert raw.tool("list_documents")["structuredContent"]["tool_set"] == ws["tool_set"]
    finally:
        raw.close()


def test_the_fingerprint_follows_names_and_schemas_not_descriptions(monkeypatch):
    fp = mcp_http.tool_set()
    assert re.fullmatch(r"[0-9a-f]{12}", fp)
    tool, original = mcp_tools.TOOLS["workspace"], list(mcp_tools._TOOLS)
    reworded = dataclasses.replace(tool, description="Reworded.")
    monkeypatch.setattr(mcp_tools, "_TOOLS", [reworded if t is tool else t for t in original])
    assert mcp_http.tool_set() == fp
    wider = dataclasses.replace(tool, input_schema={**tool.input_schema, "properties": {"x": {"type": "string"}}})
    monkeypatch.setattr(mcp_tools, "_TOOLS", [wider if t is tool else t for t in original])
    assert mcp_http.tool_set() != fp
