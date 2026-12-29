"""`GET /api/documents` on a workspace of 50 and of 200 documents, each with a history of steps (tests/perf/workspace.py):
the first answer after the server starts (cold: nothing cached), then repeated answers, both the whole listing and the
Documents page's own first page (`?per=25&page=1`). And the first page alone on a fresh server (0.7.1: the page sorts on
each document's list keys and builds the full state only for its own rows). And (0.7.2) the whole listing right after
one document changed (a comment over the MCP): every other row's state and Unpublish choices come from the cache."""
from __future__ import annotations

import pytest

from .servers import serve, summary, timed_get

pytestmark = pytest.mark.perf

REPEAT = 15
CHANGES = 5
PAGE = "/api/documents?per=25&page=1"


@pytest.mark.parametrize("n", [50, 200])
def test_documents_listing(n, perf, perf_ws, responses, tmp_path):
    ws = perf_ws(n)
    with serve(ws.root, tmp_path / "srv", responses) as s:
        took, r = timed_get(s.owner, "/api/documents")
        assert r.status_code == 200, r.text
        assert len(r.json()["documents"]) >= n
        perf.check(f"documents.{n}.cold", took, "s")
        for path, key in (("/api/documents", "all"), (PAGE, "page")):
            times = []
            for _ in range(REPEAT):
                took, r = timed_get(s.owner, path)
                assert r.status_code == 200, r.text
                times.append(took)
            st = summary(times)
            perf.check(f"documents.{n}.{key}.p50", st["p50"], "s")
            perf.check(f"documents.{n}.{key}.p95", st["p95"], "s")
        mcp = s.mcp(s.owner)
        times = []
        for i in range(CHANGES):
            r = mcp.tool("comment_add", doc=f"doc-{i + 1:04d}", body="A perf test comment.")
            assert r["isError"] is False, r
            took, r = timed_get(s.owner, "/api/documents")
            assert r.status_code == 200, r.text
            times.append(took)
        perf.check(f"documents.{n}.all.changed.p50", summary(times)["p50"], "s")


@pytest.mark.parametrize("n", [50, 200])
def test_documents_page_cold(n, perf, perf_ws, responses, tmp_path):
    ws = perf_ws(n)
    with serve(ws.root, tmp_path / "srv", responses) as s:
        took, r = timed_get(s.owner, "/api/documents?per=10&page=1")
        assert r.status_code == 200, r.text
        assert len(r.json()["documents"]) == 10 and r.json()["all"] >= n
        perf.check(f"documents.{n}.page.cold", took, "s")
