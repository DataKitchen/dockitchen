"""The app's first page load: the shell and the API calls it makes, timed over HTTP (`test_first_load_calls`), and in a
real Chromium (`test_first_load_in_browser`): the time until the first page has drawn, which API calls it made, and
how many it makes again while the page sits idle (a refetch loop shows here). The browser test skips, saying so, where
Playwright's Chromium is not installed (`uv run playwright install chromium`)."""
from __future__ import annotations

import time
from collections import Counter
from urllib.parse import urlsplit

import pytest

from app.browser import open_app

from .servers import serve, summary, timed_get

pytestmark = pytest.mark.perf

N = 200
REPEAT = 10
IDLE_S = 10
# What the Documents page asks for on a first load (core.js start(), pages/documents.js load(), pages/jobs.js), in order;
# test_first_load_in_browser checks this list against what the browser really asked for.
FIRST_LOAD = ("/", "/api/workspace", "/api/jobs", "/api/packs", "/api/trust/pending", "/api/reviews/waiting",
              "/api/documents?per=10&page=1")


def test_first_load_calls(perf, perf_ws, responses, tmp_path):
    with serve(perf_ws(N).root, tmp_path / "srv", responses) as s:
        totals: list[float] = []
        each: dict[str, list[float]] = {p: [] for p in FIRST_LOAD}
        for _ in range(REPEAT):
            total = 0.0
            for path in FIRST_LOAD:
                took, r = timed_get(s.owner, path)
                assert r.status_code == 200, (path, r.status_code, r.text[:300])
                each[path].append(took)
                total += took
            totals.append(total)
        for path, times in each.items():
            st = summary(times)
            perf.record(f"load.{N}.{path}.p50", st["p50"], "s")
        st = summary(totals)
        perf.check(f"load.{N}.calls.p50", st["p50"], "s", calls=list(FIRST_LOAD))
        perf.check(f"load.{N}.calls.p95", st["p95"], "s")
        took, r = timed_get(s.owner, "/api/workspace")
        perf.check(f"load.{N}.workspace", took, "s")


def _api(url: str) -> str:
    u = urlsplit(url)
    return u.path + (f"?{u.query}" if u.query else "")


def _count(seen: list, since: int) -> Counter:
    return Counter(p for _, p in seen[since:] if p.startswith("/api/") and p != "/api/events")


def test_first_load_in_browser(perf, page, perf_ws, responses, tmp_path):
    """The Documents page's first load, then four windows of IDLE_S seconds: the page left alone, the page after one
    change on the server (a comment added over the MCP: one `doc` event), and the same two on a document's page."""
    with serve(perf_ws(N).root, tmp_path / "srv", responses) as s:
        open_app(page, s, "/templates")             # signs in; the measured load is the next one
        seen: list[tuple[float, str]] = []
        t0 = time.monotonic()
        page.on("request", lambda req: seen.append((time.monotonic() - t0, _api(req.url)))
                if req.resource_type in ("fetch", "xhr", "document", "eventsource") else None)
        took: dict[str, float] = {}

        def finished(req) -> None:
            t = req.timing
            if t.get("responseEnd", -1) >= 0 and _api(req.url) not in took:
                took[_api(req.url)] = round((t["responseEnd"] - max(t.get("requestStart", 0), 0)) / 1000, 4)
        page.on("requestfinished", finished)
        page.goto(s.url + "/")
        page.wait_for_function("() => document.documentElement.dataset.dkReady === 'documents'")
        page.wait_for_selector("#main tr[data-doc]")
        ready = time.monotonic() - t0
        page.wait_for_load_state("networkidle")
        first = [p for _, p in seen]
        perf.check(f"browser.{N}.ready", ready, "s")
        perf.record(f"browser.{N}.first_load.calls", len(first), "calls", paths=first, seconds=dict(took))
        perf.check(f"browser.{N}.first_load.workspace_fetches", first.count("/api/workspace"), "calls")
        mcp = s.mcp(s.owner)

        def window(name: str, change: str | None) -> Counter:
            at = len(seen)
            if change:
                r = mcp.tool("comment_add", doc=change, body="A perf test comment.")
                assert r["isError"] is False, r
            page.wait_for_timeout(IDLE_S * 1000)
            got = _count(seen, at)
            perf.check(f"browser.{N}.{name}.workspace_fetches", got["/api/workspace"], "calls", window_s=IDLE_S)
            perf.check(f"browser.{N}.{name}.api_calls", sum(got.values()), "calls", window_s=IDLE_S, paths=dict(got))
            return got

        window("documents.idle", None)
        window("documents.change", "doc-0001")
        page.goto(s.url + "/docs/rich")
        page.wait_for_function("() => document.documentElement.dataset.dkReady === 'doc'")
        page.wait_for_load_state("networkidle")
        window("doc.idle", None)
        window("doc.change", "rich")
        missing = [p for p in FIRST_LOAD if p not in first]
        assert not missing, f"the first load no longer asks for {missing}: update FIRST_LOAD (it asked for {first})"
