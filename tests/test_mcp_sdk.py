"""The official `mcp` SDK client against the MCP of a real `dockitchen serve --single-user` (Task 25: the stdio
`dockitchen mcp` is retired). The server is a child process on json_cases' workspace, started as a person starts it
(tests/serve_proc.py); the client speaks streamable HTTP with a personal access token as its bearer, and the fake
backend answers every model call. CI runs this file as its own job."""
from __future__ import annotations

import json
import time

import pytest

import json_cases
import serve_proc
from dockitchen import mcp_tools, portable
from dockitchen.engine.steps import get_current, list_steps

mcp = pytest.importorskip("mcp")
anyio = pytest.importorskip("anyio")
import httpx  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

DRAFT = json_cases.DRAFT


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    """One single-user server for the module (the tests use different documents) and a PAT of its owner, whose id is
    the workspace's user (`pat`), so a claim names the same person as before."""
    f = json_cases.build(tmp_path_factory.mktemp("sdk"))
    env = {k: v for k, v in f.env.items() if k != "DOCKITCHEN_WORKSPACE"}
    with serve_proc.running(f.root.parent / "serve", f.root, env=env, cwd=f.root, owner_user_id="pat") as served:
        yield f, served, served.pat("sdk")


@pytest.fixture
def ws(server, monkeypatch):
    f = server[0]
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    return f


def session(server, body):
    """Run `body(session)` (async) against the server's /mcp with the SDK's streamable HTTP client and the PAT."""
    _, served, pat = server

    async def main():
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {pat}"}, timeout=60) as http, \
                streamable_http_client(served.url + "/mcp", http_client=http) as (read, write, _), \
                ClientSession(read, write) as s:
            await s.initialize()
            return await body(s)
    return anyio.run(main)


async def call(s, name: str, **arguments) -> dict:
    r = await s.call_tool(name, arguments)
    assert not r.isError, (name, r.structuredContent)
    return r.structuredContent


async def wait(s, job: str, timeout: float = 120) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        st = await call(s, "job_status", job=job)
        if st["status"] not in ("queued", "running"):
            assert st["status"] == "done", st
            return await call(s, "job_result", job=job)
        await anyio.sleep(0.1)
    raise AssertionError(f"job {job} still running")


async def version(s, doc: str) -> str:
    """The document's version (its main step): every write on the server names it (Task 22)."""
    return (await call(s, "status", doc=doc))["main"]


def test_sdk_lists_every_tool(server, ws):
    async def body(s):
        return await s.list_tools()
    listed = session(server, body)
    assert [t.name for t in listed.tools] == list(mcp_tools.TOOLS)
    for t in listed.tools:
        assert t.inputSchema["type"] == "object" and t.description


def test_sdk_create_review_pick(server, ws):
    async def body(s):
        made = await call(s, "new_document", doc="beta", template="post",
                          inputs={"title": 'The "beta" post', "audience": "engineers"})
        assert made["doc"] == "beta" and made["step"] == "seed"
        ws.responses.write_text(json.dumps([f"<text>{DRAFT}</text>"]))
        draft = await wait(s, (await call(s, "draft", doc="beta", version=await version(s, "beta"),
                                         instruction="Draft it.\n"))["job"])
        ws.responses.write_text(json.dumps(["<text>1. Too slow.\n2. Say what it costs.</text>"]))
        review = await wait(s, (await call(s, "review", doc="beta", version=await version(s, "beta")))["job"])
        ws.responses.write_text(json.dumps([f"<text>{DRAFT}</text>"]))
        applied = await wait(s, (await call(s, "apply_points", doc="beta", version=await version(s, "beta"),
                                            review_step=review["step"], points="- Too slow."))["job"])
        # D1c: the current version is that review's apply, so a new list reruns from the review (beside it)
        ws.responses.write_text(json.dumps([f"<text>{DRAFT}</text>"]))
        again = await wait(s, (await call(s, "apply_points", doc="beta", version=await version(s, "beta"),
                                          review_step=review["step"], points="- Too slow.\n- Say what it costs."))["job"])
        picked = await call(s, "pick_version", doc="beta", version=draft["step"],
                            document_version=await version(s, "beta"))
        docs = await call(s, "list_documents")
        return draft, review, applied, again, picked, docs
    draft, review, applied, again, picked, docs = session(server, body)
    steps = {s.id: s for s in list_steps("beta")}
    assert steps[draft["step"]].action == "draft"
    assert steps[review["step"]].action == "review" and steps[review["step"]].after == draft["step"]
    assert steps[applied["step"]].action == "apply-review"
    assert steps[applied["step"]].from_review == review["step"]
    assert steps[again["step"]].after == review["step"] and steps[again["step"]].from_review == review["step"]
    assert "Say what it costs." in steps[again["step"]].body
    assert picked["code"] == 0 and get_current("beta") == draft["step"]
    assert "beta" in [d["name"] for d in docs["documents"]]


def test_sdk_comment_and_claim(server, ws):
    async def body(s):
        added = await call(s, "comment_add", doc="alpha", body="p1 is too slow.\nStart with the file.", target="p1")
        cid = added["comment"]["id"]
        replied = await call(s, "comment_reply", doc="alpha", id=cid, body="Agreed: $(not run)")
        listed = await call(s, "comment_list", doc="alpha")
        resolved = await call(s, "comment_resolve", doc="alpha", id=cid, note="done in s002")
        claimed = await call(s, "claim", doc="alpha", note="rewriting the intro", hours=2)
        claims = await call(s, "claims")
        unclaimed = await call(s, "unclaim", doc="alpha")
        after = await call(s, "claims")
        return cid, replied, listed, resolved, claimed, claims, unclaimed, after
    cid, replied, listed, resolved, claimed, claims, unclaimed, after = session(server, body)
    assert replied["comment"]["body"] == "Agreed: $(not run)"
    assert cid in [c["id"] for c in listed["comments"]]
    assert resolved["comment"]["status"] == "resolved" and resolved["comment"]["note"] == "done in s002"
    assert claimed["claim"]["who"] == "pat" and claimed["claim"]["note"] == "rewriting the intro"
    assert [c["doc"] for c in claims["claims"]] == ["alpha"]
    assert after["claims"] == []
