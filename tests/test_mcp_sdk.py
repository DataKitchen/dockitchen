"""Step 2.4, Task 10: `dockitchen mcp` against the official `mcp` SDK client (a test-only dev dependency; skipped
when it is not installed). The server is the real `python -m dockitchen mcp` on json_cases' workspace, the fake
backend answering every model call."""
from __future__ import annotations

import json
import os
import sys
import time

import pytest

import json_cases
from dockitchen import mcp_tools
from dockitchen.engine.steps import get_current, list_steps

mcp = pytest.importorskip("mcp")
anyio = pytest.importorskip("anyio")
from mcp import ClientSession  # noqa: E402
from mcp.client.stdio import StdioServerParameters, stdio_client  # noqa: E402

DRAFT = json_cases.DRAFT


@pytest.fixture
def ws(tmp_path, monkeypatch):
    f = json_cases.build(tmp_path)
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    return f


def session(ws, body):
    """Run `body(session)` (async) against a server on `ws`, with the SDK's stdio client."""
    env = {k: v for k, v in os.environ.items() if k not in json_cases.UNSET}
    params = StdioServerParameters(command=sys.executable, args=["-m", "dockitchen", "mcp"], env={**env, **ws.env},
                                   cwd=ws.root)

    async def main():
        with (ws.root.parent / "server-stderr.txt").open("w") as errlog:
            async with stdio_client(params, errlog=errlog) as (read, write):
                async with ClientSession(read, write) as s:
                    await s.initialize()
                    return await body(s)
    return anyio.run(main)


async def call(s, name: str, **arguments) -> dict:
    r = await s.call_tool(name, arguments)
    assert not r.is_error, (name, r.structured_content)
    return r.structured_content


async def wait(s, job: str, timeout: float = 120) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        st = await call(s, "job_status", job=job)
        if st["status"] != "running":
            assert st["status"] == "done", st
            return await call(s, "job_result", job=job)
        await anyio.sleep(0.1)
    raise AssertionError(f"job {job} still running")


def test_sdk_lists_every_tool(ws):
    async def body(s):
        return await s.list_tools()
    listed = session(ws, body)
    assert [t.name for t in listed.tools] == list(mcp_tools.TOOLS)
    for t in listed.tools:
        assert t.input_schema["type"] == "object" and t.description


def test_sdk_create_review_pick(ws):
    async def body(s):
        made = await call(s, "new_document", doc="beta", template="post",
                          inputs={"title": 'The "beta" post', "audience": "engineers"})
        assert made["doc"] == "beta" and made["step"] == "seed"
        ws.responses.write_text(json.dumps([f"<text>{DRAFT}</text>"]))
        draft = await wait(s, (await call(s, "draft", doc="beta", instruction="Draft it.\n"))["job"])
        ws.responses.write_text(json.dumps(["<text>1. Too slow.\n2. Say what it costs.</text>"]))
        review = await wait(s, (await call(s, "review", doc="beta"))["job"])
        ws.responses.write_text(json.dumps([f"<text>{DRAFT}</text>"]))
        applied = await wait(s, (await call(s, "apply_points", doc="beta", review_step=review["step"],
                                            points="- Too slow."))["job"])
        picked = await call(s, "pick_version", doc="beta", version=draft["step"])
        docs = await call(s, "list_documents")
        return draft, review, applied, picked, docs
    draft, review, applied, picked, docs = session(ws, body)
    steps = {s.id: s for s in list_steps("beta")}
    assert steps[draft["step"]].action == "draft"
    assert steps[review["step"]].action == "review" and steps[review["step"]].after == draft["step"]
    assert steps[applied["step"]].action == "apply-review"
    assert steps[applied["step"]].from_review == review["step"]
    assert picked["code"] == 0 and get_current("beta") == draft["step"]
    assert "beta" in [d["name"] for d in docs["documents"]]


def test_sdk_comment_and_claim(ws):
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
    cid, replied, listed, resolved, claimed, claims, unclaimed, after = session(ws, body)
    assert replied["comment"]["body"] == "Agreed: $(not run)"
    assert cid in [c["id"] for c in listed["comments"]]
    assert resolved["comment"]["status"] == "resolved" and resolved["comment"]["note"] == "done in s002"
    assert claimed["claim"]["who"] == "pat" and claimed["claim"]["note"] == "rewriting the intro"
    assert [c["doc"] for c in claims["claims"]] == ["alpha"]
    assert after["claims"] == []
