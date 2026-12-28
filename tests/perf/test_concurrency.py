"""Several people at once on a team server (https, password accounts made by the owner, each over the MCP with a
personal access token): 5 and 10 people, first each on a document of their own, then all on one document (each on a
paragraph of their own). Records throughput, the edits' latency, the busy answers (one live job per document: those
people ask again), the errors, and serve's CPU before and after. Holds the server to: no 5xx and no failed tool call,
no lost edit (every person's last text is in the document), and serve's CPU back to idle once the jobs are done (the
0.7 serve-spin guard)."""
from __future__ import annotations

import threading
import time
from collections import Counter

import pytest

from .servers import Person, Server, finish, paragraphs, serve, summary

pytestmark = pytest.mark.perf

ROUNDS = 3          # edits per person on their own document
SETTLE_S = 3        # after the last job, before serve's CPU is measured
IDLE_S = 5          # the window serve's CPU is measured over
DOCS = 10           # copies of `rich` (doc-0001..doc-0010), ten paragraphs each


class Load:
    """What every person's thread saw."""

    def __init__(self):
        self.lock = threading.Lock()
        self.latency: list[float] = []
        self.busy = 0
        self.status: Counter = Counter()
        self.errors: list[str] = []

    def call(self, s: Server, who: Person, name: str, **args) -> dict:
        mcp = s.mcp(who)
        n = len(mcp.responses)
        try:
            r = mcp.tool(name, **args)
        finally:
            with self.lock:
                for resp in mcp.responses[n:]:
                    self.status[resp.status_code // 100 * 100] += 1
        if r.get("isError"):
            with self.lock:
                self.errors.append(f"{who.user_id} {name}: {r['structuredContent']}")
        return r["structuredContent"]

    def edit(self, s: Server, who: Person, doc: str, paragraph: str, text: str) -> None:
        t0 = time.perf_counter()
        deadline = time.monotonic() + 180
        while True:
            version = self.call(s, who, "status", doc=doc)["main"]
            out = self.call(s, who, "edit", doc=doc, version=version, paragraph=paragraph, text=text)
            if not out.get("busy"):
                break
            with self.lock:
                self.busy += 1
            assert time.monotonic() < deadline, out
            time.sleep(0.2)
        if "job" not in out:
            with self.lock:
                self.errors.append(f"{who.user_id} edit {doc} {paragraph}: {out}")
            return
        finish(s.mcp(who), out["job"])
        with self.lock:
            self.latency.append(time.perf_counter() - t0)


def run(people: list[Person], work) -> float:
    """Start every person's `work(i, who)` at one instant; the wall time until the last is done."""
    gate = threading.Barrier(len(people))
    failed: list[BaseException] = []

    def go(i: int, who: Person) -> None:
        try:
            gate.wait()
            work(i, who)
        except BaseException as e:      # noqa: BLE001 - re-raised below, in the test's thread
            failed.append(e)
    threads = [threading.Thread(target=go, args=(i, who)) for i, who in enumerate(people)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if failed:
        raise failed[0]
    return time.perf_counter() - t0


@pytest.mark.parametrize("n", [5, 10])
def test_people_at_once(n, perf, ws_copy, responses, tmp_path):
    root = ws_copy(DOCS, ("rich",))
    with serve(root, tmp_path / "srv", responses, team=True) as s:
        people = s.add_people(n)
        for who in people:
            s.mcp(who)
        perf.record(f"concurrency.{n}.cpu_before", s.cpu_share(IDLE_S), "core")
        cpu0 = s.cpu_seconds()

        # each on a document of their own
        docs = [f"doc-{i + 1:04d}" for i in range(n)]
        first = {d: list(paragraphs(root, d, s.mcp(s.owner).tool("status", doc=d)["structuredContent"]["main"]))
                 for d in docs}
        own = Load()

        def own_doc(i: int, who: Person) -> None:
            for r in range(ROUNDS):
                own.edit(s, who, docs[i], first[docs[i]][r], f"{who.user_id} round {r}.")
        wall = run(people, own_doc)
        for i, who in enumerate(people):
            final = paragraphs(root, docs[i], s.mcp(who).tool("status", doc=docs[i])["structuredContent"]["main"])
            for r in range(ROUNDS):
                assert final[first[docs[i]][r]] == f"{who.user_id} round {r}.", (docs[i], r, final)
        st = summary(own.latency)
        perf.check(f"concurrency.{n}.own.edits_per_s", n * ROUNDS / wall, "edits/s")
        perf.check(f"concurrency.{n}.own.p95", st["p95"], "s")
        perf.record(f"concurrency.{n}.own.p50", st["p50"], "s")
        perf.record(f"concurrency.{n}.own.wall", wall, "s")
        perf.record(f"concurrency.{n}.own.busy", own.busy, "answers")

        # all on one document, a paragraph each
        doc = "rich"
        ids = list(paragraphs(root, doc, s.mcp(s.owner).tool("status", doc=doc)["structuredContent"]["main"]))
        assert len(ids) >= n, ids
        one = Load()
        wall = run(people, lambda i, who: one.edit(s, who, doc, ids[i], f"{who.user_id} was here."))
        final = paragraphs(root, doc, s.mcp(s.owner).tool("status", doc=doc)["structuredContent"]["main"])
        lost = [who.user_id for i, who in enumerate(people) if final.get(ids[i]) != f"{who.user_id} was here."]
        st = summary(one.latency)
        perf.check(f"concurrency.{n}.same.wall", wall, "s")
        perf.check(f"concurrency.{n}.same.p95", st["p95"], "s")
        perf.record(f"concurrency.{n}.same.p50", st["p50"], "s")
        perf.record(f"concurrency.{n}.same.edits_per_s", n / wall, "edits/s")
        perf.record(f"concurrency.{n}.same.busy", one.busy, "answers")

        status = own.status + one.status
        perf.record(f"concurrency.{n}.http", sum(status.values()), "responses", by_class=dict(status))
        perf.record(f"concurrency.{n}.cpu_during", (s.cpu_seconds() - cpu0), "core-s")
        time.sleep(SETTLE_S)
        after = s.cpu_share(IDLE_S)
        perf.check(f"concurrency.{n}.cpu_after", after, "core")
        assert not lost, f"edits lost: {lost}"
        assert status[500] == 0, f"5xx answers: {dict(status)}"
        assert not (own.errors + one.errors), own.errors + one.errors
