"""Ten paragraph fixes over the MCP, as an agent makes them: ten single `edit` calls (each: read the version, edit, poll
the job until it is done) against one `edit_many` of the same ten. Records the MCP calls each way made and the wall
time. The 0.7 notes measured about 100 calls and 14 to 19 s against about 10 calls and 1.5 s."""
from __future__ import annotations

import time

import pytest

from .servers import finish, paragraphs, serve, submit

pytestmark = pytest.mark.perf

DOC = "rich"
TEN = 10


def test_edit_vs_edit_many(perf, ws_copy, responses, tmp_path):
    root = ws_copy(10, ("rich",))
    with serve(root, tmp_path / "srv", responses) as s:
        mcp = s.mcp(s.owner)
        main = mcp.tool("status", doc=DOC)["structuredContent"]["main"]
        ids = list(paragraphs(root, DOC, main))[:TEN]
        assert len(ids) == TEN, ids

        calls, t0 = len(mcp.responses), time.perf_counter()
        for i, pid in enumerate(ids):
            version = mcp.tool("status", doc=DOC)["structuredContent"]["main"]
            finish(mcp, submit(mcp, "edit", doc=DOC, version=version, paragraph=pid, text=f"Single edit {i}.")["job"])
        single_s, single_calls = time.perf_counter() - t0, len(mcp.responses) - calls

        calls, t0 = len(mcp.responses), time.perf_counter()
        version = mcp.tool("status", doc=DOC)["structuredContent"]["main"]
        out = submit(mcp, "edit_many", doc=DOC, version=version,
                     edits=[{"paragraph": pid, "text": f"Batch edit {i}."} for i, pid in enumerate(ids)])
        finish(mcp, out["job"])
        batch_s, batch_calls = time.perf_counter() - t0, len(mcp.responses) - calls

        final = paragraphs(root, DOC, mcp.tool("status", doc=DOC)["structuredContent"]["main"])
        assert [final[p] for p in ids] == [f"Batch edit {i}." for i in range(TEN)]
        perf.check("mcp.edit10.wall", single_s, "s")
        perf.check("mcp.edit10.calls", single_calls, "calls")
        perf.check("mcp.edit_many10.wall", batch_s, "s")
        perf.check("mcp.edit_many10.calls", batch_calls, "calls")
        perf.record("mcp.edit10_over_edit_many10", single_s / batch_s, "x")
