"""Job throughput: K drafts on K new documents queued at once over the MCP, then K reviews of them, with the fake model
(no wait for a model: what is timed is the server's queue, its workers and their git commits). Records the time from
the first submit until the last job is done, and jobs per second, for each batch. The server runs `caps: server` jobs
at a time (4 by default)."""
from __future__ import annotations

import json
import time

import pytest

from .servers import serve
from .workspace import LONG

pytestmark = pytest.mark.perf

K = 8


def drain(mcp, jobs: list[str], timeout: float = 600) -> None:
    left, deadline = set(jobs), time.monotonic() + timeout
    while left:
        assert time.monotonic() < deadline, f"jobs still running: {sorted(left)}"
        for job in sorted(left):
            st = mcp.tool("job_status", job=job)["structuredContent"]
            if st.get("status") not in ("running", "queued"):
                assert st["status"] == "done", st
                left.discard(job)
        time.sleep(0.2)


def test_jobs_drain(perf, ws_copy, responses, tmp_path):
    root = ws_copy(10, ("rich",))
    responses.write_text(json.dumps([LONG] * 100))      # each worker reads its own copy of the list
    with serve(root, tmp_path / "srv", responses) as s:
        mcp = s.mcp(s.owner)
        docs = [f"perf-job-{i}" for i in range(K)]
        for doc in docs:
            r = mcp.tool("new_document", doc=doc, template="post", inputs={"title": doc, "audience": "engineers"})
            assert r["isError"] is False, r

        def batch(name: str, **args) -> float:
            t0 = time.perf_counter()
            jobs = []
            for doc in docs:
                version = mcp.tool("status", doc=doc)["structuredContent"]["main"]
                out = mcp.tool(name, doc=doc, version=version, **args)["structuredContent"]
                assert "job" in out, out
                jobs.append(out["job"])
            drain(mcp, jobs)
            return time.perf_counter() - t0

        took = batch("draft", instruction="Write it.")
        perf.check(f"jobs.{K}.draft.drain", took, "s")
        perf.record(f"jobs.{K}.draft.per_s", K / took, "jobs/s")
        took = batch("review")
        perf.check(f"jobs.{K}.review.drain", took, "s")
        perf.record(f"jobs.{K}.review.per_s", K / took, "jobs/s")
