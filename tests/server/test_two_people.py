"""Step 2.6 M2, Task 34: two people on one document.

User A is the owner, in the web app (a real Chromium) and, where a test needs A to change the text first, over MCP.
User B is Bea, a `password` account approved by the owner, over MCP with her personal access token. Both work on one
`served` instance (the fake backend) at the same time.

What these tests hold the server to: one live job per document (a second write gets the busy answer, naming who, how
and which job); a comment is not a job and is allowed while one runs; the page shows who is running what, disables
Rebuild, Review and Publish, keeps the person's unsent changes, and says when the job is done; an edit is checked per
paragraph, so one made on an older step lands on the current draft when its paragraph is untouched and is held when it
changed (or is gone), with three ways out (keep, take, comment); a write with no version, or a stale one, is refused;
and nothing branches that nobody asked to branch.

`hold()` keeps the executor from claiming jobs, so a job stays live (queued) for as long as a test needs it to: the
busy tests then see a live job deterministically, not by luck of timing. The race tests instead fire two writes at one
instant (a barrier), with the window between the executor's live-row check and its insert widened, and need the
executor's per-document lock to come out with exactly one job."""
from __future__ import annotations

import contextlib
import json
import re
import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest

from app.browser import _skip_if_no_browser  # noqa: F401  imported first: it pins Playwright's browser cache
from app.http import sign_in_raw
from dockitchen import jobs, portable
from dockitchen.engine import heads
from dockitchen.engine.document import Document
from dockitchen.engine.steps import load_step
from dockitchen.server import accounts
from dockitchen.server.models import Account, Job
from server.mcp_helpers import CSRF, Raw, token_for

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

DOC = "draft-ready"
BEA_EMAIL, BEA_PASSWORD = "bea@example.org", "bea has a long password"
READ_AGAIN_REBUILD = re.compile(r"this document changed since your last read \(Owner's rebuild at "
                                r"\d{4}-\d\d-\d\d \d\d:\d\d UTC\); read it again")
READ_AGAIN = re.compile(r"this document changed since your last read \(.+'s \w[\w -]* at .+ UTC\); read it again")
FINISHED = "Owner's Rebuild finished: the document has a new draft"
REVISED = ("<text># A title\n\n## Intro\n\n<!-- p:p1 -->\nRevised from the comments.\n\n## FAQ\n\n<!-- p:p2 -->\n"
           "A question.\n</text>")
NO_FAQ_TEXT = "<text># A title\n\n## Intro\n\n<!-- p:p1 -->\nSome words.\n\n<!-- h:faq -->\n## FAQ\n</text>"


# ---- the two people

class Two:
    """A served instance with Owner (A) and Bea (B) signed in, and the helpers the tests share."""

    def __init__(self, s: dict, tmp_path: Path, browser):
        self.s, self.app, self.url = s, s["app"], s["url"]
        self.root: Path = s["cfg"].workspace
        self.folder = self.root / "docs" / DOC
        self.responses = tmp_path / "responses-default.json"
        with self.app.state.sessionmaker() as db:
            bea = accounts.create(db, BEA_EMAIL, "Bea", "password", "user", password=BEA_PASSWORD, approved_by="owner")
            db.commit()
            self.bea = db.get(Account, bea.id)
        self.a = Raw(self.url, token_for(s))                    # A over MCP (OAuth, as Claude Code)
        self.a.initialize()
        self.b = Raw(self.url, s["pat"](account=self.bea))      # B over MCP with her personal access token
        self.b.initialize()
        self.browser = browser
        self.contexts: dict[str, object] = {}
        self.errors: list[str] = []
        self.start_steps = self.steps()

    def close(self) -> None:
        self.a.close()
        self.b.close()
        for ctx in self.contexts.values():
            ctx.close()

    # MCP
    @staticmethod
    def tool(raw: Raw, name: str, **args) -> dict:
        return raw.tool(name, **args)["structuredContent"]

    def main(self) -> str:
        return self.tool(self.a, "status", doc=DOC)["main"]

    def steps(self) -> list[str]:
        return [row["id"] for row in self.tool(self.a, "status", doc=DOC)["steps"]]

    def text_at(self, step: str | None = None) -> dict[str, str]:
        path = heads._run_document(self.folder, heads.shown_step(self.folder, step or self.main()))
        return {e.id: e.text for e in Document.parse(path.read_text()).elements if e.id}

    def answers(self, *texts: str) -> None:
        self.responses.write_text(json.dumps(list(texts)))

    def comments(self) -> list[dict]:
        return self.tool(self.a, "comment_list", doc=DOC)["comments"]

    def finish(self, job: str, timeout: float = 120) -> str:
        """Wait until `job`'s row has settled (done, failed or cancelled): its status."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.app.state.sessionmaker() as db:
                row = db.get(Job, job)
                if row is not None and row.status not in ("queued", "running"):
                    return row.status
            time.sleep(0.1)
        raise AssertionError(f"job {job} did not finish")

    def done(self, started: dict) -> None:
        assert "job" in started and started["job"], started
        assert self.finish(started["job"]) == "done", (self.tool(self.a, "job_status", job=started["job"]),
                                                       self.tool(self.a, "job_result", job=started["job"]))

    @contextlib.contextmanager
    def hold(self):
        """The executor claims no job while this holds: a job submitted meanwhile stays live (queued)."""
        ex = self.app.state.executor
        with ex._tick_lock:
            ex._claim = lambda: None
        try:
            yield
        finally:
            del ex._claim

    # the graph and the audit
    def step_files(self) -> dict[str, object]:
        """step id -> its Step, read from the document's recipe."""
        return {st.id: st for st in (load_step(p) for p in sorted((self.folder / "recipe" / "steps").glob("*.md")))}

    def leaves(self) -> list[str]:
        """The steps nothing comes after: more than one is a branch."""
        steps = self.step_files()
        parents = {st.after for st in steps.values()}
        return sorted(i for i in steps if i not in parents)

    def new_steps(self) -> list:
        return [st for sid, st in self.step_files().items() if sid not in self.start_steps]

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True, check=True).stdout.strip()

    # the web app
    def http_web(self, email: str = "owner@example.com", password: str | None = None) -> httpx.Client:
        """An HTTP client signed in on the web app, sending what the page sends (cookie, CSRF header, Origin)."""
        from server.harness import OWNER_PASSWORD
        cookies, csrf = sign_in_raw(self.s["port"], email, password or OWNER_PASSWORD)
        return httpx.Client(base_url=self.url, timeout=60, headers={"Cookie": cookies, CSRF: csrf, "Origin": self.url})

    def page(self, who: str = "a", context: str | None = None):
        """A page on the document, signed in as A (the owner) or B (Bea). Pages of one `context` share a session."""
        from server.harness import OWNER_EMAIL, OWNER_PASSWORD
        name = context or who
        ctx = self.contexts.get(name)
        if ctx is None:
            ctx = self.browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
            email, password = (OWNER_EMAIL, OWNER_PASSWORD) if who == "a" else (BEA_EMAIL, BEA_PASSWORD)
            cookies, _ = sign_in_raw(self.s["port"], email, password)
            ctx.add_cookies([{"name": k, "value": v, "url": self.url} for k, v in (c.split("=", 1) for c in cookies.split("; "))])
            self.contexts[name] = ctx
        page = ctx.new_page()
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.goto(f"{self.url}/docs/{DOC}")
        page.wait_for_selector("html[data-dk-ready]")
        canvas(page)
        settled(page)
        return page


def canvas(page):
    page.wait_for_function("() => { const f = document.querySelector('iframe.cv'); const w = f && f.contentWindow;"
                           " return !!(w && w.__DK_HOST__ && w.document.querySelector('#insp p.blk.ed')); }",
                           timeout=30000)
    return next(f for f in page.frames if f.url.rstrip("/").endswith("/canvas"))


def settled(page) -> None:
    page.wait_for_function("() => DK.docRefreshes && DK.docRefreshes() === 0 && DK.commentLists() === 0", timeout=30000)


def type_edit(page, pid: str, more: str) -> None:
    """Type `more` at the end of paragraph `pid` in the canvas (an unsent hand edit)."""
    f = canvas(page)
    f.locator(f'#insp p.blk.ed[data-pid="{pid}"]').click()
    page.keyboard.press("End")
    page.keyboard.type(more)
    page.keyboard.press("Escape")


def shows(page, pid: str, text: str) -> None:
    """Wait until the canvas shows paragraph `pid` as `text` (the page has refreshed after someone else's change)."""
    f = canvas(page)
    f.wait_for_function("(a) => { const p = document.querySelector('#insp p.blk.ed[data-pid=\"' + a[0] + '\"]');"
                        " return p && p.textContent.trim().startsWith(a[1]); }", arg=[pid, text], timeout=20000)
    settled(page)


def rebuild_label(page) -> str:
    return page.evaluate("() => document.querySelector('#c-rb').hidden ? '' : document.querySelector('#c-rb').textContent")


def press_rebuild(page):
    """Rebuild in the top bar, then Rebuild now in the confirm: the POST's response."""
    f = canvas(page)
    page.click("#c-rb")
    f.wait_for_selector("#c-confirm")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(f"/api/docs/{DOC}/rebuild"),
                              timeout=30000) as resp:
        f.click("#c-cfgo")
    return resp.value


def web_comment(page, body: str, target: str) -> dict:
    """A comment the page adds (the canvas's Comment form goes through this same host action)."""
    f = canvas(page)
    return f.evaluate("(a) => window.__DK_HOST__.act('comment.add', { body: a[0], target: a[1], step: a[2] })",
                      [body, target, page.evaluate("(d) => DK.api('/api/docs/' + d).then((s) => s.open_on.step)", DOC)])


@pytest.fixture
def browser():
    pw_mod = pytest.importorskip("playwright.sync_api")
    pw = pw_mod.sync_playwright().start()
    try:
        b = pw.chromium.launch()
    except Exception as e:
        pw.stop()
        _skip_if_no_browser(e)
        raise
    yield b
    b.close()
    pw.stop()


@pytest.fixture
def two(served, tmp_path, browser):
    t = Two(served(), tmp_path, browser)
    yield t
    t.close()
    assert not t.errors, t.errors


# ---- busy

def test_ui_rebuild_mcp_write_gets_busy(two):
    a = two.page("a")
    before_text = two.text_at()
    with two.hold():
        type_edit(a, "p1", " A's edit.")
        r = press_rebuild(a)
        assert r.status == 200, r.text()
        job = r.json()["job"]
        steps = two.steps()
        out = two.b.tool("edit", doc=DOC, version=two.main(), paragraph="p2", text="B's edit.")
        busy = out["structuredContent"]
        assert out["isError"] is False, busy
        assert busy["busy"] is True and busy["job"] == job, busy
        assert (busy["by"], busy["via"], busy["action"]) == ("Owner", "in the web app", "Rebuild"), busy
        assert "(in the web app)" in busy["line"] and "Owner" in busy["line"], busy
        assert two.steps() == steps                                        # nothing was added for B
        st = two.tool(two.b, "job_status", job=job)
        assert st["status"] in ("queued", "running"), st
        with two.http_web() as web:                                        # the page's state carries the busy answer
            state = web.get(f"/api/docs/{DOC}/state").json()
        assert state["busy"]["job"] == job and state["busy"]["by"] == "Owner", state
    assert two.finish(job) == "done"
    after = two.text_at()
    assert after["p1"] == before_text["p1"] + " A's edit." and after["p2"] == before_text["p2"]
    with two.http_web() as web:
        assert web.get(f"/api/docs/{DOC}/state").json()["busy"] is None


def test_mcp_job_ui_buttons_disabled(two):
    a = two.page("a")
    with two.hold():
        started = two.tool(two.b, "review", doc=DOC, version=two.main())
        assert started.get("job"), started
        a.wait_for_function("() => { const b = document.querySelector('#c-busy');"
                            " return b && !b.hidden && b.textContent === 'Bea (via Claude Code) is running a review'; }",
                            timeout=15000)
        f = canvas(a)
        assert a.get_attribute("#c-rb", "aria-disabled") == "true" and a.is_visible("#c-rb")        # Rebuild
        f.wait_for_selector(".revbar button.btn.pri:disabled")                                       # Review
        assert a.is_hidden("#c-pub") or a.get_attribute("#c-pub", "aria-disabled") == "true"          # Publish
        type_edit(a, "p1", " Typed while Bea's review runs.")
        assert "error" not in web_comment(a, "Say who it is for.", "p2")
        a.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild (2 changes)'")
        assert a.get_attribute("#c-rb", "aria-disabled") == "true"
        a.click("#c-rb", force=True)                                       # disabled: no confirm, nothing sent
        a.wait_for_timeout(300)
        assert f.query_selector("#c-confirm") is None
        assert two.tool(two.b, "job_cancel", job=started["job"])["status"] == "cancelled"
    a.wait_for_function("() => document.querySelector('#c-busy') === null || document.querySelector('#c-busy').hidden",
                        timeout=15000)
    a.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild (2 changes)'"
                        " && document.querySelector('#c-rb').getAttribute('aria-disabled') !== 'true'", timeout=15000)
    assert len(two.comments()) == 1


def test_a_late_state_answer_never_puts_an_ended_job_back(two):
    """Refreshes overlap: one starts while Bea's job runs (her comment), the job is cancelled, and the cancel's refresh
    answers first. The older answer, landing last, is dropped: the ended job does not come back as "Bea (via Claude
    Code) is running a review" with Rebuild off (macOS CI, test_mcp_job_ui_buttons_disabled)."""
    a = two.page("a")
    held: dict = {"n": 0, "fetched": False, "late": False}

    def late(route):            # the first state load: read now (the job runs), answered after the newer one landed
        held["n"] += 1
        if held["n"] > 1:
            route.continue_()
            return
        r = route.fetch()
        held["fetched"] = True
        end = time.time() + 15
        while time.time() < end and not (held["n"] >= 2 and a.evaluate("() => DK.docRefreshes() <= 1")):
            a.wait_for_timeout(50)
        route.fulfill(response=r)
        held["late"] = True

    try:
        with two.hold():
            started = two.tool(two.b, "review", doc=DOC, version=two.main())
            a.wait_for_function("() => { const b = document.querySelector('#c-busy'); return b && !b.hidden; }", timeout=15000)
            a.route(f"**/api/docs/{DOC}", late)
            two.b.tool("comment_add", doc=DOC, body="Say who it is for.", target="p2")      # a refresh starts
            end = time.time() + 15
            while not held["fetched"]:
                assert time.time() < end, held
                a.wait_for_timeout(50)
            assert two.tool(two.b, "job_cancel", job=started["job"])["status"] == "cancelled"
        end = time.time() + 20
        while not held["late"]:
            assert time.time() < end, held
            a.wait_for_timeout(50)
        a.wait_for_function("() => DK.docRefreshes() === 0", timeout=15000)
        assert held["n"] >= 2, held
        assert a.evaluate("() => { const b = document.querySelector('#c-busy'); return !b || b.hidden; }"), \
            (a.inner_text("#c-busy"), held)
        assert a.get_attribute("#c-rb", "aria-disabled") != "true"
    finally:
        a.unroute_all(behavior="wait")

def test_comment_allowed_while_busy(two):
    a = two.page("a")
    with two.hold():
        type_edit(a, "p1", " A's edit.")
        r = press_rebuild(a)
        job = r.json()["job"]
        out = two.b.tool("comment_add", doc=DOC, body="Make the opening shorter.", target="p1")
        assert out["isError"] is False and "busy" not in out["structuredContent"], out
        cid = out["structuredContent"]["comment"]["id"]
    assert two.finish(job) == "done"
    assert [c["id"] for c in two.comments()] == [cid]                     # A's rebuild did not take B's comment
    two.answers(REVISED)
    two.done(two.tool(two.b, "rebuild", doc=DOC, version=two.main()))
    assert two.comments() == []
    assert two.text_at()["p1"] == "Revised from the comments."


def test_finished_notice_keeps_pending(two):
    a1 = two.page("a")
    a2 = two.page("a")                     # A's second page
    bp = two.page("b")                     # B's page
    type_edit(a1, "p2", " Unsent.")
    assert "error" not in web_comment(a1, "Name the reader.", "p2")
    a1.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild (2 changes)'")
    with two.hold():
        main = two.main()
        r = a2.evaluate("(a) => DK.api('/api/docs/' + a[0] + '/rebuild', { method: 'POST', body: { edits: "
                        "[{ step: a[1], target: 'p1', text: 'Changed on the second page.' }], comments: [] } })",
                        [DOC, heads.shown_step(two.folder, main)])
    assert two.finish(r["job"]) == "done"
    for p in (a1, a2, bp):
        p.wait_for_function("(t) => { const n = document.querySelector('#c-done'); return n && !n.hidden && n.textContent === t; }",
                            arg=FINISHED, timeout=15000)
    a1.reload()
    a1.wait_for_selector("html[data-dk-ready]")
    canvas(a1)
    settled(a1)
    a1.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild (2 changes)'", timeout=15000)
    assert [c["body"] for c in two.comments()] == ["Name the reader."]
    assert two.text_at()["p1"] == "Changed on the second page."


def test_mcp_changed_since_last_read(two):
    old = two.main()                                   # what B read
    a = two.page("a")
    type_edit(a, "p1", " A's edit.")
    r = press_rebuild(a)
    assert two.finish(r.json()["job"]) == "done"
    out = two.b.tool("review", doc=DOC, version=old)
    assert out["isError"] is True
    assert READ_AGAIN_REBUILD.search(out["structuredContent"]["error"]), out
    assert out["structuredContent"]["version"] == two.main()


# ---- per-paragraph edits

@pytest.mark.parametrize("client", ["ui", "mcp"])
def test_edit_untouched_paragraph_applies(two, client):
    base = two.main()
    original = two.text_at()
    if client == "ui":
        a = two.page("a")
        type_edit(a, "p2", " A on the old step.")          # on the draft as it was
        two.done(two.tool(two.b, "edit", doc=DOC, version=base, paragraph="p1", text="B changed the first."))
        settled(a)
        r = press_rebuild(a)
        assert r.status == 200, r.text()
        two.done(r.json())
        expect = {"p1": "B changed the first.", "p2": original["p2"] + " A on the old step."}
    else:
        two.done(two.tool(two.a, "edit", doc=DOC, version=base, paragraph="p1", text="A changed the first."))
        moved = two.main()
        out = two.tool(two.b, "edit", doc=DOC, version=base, paragraph="p2", text="B on the old step.")
        assert "conflict" not in out, out
        two.done(out)
        assert two.step_files()[two.main()].after == moved         # on the current draft, not on `base`
        expect = {"p1": "A changed the first.", "p2": "B on the old step."}
    now = two.text_at()
    assert (now["p1"], now["p2"]) == (expect["p1"], expect["p2"])
    assert len(two.leaves()) == 1, two.leaves()                    # no new branch


def _choose(page, which: str) -> None:
    """In the conflict box the page shows, pick `which` (keep, take or comment)."""
    f = canvas(page)
    f.wait_for_selector("#c-conflict")
    f.click(f"#c-conflict-{which}")


@pytest.mark.parametrize("client", ["ui", "mcp"])
def test_edit_changed_paragraph_conflict(two, client):
    base = two.main()
    original = two.text_at()
    if client == "mcp":
        two.done(two.tool(two.a, "edit", doc=DOC, version=base, paragraph="p1", text="Theirs."))
        head, steps = two.main(), two.steps()
        held = two.tool(two.b, "edit", doc=DOC, version=base, paragraph="p1", text="Mine.")
        assert held["conflict"] is True and "job" not in held, held
        assert (held["current_text"], held["base_text"], held["version"]) == ("Theirs.", original["p1"], head)
        taken = two.tool(two.b, "edit", doc=DOC, version=base, paragraph="p1", text="Mine.", on_conflict="take")
        assert taken == {**taken, "taken": True, "paragraph": "p1", "current_text": "Theirs.", "version": head}, taken
        assert two.steps() == steps
        com = two.tool(two.b, "edit", doc=DOC, version=base, paragraph="p1", text="Mine.", on_conflict="comment")
        assert com["target"] == "p1" and com["version"] == head and com["comment"], com
        assert two.steps() == steps
        (c,) = two.comments()
        assert c["id"] == com["comment"] and c["target"] == "p1" and "Mine." in c["body"]
        kept = two.tool(two.b, "edit", doc=DOC, version=base, paragraph="p1", text="Mine.", on_conflict="keep")
        two.done(kept)
        assert two.text_at()["p1"] == "Mine."
    else:
        a = two.page("a")
        type_edit(a, "p1", " Mine.")
        two.done(two.tool(two.b, "edit", doc=DOC, version=base, paragraph="p1", text="Theirs."))
        settled(a)
        head, steps = two.main(), two.steps()
        f = canvas(a)
        a.click("#c-rb")
        f.wait_for_selector("#c-confirm")
        with a.expect_response(lambda r: r.url.endswith("/rebuild")) as held:
            f.click("#c-cfgo")
        assert held.value.status == 409
        body = held.value.json()
        (cf,) = body["conflicts"]
        assert (cf["target"], cf["current_text"], cf["base_text"]) == ("p1", "Theirs.", original["p1"]), cf
        f.wait_for_selector("#c-conflict")
        choices = f.eval_on_selector_all("#c-conflict button", "(bs) => bs.map((b) => b.id)")
        assert {"c-conflict-keep", "c-conflict-take", "c-conflict-comment"} <= set(choices), choices
        assert two.steps() == steps                                         # held: nothing ran
        with a.expect_response(lambda r: r.url.endswith("/rebuild")) as took:
            _choose(a, "take")
        assert took.value.status == 200 and not took.value.json().get("job"), took.value.text()
        assert two.steps() == steps and two.text_at()["p1"] == "Theirs."
        a.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild'")   # the edit is dropped
        shows(a, "p1", "Theirs.")
        type_edit(a, "p1", " Mine again.")                                  # round 2: B changes it again; a comment
        two.done(two.tool(two.b, "edit", doc=DOC, version=two.main(), paragraph="p1", text="Theirs again."))
        shows(a, "p1", "Theirs again.")
        assert rebuild_label(a) == "Rebuild (1 change)"                     # the unsent edit is still there
        steps = two.steps()
        a.click("#c-rb")
        f.wait_for_selector("#c-confirm")
        f.click("#c-cfgo")
        with a.expect_response(lambda r: r.url.endswith("/rebuild") and r.status == 200) as com:
            _choose(a, "comment")
        assert not com.value.json().get("job"), com.value.text()
        (c,) = two.comments()
        assert c["target"] == "p1" and "Theirs. Mine again." in c["body"]
        assert two.steps() == steps and two.text_at()["p1"] == "Theirs again."
        shows(a, "p1", "Theirs again.")
        type_edit(a, "p1", " Keep this.")                                   # round 3: B changes it again; keep mine
        two.answers(REVISED)
        two.done(two.tool(two.b, "edit", doc=DOC, version=two.main(), paragraph="p1", text="Theirs a third time."))
        a.click("#c-rb")
        f.wait_for_selector("#c-confirm")
        f.click("#c-cfgo")
        with a.expect_response(lambda r: r.url.endswith("/rebuild") and r.status == 200) as kept:
            _choose(a, "keep")
        two.done(kept.value.json())
        edit_step = [st.id for st in two.new_steps() if st.action == "edit" and st.id.endswith("-owner")][-1]
        assert two.text_at(edit_step)["p1"] == "Theirs again. Keep this."      # mine, over theirs
        # this Rebuild also sent the open comment (the page sends every open comment): it was applied and resolved
        assert two.comments() == [] and two.text_at()["p1"] == "Revised from the comments."
        assert len(two.leaves()) == 1, two.leaves()
        return
    two.answers(REVISED)                                                    # the comment, applied by the next Rebuild
    two.done(two.tool(two.b, "rebuild", doc=DOC, version=two.main()))
    assert two.comments() == []
    assert len(two.leaves()) == 1, two.leaves()


def test_edit_on_removed_paragraph_offered_as_comment(two):
    base = two.main()
    original = two.text_at()
    two.answers(*[NO_FAQ_TEXT] * 4)                    # A's redraft drops p2 and keeps its heading
    two.done(two.tool(two.a, "draft", doc=DOC, version=base, instruction="Drop the FAQ's question."))
    assert "p2" not in two.text_at() and "h:faq" in two.text_at()
    steps = two.steps()
    held = two.tool(two.b, "edit", doc=DOC, version=base, paragraph="p2", text="A better question.")
    assert held["conflict"] is True and held["current_text"] is None and held["base_text"] == original["p2"], held
    assert held["offer"] == {"comment_on": "h:faq"}, held
    keep = two.b.tool("edit", doc=DOC, version=base, paragraph="p2", text="A better question.", on_conflict="keep")
    assert keep["isError"] is True and "gone" in keep["structuredContent"]["error"], keep
    com = two.tool(two.b, "edit", doc=DOC, version=base, paragraph="p2", text="A better question.", on_conflict="comment")
    assert com["target"] == "h:faq", com
    (c,) = two.comments()
    assert c["target"] == "h:faq" and "A better question." in c["body"]
    assert two.steps() == steps


def test_write_without_base_refused(two):
    old = two.main()
    two.done(two.tool(two.a, "edit", doc=DOC, version=old, paragraph="p1", text="Moved on."))
    steps, leaves = two.steps(), two.leaves()
    requests = sorted(two.root.rglob("publish_requests/*.yaml"))
    r = two.b.tool("edit", doc=DOC, paragraph="p2", text="No version.")
    assert r["isError"] and "version" in r["structuredContent"]["error"], r
    for name in ("review", "request_publish"):
        r = two.b.tool(name, doc=DOC, version=old)
        assert r["isError"] and READ_AGAIN.search(r["structuredContent"]["error"]), (name, r)
    assert two.steps() == steps and two.leaves() == leaves
    assert sorted(two.root.rglob("publish_requests/*.yaml")) == requests
    with two.app.state.sessionmaker() as db:
        assert not db.query(Job).filter(Job.tool == "publish").count()


# ---- races

def _race(two, a_web: httpx.Client, monkeypatch) -> tuple[httpx.Response, dict, str]:
    """A's web Rebuild (an edit on p2) and B's MCP edit (on p1) at one instant, from the same version. The executor's
    window between its live-row check and its insert is widened, so only its per-document lock can keep the second out."""
    real = jobs.enqueue

    def slow(root, req):
        time.sleep(0.5)
        return real(root, req)
    monkeypatch.setattr(jobs, "enqueue", slow)
    main = two.main()
    shown = heads.shown_step(two.folder, main)
    gate = threading.Barrier(2)
    got: dict = {}

    def web():
        gate.wait()
        got["a"] = a_web.post(f"/api/docs/{DOC}/rebuild",
                              json={"edits": [{"step": shown, "target": "p2", "text": "A's raced edit."}], "comments": []})

    def mcp():
        gate.wait()
        got["b"] = two.b.tool("edit", doc=DOC, version=main, paragraph="p1", text="B's raced edit.")["structuredContent"]
    threads = [threading.Thread(target=web), threading.Thread(target=mcp)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    monkeypatch.setattr(jobs, "enqueue", real)
    return got["a"], got["b"], main


def test_simultaneous_writes_start_one_job(two, monkeypatch):
    with two.http_web() as web:
        a, b, _ = _race(two, web, monkeypatch)
    a_job = a.json().get("job") if a.status_code == 200 else None
    b_job = b.get("job") if not b.get("busy") else None
    assert bool(a_job) != bool(b_job), (a.status_code, a.text, b)          # exactly one started
    winner = a_job or b_job
    if a_job:
        assert b["busy"] is True and b["job"] == winner, b
    else:
        assert a.status_code == 409 and a.json()["busy"] is True and a.json()["job"] == winner, a.text
    with two.app.state.sessionmaker() as db:
        assert db.query(Job).filter(Job.doc == DOC).count() == 1
    assert two.finish(winner) == "done"
    assert len(two.leaves()) == 1


def test_no_second_job_and_no_silent_branch(two, monkeypatch):
    base = two.main()
    a = two.page("a")
    type_edit(a, "p1", " One.")                                             # 1. A, in the web app
    two.done(press_rebuild(a).json())
    out = two.tool(two.b, "edit", doc=DOC, version=base, paragraph="p2", text="Two.")   # 2. B, on the old step
    assert "conflict" not in out, out
    two.done(out)
    held = two.tool(two.b, "edit", doc=DOC, version=base, paragraph="p1", text="Not mine.")   # 3. held, then taken
    assert held["conflict"] is True
    assert two.tool(two.b, "edit", doc=DOC, version=base, paragraph="p1", text="x", on_conflict="take")["taken"]
    with two.http_web() as web:                                             # 4. both at once: one job
        ra, rb, at = _race(two, web, monkeypatch)
        a_won = ra.status_code == 200
        assert a_won != (not rb.get("busy")), (ra.status_code, ra.text, rb)
        assert two.finish(ra.json()["job"] if a_won else rb["job"]) == "done"
        if a_won:                                                           # 5. the busy one tries again: it applies
            two.done(two.tool(two.b, "edit", doc=DOC, version=at, paragraph="p1", text="B's raced edit."))
        else:
            assert ra.status_code == 409 and ra.json()["busy"] is True, ra.text
            r = web.post(f"/api/docs/{DOC}/rebuild", json={"edits": [{"step": heads.shown_step(two.folder, at),
                                                                       "target": "p2", "text": "A's raced edit."}],
                                                            "comments": []})
            assert r.status_code == 200, r.text
            two.done(r.json())
    final = two.text_at()
    assert (final["p1"], final["p2"]) == ("B's raced edit.", "A's raced edit.")
    new = two.new_steps()
    assert [st.action for st in new] == ["edit"] * 4, [(st.id, st.action) for st in new]
    authors = [str(st.extra.get("by")).split(" (for ")[0] for st in new]
    assert set(authors) == {"owner", "bea"} and authors[:2] == ["owner", "bea"], authors
    assert len(two.leaves()) == 1, two.leaves()
    with two.app.state.sessionmaker() as db:
        assert db.query(Job).filter(Job.doc == DOC, Job.status.in_(("queued", "running"))).count() == 0
    with two.app.state.sessionmaker() as db:                                # every job names who asked for it
        who = {r.requester_id for r in db.query(Job).filter(Job.doc == DOC, Job.status == "done")}
    assert who == {two.s["owner"].user_id, two.bea.user_id}, who
