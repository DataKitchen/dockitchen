"""Write and review from the document view, in a browser (Step 2.5, Task 10): the first draft from the top bar, hand
edits and picks rebuilt with the confirm, a review from the text panel, a branch then Pick this version, comments and
claims in the text panel, hostile comment text shown as text, and after every job the status chip, the open panel and
the action agree with the document's state. Screenshot pairs against the mockup (confirm, picks, comments)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time

import pytest
import yaml

from .browser import app_server, wait_for_async
from .compare import box, mockup_page, set_viewport, shot_pair, styles
from .test_doc_page import bar, canvas, open_doc
from .workspace import DRAFT, _answers, _drafted, _js, build_app_ws

HOSTILE = ('<img src=x onerror="parent.__pwned=1"><script>parent.__pwned=2</script> שלום עולם 🚀 '
           + "x" * 300)
NOTE = ("The model makes the changes and reruns the steps after them. The new step shows here when it is done. "
        "Progress is in Jobs.")
REVIEW = "<text>1. [high] Cut the intro.\n2. [low] Add a link.</text>"
META = "## Apply\n1. [editor 1] Cut the intro.\n2. [editor 2] Add a link.\n## Rejected\n"


def _picks(f, doc: str) -> str:
    _drafted(f, doc)
    step = _js(f, "add", doc, "review", "--reviewers", "editor")["step"]
    _answers(f, REVIEW)
    _js(f, "run", doc, step, "--no-meta")
    _answers(f, META)
    _js(f, "meta-review", doc, step)
    return step


@pytest.fixture(scope="module")
def bws(tmp_path_factory):
    f = build_app_ws(tmp_path_factory.mktemp("actionspage"))
    for doc in ("edit-me", "review-me", "branch-me", "comment-me", "claim-me", "hostile", "comment-shot", "comment-act", "handpicked",
                "banner-me", "confirm-away", "diff-view", "retry-me"):
        _drafted(f, doc)
    st = f.docs / "handpicked" / "state.yaml"          # its meta-reviewer picks; the person applies
    st.write_text(yaml.safe_dump({**(yaml.safe_load(st.read_text()) or {}), "auto_meta": False}))
    _picks(f, "picks-shot")
    _js(f, "new", "seq", "--template", "post", "--input", "title=In sequence")
    _js(f, "comment", "add", "hostile", "--body", HOSTILE, "--step", "s001")
    _js(f, "comment", "add", "comment-shot", "--body", "Say who this is for.", "--step", "s001")
    _js(f, "comment", "add", "comment-act", "--body", "Name the reader.", "--step", "s001")
    retry = _js(f, "comment", "add", "retry-me", "--body", "Say who this is for.", "--step", "s001")["comment"]["id"]
    _js(f, "comment", "resolve", "retry-me", retry)
    _js(f, "new", "brief-cm", "--template", "post", "--input", "title=Brief with a comment")
    _js(f, "comment", "add", "brief-cm", "--body", "Say which release this is for.")       # on the brief, no paragraph
    f.responses.write_text("[]")
    env = {**os.environ, **f.env}
    for args in (("add", "-A"), ("commit", "-q", "-m", "more documents")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env=env)
    return f


@pytest.fixture(scope="module")
def bproc(_chromium, bws):
    p = app_server(bws.root, bws.env)
    yield p
    p.stop()


# ---------- helpers ----------

def state(page, doc: str) -> dict:
    return page.evaluate("(d) => DK.api('/api/docs/' + encodeURIComponent(d))", doc)


def answers(ws, *texts: str) -> None:
    ws.responses.write_text(json.dumps(list(texts)))


def confirm(f) -> dict:
    f.wait_for_selector("#c-confirm")
    return f.evaluate("""() => { const q = (s) => document.querySelector(s);
      return { title: q('#c-cft').textContent, items: [...document.querySelectorAll('#c-cflist li')].map((x) => x.textContent),
               cost: q('#c-cfcost').textContent, note: [...document.querySelectorAll('#c-confirm .cfbox > p')].map((x) => x.textContent),
               go: q('#c-cfgo').textContent, no: q('#c-cfno').textContent,
               focus: document.activeElement && document.activeElement.id }; }""")


JOB_POST = re.compile(r"/api/docs/[^/]+/(draft|rebuild|review|branch|loop)$")


def start_job(page, where, selector: str) -> str:
    """Click `selector` in `where` (the page or the canvas frame) and wait for the POST that starts the job: its id."""
    def starts(r):
        return r.request.method == "POST" and JOB_POST.search(r.url) and '"yes":false' not in (r.request.post_data or "")
    with page.expect_response(starts, timeout=30000) as resp:
        where.click(selector)
    out = resp.value.json()
    assert resp.value.status == 200 and out.get("job"), out
    return out["job"]


def wait_done(page, doc: str, job: str, timeout: float = 90) -> dict:
    """Job `job` (started on `doc`) has finished, and the page knows it."""
    deadline = time.time() + timeout
    while True:
        rows = page.evaluate("() => DK.api('/api/jobs').then((r) => r.jobs)")
        row = next((r for r in rows if r.get("job") == job), None)
        assert row is not None, f"job {job} is not listed"
        if row["status"] not in ("running", "queued"):
            break
        assert time.time() < deadline, f"the job on {doc} did not finish"
        time.sleep(0.4)
    page.wait_for_function("() => !(DK.jobs && DK.jobs.running && DK.jobs.running(%s))" % json.dumps(doc), timeout=60000)
    settled(page)
    return state(page, doc)


def open_settled(page, proc, path: str):
    """open_doc, then the page's first load and refreshes have landed (a late one would redraw under the test)."""
    f = open_doc(page, proc, path)
    settled(page)
    return f


def settled(page) -> None:
    """The refreshes the last change started have landed: no document refresh and no comment list in flight (each
    redraws the open panel, which would take a confirm or a reply form away under the test)."""
    page.wait_for_function("() => DK.docRefreshes() === 0 && DK.commentLists() === 0", timeout=30000)


def agree(page, doc: str) -> dict:
    """The status chip, the top bar's action and the box the text panel shows agree with the document's state."""
    s = state(page, doc)
    page.wait_for_function("(w) => document.querySelector('#c-status').textContent === w", arg=s["word"], timeout=30000)
    want = s["action"]["label"] if s["action"] else None
    page.wait_for_function("(w) => { const b = document.querySelector('#c-rb'); return w === null ? b.hidden : (!b.hidden && b.textContent === w); }",
                           arg=want, timeout=30000)
    f = canvas(page)
    o = s["open_on"]
    if o["panel"] != "diagram":
        f.wait_for_function("(st) => DKCanvas.current().step === st", arg=o["step"], timeout=30000)
        assert f.is_visible("#insp.open")
    return s


# ---------- the first draft ----------

def test_write_first_draft_from_top_bar(page, bproc, bws):
    doc = bws.docs_by_state["brief-only"]
    answers(bws, DRAFT)
    f = open_settled(page, bproc, f"/docs/{doc}")
    assert bar(page)["rb"] == "Write the first draft"
    page.click("#c-rb")
    c = confirm(f)
    assert c["title"] == "Write the first draft?" and c["go"] == "Write it now" and c["no"] == "Cancel"
    assert c["cost"] == "About 1 model call." and c["items"][0].endswith(" writes a draft from the brief.")
    assert c["focus"] == "c-cfgo"
    f.click("#c-cfno")                                               # Cancel: nothing runs
    assert f.locator("#c-confirm").count() == 0 and state(page, doc)["key"] == "brief"
    page.click("#c-rb")
    confirm(f)
    s = wait_done(page, doc, start_job(page, f, "#c-cfgo"))
    assert s["key"] == "draft" and s["last_step"]
    agree(page, doc)


# ---------- rebuild with hand edits ----------

def test_edit_then_rebuild_n_changes(page, bproc, bws):
    doc = "edit-me"
    f = open_settled(page, bproc, f"/docs/{doc}")
    assert bar(page)["rb"] == "Rebuild" and page.get_attribute("#c-rb", "aria-disabled") == "true"
    p = f.locator("#insp p.blk.ed").first
    p.click()
    page.keyboard.press("End")
    page.keyboard.type(" Edited by hand.")
    page.keyboard.press("Escape")
    page.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild (1 change)'")
    page.click("#c-rb")
    c = confirm(f)
    assert c["title"] == "Rebuild with these changes?" and c["go"] == "Rebuild now"
    assert any(i.endswith(": 1 hand edit (no model call)") for i in c["items"]), c
    assert c["cost"].startswith("No model calls") and c["note"][-1] == NOTE
    s = wait_done(page, doc, start_job(page, f, "#c-cfgo"))
    assert s["last_step"]["id"] != "s001"
    agree(page, doc)
    f = canvas(page)
    f.wait_for_function("() => document.querySelector('#ibody').textContent.includes('Edited by hand.')")
    assert bar(page)["rb"] == "Rebuild" and page.get_attribute("#c-rb", "aria-disabled") == "true"   # all sent


def test_opening_a_panel_cancels_the_rebuild_confirm(page, bproc, bws):
    """0.6: the Rebuild confirm does not stay up behind the Publish box (or under a box opened on the canvas); the
    unsent change is kept for the next Rebuild."""
    f = open_settled(page, bproc, "/docs/confirm-away")
    f.locator("#insp p.blk.ed").first.click()
    page.keyboard.press("End")
    page.keyboard.type(" Edited by hand.")
    page.keyboard.press("Escape")
    page.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild (1 change)'")
    page.click("#c-rb")
    assert confirm(f)["title"] == "Rebuild with these changes?"
    page.click("#c-pub")
    page.wait_for_selector(".pubpanel")
    assert f.locator("#c-confirm").count() == 0
    page.click(".pubpanel .ih button:has-text('Close')")
    assert page.locator(".pubpanel").count() == 0 and f.locator("#c-confirm").count() == 0
    assert bar(page)["rb"] == "Rebuild (1 change)"
    page.click("#c-rb")                                              # a box opened on the canvas cancels it too
    confirm(f)
    assert f.evaluate("() => DKCanvas.open(DKCanvas.current().step)")
    assert f.locator("#c-confirm").count() == 0
    page.click("#c-rb")                                              # and the confirm still works after that
    confirm(f)
    f.click("#c-cfno")
    assert f.locator("#c-confirm").count() == 0 and bar(page)["rb"] == "Rebuild (1 change)"


def _hand_edit(page, f, k: int, keys) -> None:
    f.locator("#insp p.blk.ed").nth(k).click()
    keys()
    page.keyboard.press("Escape")
    f.wait_for_function("(k) => document.querySelectorAll('#insp p.blk.ed')[k].classList.contains('edited')", arg=k)


def _shown(f, k: int) -> dict:
    return f.evaluate("""(k) => { const b = document.querySelectorAll('#insp p.blk.ed')[k];
      return { dels: [...b.querySelectorAll('del.ed-del')].map((x) => x.textContent),
               inss: [...b.querySelectorAll('mark.ed-ins')].map((x) => x.textContent),
               order: [...b.querySelectorAll('del.ed-del, mark.ed-ins')].map((x) => x.tagName),
               text: b.textContent }; }""", k)


def test_a_rewritten_paragraph_shows_old_then_new_whole_and_a_small_edit_word_by_word(page, bproc, bws):
    """0.6: a paragraph mostly rewritten shows the old text struck through, then the new text, each whole (not a word
    diff that keeps the small shared words and reads as a jumble); a small edit keeps word marks, each changed stretch
    old words then new words. Only the display changes: the edit sent to Rebuild is the new text."""
    f = open_settled(page, bproc, "/docs/diff-view")
    olds = f.evaluate("() => [...document.querySelectorAll('#insp p.blk.ed')].map((b) => b.textContent)")
    assert len(olds) >= 2, olds
    new = "Some say a one page note, settled the day you decide, says it in so many words."   # shares "Some", "words."

    def rewrite():
        page.keyboard.press("ControlOrMeta+a")
        page.keyboard.type(new)
    _hand_edit(page, f, 0, rewrite)
    s = _shown(f, 0)
    assert s["order"] == ["DEL", "MARK"], s
    assert " ".join(s["dels"][0].split()) == " ".join(olds[0].split()) and s["inss"] == [new], s

    def tweak():                                                     # "A question." -> "The question.": one word
        page.keyboard.press("ControlOrMeta+a")
        page.keyboard.type("The question.")
    assert olds[1] == "A question."
    _hand_edit(page, f, 1, tweak)
    s = _shown(f, 1)
    assert s["order"] == ["DEL", "MARK"] and s["dels"] == ["A"] and s["inss"] == ["The"], s
    assert s["text"] == "A The question.", s
    assert sorted(f.evaluate("() => DKCanvas.changes().edits.map((e) => e.text)")) == sorted([new, "The question."])


# ---------- rebuild with picks ----------

def test_picks_switch_then_rebuild_n_picks(page, bproc, bws):
    doc = bws.docs_by_state["waiting-picks"]
    f = open_settled(page, bproc, f"/docs/{doc}")
    assert bar(page)["rb"] == "Rebuild (2 picks)"
    f.locator("#insp .swrow input[type=checkbox]").first.uncheck()
    page.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild (1 pick)'")
    page.click("#c-rb")
    c = confirm(f)
    assert c["title"] == "Rebuild with these changes?"
    assert any(i.startswith("Review points: 1 point switched on (1 changed from the meta-reviewer's picks)") for i in c["items"]), c
    assert c["cost"] == "About 1 model call."
    page.keyboard.press("Escape")                                    # Escape cancels; the switch stays
    assert f.locator("#c-confirm").count() == 0
    assert bar(page)["rb"] == "Rebuild (1 pick)"
    answers(bws, DRAFT)
    page.click("#c-rb")
    confirm(f)
    s = wait_done(page, doc, start_job(page, f, "#c-cfgo"))
    assert s["key"] != "picks"
    agree(page, doc)
    # D1c: the person's apply is the current version, so the switches stay live and start as their list
    f = _open_picks(page)
    f.wait_for_selector("#insp .swrow input[type=checkbox]")
    assert f.locator("#insp .dkapplied").count() == 0
    first = f.locator("#insp .swrow input[type=checkbox]").first
    assert first.is_enabled() and not first.is_checked()
    assert f.locator("#insp .swrow .swstate").first.text_content() == "you removed it"
    assert f.locator("#insp .swrow input[type=checkbox]").nth(1).is_checked()
    assert f.text_content("#insp .swhelp").startswith("Switched on points go into the next version. Your last picks start on")
    first.check()
    page.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild (2 picks)'")
    first.uncheck()                                                  # back to the applied list: nothing to send
    page.wait_for_function("() => !/picks?\\)/.test(document.querySelector('#c-rb').textContent)")
    # a step on top of the applied draft: rerunning the apply would drop it, so the switches grey, saying why
    _js(bws, "add", doc, "revise", "--body", "Shorter.")
    open_settled(page, bproc, f"/docs/{doc}")
    f = _open_picks(page)
    f.wait_for_selector("#insp .dkapplied")
    assert f.text_content("#insp .dkapplied").startswith("The draft has changed since this review's points were applied")
    assert f.evaluate("() => [...document.querySelectorAll('#insp .swtoggle input')].every((i) => i.disabled)")


def test_a_live_redraw_keeps_keyboard_focus_on_its_box(page, bproc, bws):
    """0.7.2: a live refresh (a doc event, which may land any time after a job) redraws every box; a box that had
    keyboard focus keeps it, so an Enter pressed after the redraw still opens it (CI flake: the picks box never
    opened in test_picks_switch_then_rebuild_n_picks)."""
    f = open_settled(page, bproc, f"/docs/{bws.docs_by_state['waiting-picks']}")
    f.evaluate("() => { const b = document.getElementById('histbtn'); if (!b.hidden && b.getAttribute('aria-pressed') === 'true') b.click(); }")
    f.evaluate("() => [...document.querySelectorAll('.card')].find((c) => !c.dataset.id.endsWith('-pick')).click()")
    f.focus('.card[data-id$="-pick"]')
    f.evaluate("() => DKCanvas.refresh()")                          # the redraw lands between the focus and the key
    assert f.evaluate("() => document.activeElement.matches('.card[data-id$=\"-pick\"]')")
    page.keyboard.press("Enter")
    f.wait_for_function("() => (DKCanvas.current().node || '').endsWith('-pick')")


def _open_picks(page):
    """The meta-reviewer's box, its history unfolded, opened with the keyboard (the open panel covers the card)."""
    f = canvas(page)
    f.evaluate("() => { const b = document.getElementById('histbtn'); if (!b.hidden && b.getAttribute('aria-pressed') === 'true') b.click(); }")
    f.focus('.card[data-id$="-pick"]')
    page.keyboard.press("Enter")
    return f


# ---------- review ----------

def test_review_bar_says_what_a_review_does(page, bproc, bws):
    """One reviewer is "1 reviewer"; with the meta-reviewer applying on its own a review makes a new version, without
    it the meta-reviewer only picks and nothing changes until Rebuild (one call fewer)."""
    f = open_settled(page, bproc, "/docs/review-me")
    assert f.text_content(".revbar .revtxt span") == "1 reviewer, then the meta-reviewer makes a new version · about 3 model calls"
    f.click(".revbar button.btn.pri")
    assert f.text_content(".revconfirm span").startswith("Run 1 reviewer and the meta-review on the draft after ")
    f = open_settled(page, bproc, "/docs/handpicked")
    assert f.text_content(".revbar .revtxt span") == ("1 reviewer, then the meta-reviewer picks the points; nothing changes"
                                                      " until you press Rebuild · about 2 model calls")


def test_a_refresh_keeps_the_review_confirm_open(page, bproc, bws):
    """A doc event's refresh (a teammate's comment, a job ending elsewhere) lands while "Run reviews" asks: the question
    stays, and Yes still starts the review; the panel redraws once it is answered (macOS CI: the redraw took the box
    away under the click)."""
    f = open_settled(page, bproc, "/docs/review-me")
    f.click(".revbar button.btn.pri")
    f.wait_for_selector(".revconfirm:not([hidden])")
    page.evaluate("() => document.querySelector('iframe.cv').contentWindow.DKCanvas.refresh().then(() => true)")
    settled(page)
    assert f.locator(".revconfirm:not([hidden])").count() == 1
    f.click(".revconfirm button:has-text('Cancel')")
    f.wait_for_function("() => !document.querySelector('.revconfirm:not([hidden])')")


def test_review_from_text_panel(page, bproc, bws):
    """Run reviews: the reviewers, the meta-reviewer, then its picks applied as a new version (one job)."""
    doc = "review-me"
    f = open_settled(page, bproc, f"/docs/{doc}")
    n = int(re.match(r"\d+", f.text_content(".revbar .revtxt span")).group(0))
    answers(bws, *([REVIEW] * n), META, DRAFT)
    f.click(".revbar button.btn.pri")
    s = wait_done(page, doc, start_job(page, f, "text=Yes, run reviews"))
    assert s["key"] == "draft" and s["last_step"]["id"] != "s001"
    # B1: "The review is running. Progress is in Jobs." does not outlive the job: a short done note, then nothing
    f = canvas(page)
    f.wait_for_function("() => { const b = document.getElementById('banner'); return b.hidden || "
                        "document.getElementById('btext').textContent.startsWith('Done.'); }", timeout=15000)
    f.wait_for_function("() => document.getElementById('banner').hidden", timeout=15000)
    agree(page, doc)
    f = canvas(page)
    f.evaluate("() => { const b = document.getElementById('histbtn'); if (!b.hidden && b.getAttribute('aria-pressed') === 'true') b.click(); }")
    assert f.locator(".card:has-text('Meta-reviewer picks the points')").count() == 1


BANNER = "() => { const b = document.getElementById('banner'); return b.hidden ? null : document.getElementById('btext').textContent; }"


def test_a_job_banner_clears_when_the_host_says_the_job_is_gone_and_can_be_dismissed(page, bproc):
    """B1 (0.5.1 bug): the 'ok' banner from a started job stayed up after the job finished. With a stubbed host: the
    banner waits while the host's wait says a job runs, becomes a done note when it no longer does, and hides; the x
    button hides a banner at once."""
    f = open_settled(page, bproc, "/docs/banner-me")
    f.evaluate("""() => { const h = window.__DK_HOST__, real = h.act.bind(h); window.__realAct = real;
      h.act = (n, p) => (n === 'review' && !(p && p.yes === false) ? Promise.resolve({ job: 'stub-job' }) : real(n, p)); }""")
    push = "(w) => { const h = window.__DK_HOST__; h.wait = w; return h.data().then((d) => h._data.forEach((cb) => cb(d))); }"
    f.click(".revbar button.btn.pri")
    f.click("text=Yes, run reviews")
    f.wait_for_function("() => !document.getElementById('banner').hidden && "
                        "document.getElementById('btext').textContent === 'The review is running. Progress is in Jobs.'")
    assert f.locator("#banner button.bxx[aria-label='Dismiss']").count() == 1
    f.evaluate(push, "Wait: Review running")                      # the job is on the document: the banner stays
    assert f.evaluate(BANNER) == "The review is running. Progress is in Jobs."
    f.evaluate(push, "")                                          # the job is gone: a short done note, then nothing
    assert f.evaluate(BANNER) == "Done. The canvas is up to date."
    f.wait_for_function("() => document.getElementById('banner').hidden", timeout=10000)
    # the x hides a running banner at once
    f.click(".revbar button.btn.pri")
    f.click("text=Yes, run reviews")
    f.wait_for_function("() => !document.getElementById('banner').hidden")
    f.click("#banner button.bxx")
    assert f.evaluate(BANNER) is None
    f.evaluate("() => { window.__DK_HOST__.act = window.__realAct; }")


def test_a_job_that_ends_before_the_canvas_sees_it_run_still_clears_the_banner(page, bproc):
    """A fast job (the fake model) can start and end before any data the canvas gets says it runs: overlapping
    refreshes keep only the newest. The one push it gets then says no job, within 3 s of the banner, when the canvas
    cannot tell it from data older than the job. No later push comes, yet the banner must not stay 'running'."""
    f = open_settled(page, bproc, "/docs/banner-me")
    f.evaluate("""() => { const h = window.__DK_HOST__, real = h.act.bind(h); window.__realAct = real;
      h.act = (n, p) => (n === 'review' && !(p && p.yes === false) ? Promise.resolve({ job: 'stub-job' }) : real(n, p)); }""")
    push = "(w) => { const h = window.__DK_HOST__; h.wait = w; return h.data().then((d) => h._data.forEach((cb) => cb(d))); }"
    f.click(".revbar button.btn.pri")
    f.click("text=Yes, run reviews")
    f.wait_for_function("() => !document.getElementById('banner').hidden && "
                        "document.getElementById('btext').textContent === 'The review is running. Progress is in Jobs.'")
    f.evaluate(push, "")                                          # the only push: the job is already gone
    f.wait_for_function("() => { const b = document.getElementById('banner'); return b.hidden || "
                        "document.getElementById('btext').textContent.startsWith('Done.'); }", timeout=10000)
    f.evaluate("() => { window.__DK_HOST__.act = window.__realAct; }")


# ---------- branch, then pick a version ----------

def test_the_open_box_stays_until_the_new_steps_box_is_drawn(page, bproc):
    """While a job runs, the state can name its new step before the canvas's data has that step's box (a branch did).
    The box that is open stays open, and the canvas moves to the new step as soon as its box is there: before, the
    panel closed and never opened again."""
    f = open_settled(page, bproc, "/docs/banner-me")
    assert f.evaluate("() => DKCanvas.current().step") == "s001"
    push = """(ready) => { const h = window.__DK_HOST__; h.openOn = { step: 's999', panel: 'text' };
      return h.data().then((d) => {
        if (ready) d.nodes.push({ ...d.nodes.find((n) => n.id === 's001-out'), id: 's999-out' });
        h._data.forEach((cb) => cb(d)); }); }"""
    for _ in range(2):                                            # a second refresh without the box changes nothing
        f.evaluate(push, False)
        assert f.evaluate("() => DKCanvas.current().step") == "s001" and f.is_visible("#insp.open")
    f.evaluate(push, True)
    assert f.evaluate("() => DKCanvas.current().step") == "s999" and f.is_visible("#insp.open")
    f.evaluate("() => document.getElementById('iclose').click()")
    f.evaluate(push, True)                                        # closed by the person: a refresh leaves it closed
    assert f.evaluate("() => DKCanvas.current().step") is None


def test_branch_then_pick_version(page, bproc, bws):
    doc = "branch-me"
    f = open_settled(page, bproc, f"/docs/{doc}")
    answers(bws, DRAFT, DRAFT)
    # what the canvas's Branch dialog sends (the dialog is the canvas's own); the app then asks with the CLI's ceiling
    f.evaluate("""() => { window.__res = null; window.__DK_HOST__.act('branch', { step: 's001', then: 'none', pick: '', ceiling: 99,
      versions: [{ name: 'short', label: 'Short cut', instruction: 'Shorter.' }, { name: 'long', label: 'Long form', instruction: 'Longer.' }] })
      .then((r) => { window.__res = r; }); }""")
    c = confirm(f)
    assert c["title"] == "Write these versions?" and c["go"] == "Run the branch"
    assert c["items"] == ["Short cut: Shorter.", "Long form: Longer."]
    ceiling = int(re.fullmatch(r"Up to (\d+) model calls\.", c["cost"]).group(1))
    assert ceiling != 99                                         # the CLI's plan, not the canvas's own count
    job = start_job(page, f, "#c-cfgo")
    f.wait_for_function("() => window.__res !== null")
    assert f.evaluate("() => window.__res.message") == f"The versions are being written, up to {ceiling} model calls. Progress is in Jobs."
    s = wait_done(page, doc, job)
    assert s["key"] == "versions" and {v["name"]: v["label"] for v in s["versions"]} == {"short": "Short cut", "long": "Long form"}
    agree(page, doc)
    f = canvas(page)
    other = next(v for v in s["versions"] if not v["picked"])
    f.click(f'.lanebtn[data-lane="{other["name"]}"]')
    c = confirm(f)
    label = other["label"]
    assert c["title"] == f"Pick the {label} version?" and c["go"] == f"Pick {label}" and c["cost"] == "No model calls."
    assert c["items"] == [f"Publish and the Documents list follow the {label} version.",
                          "The other version stays on the canvas. Nothing is deleted."]
    f.click("#c-cfgo")
    wait_for_async(page, "(d) => DK.api('/api/docs/' + d).then((s) => s.versions.some((v) => v.picked && v.name === %s))"
                   % json.dumps(other["name"]), arg=doc)
    canvas(page).wait_for_selector(f'.lanebtn[data-lane="{other["name"]}"]:has-text("Picked")')
    agree(page, doc)


# ---------- comments and claims in the text panel ----------

def test_comment_add_reply_resolve_in_panel(page, bproc, bws):
    doc = "comment-me"
    f = open_settled(page, bproc, f"/docs/{doc}")
    settled(page)                     # a redraw under the mouse would move the one Comment button to another block
    f.hover('#insp p.blk[data-pid="p1"]')
    f.wait_for_selector('button.pcm[aria-label="Comment on paragraph 1"]:not([hidden])')
    f.click('button.pcm[aria-label="Comment on paragraph 1"]')
    f.fill(".cform textarea", "Make it shorter.")
    f.click(".cform button[type=submit]")
    # the canvas's inline note is the comment; the thread below shows what it is on, the replies and the buttons
    f.wait_for_selector("#insp .cm:not(.dkthread) p:has-text('Make it shorter.')")
    f.wait_for_selector(".dkthreads .dkthread")
    settled(page)
    assert f.text_content(".dkthreads h3") == "Comments on this step (1 open)"
    assert f.text_content(".dkthread .who") == "On p1 · You"
    assert "Make it shorter." not in f.text_content(".dkthread")
    page.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild (1 change)'")
    settled(page)
    f.click(".dkthread button:has-text('Reply')")
    f.fill(".dkrform textarea", "Shorter how?")
    f.click(".dkrform button[type=submit]")
    f.wait_for_selector(".dkthread .dkreply:has-text('Shorter how?')")
    settled(page)
    f.click(".dkthread button:has-text('Resolve')")
    f.wait_for_selector(".dkthread.done")
    settled(page)
    assert "resolved" in f.text_content(".dkthread.done .who")
    assert f.locator(".dkthread.done button:has-text('Resolve')").count() == 0
    page.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild'")   # nothing left to send
    listed = page.evaluate("(d) => DK.api('/api/docs/' + d + '/comment.list', { method: 'POST', body: {} })", doc)["comments"]
    top = next(c for c in listed if not c.get("thread_parent"))
    assert top["status"] == "resolved" and any(c.get("thread_parent") == top["id"] for c in listed)


def test_try_again_on_a_resolved_comment(page, bproc, bws):
    """0.6.2 D: a resolved comment's thread has Try again…; the hint opens it again, shown under it, and the next Rebuild
    counts it as a change."""
    doc = "retry-me"
    f = open_settled(page, bproc, f"/docs/{doc}")
    f.wait_for_selector(".dkthreads .dkthread.done")
    settled(page)
    assert [t.strip() for t in f.locator(".dkthread.done .dkacts button").all_text_contents()] == ["Try again…"]
    f.click(".dkthread button:has-text('Try again…')")
    f.click(".dkrform button:has-text('Cancel')")
    assert f.locator(".dkrform").count() == 0
    f.click(".dkthread button:has-text('Try again…')")
    f.fill(".dkrform textarea", "Developers <b>new</b> to it.")
    f.click(".dkrform button[type=submit]")
    f.wait_for_selector(".dkthread:not(.done) .dkhint")
    settled(page)
    assert f.text_content(".dkthread .dkhint") == "Try again: Developers <b>new</b> to it."
    assert [t.strip() for t in f.locator(".dkthread .dkacts button").all_text_contents()][:2] == ["Reply", "Resolve"]
    page.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild (1 change)'")
    listed = page.evaluate("(d) => DK.api('/api/docs/' + d + '/comment.list', { method: 'POST', body: {} })", doc)["comments"]
    (top,) = listed
    assert top["status"] == "open" and top["hint"] == "Developers <b>new</b> to it."


def test_comment_action_button_only_on_the_inline_note(page, bproc, bws):
    """A DKCanvas.commentActions button ("Make this a rule" and the like) shows once: on the canvas's inline note of an
    open comment, never again on the thread below (which keeps Reply and Resolve), and not once it is resolved."""
    f = open_settled(page, bproc, "/docs/comment-act")
    f.wait_for_selector(".dkthreads .dkthread")
    f.evaluate("() => DKCanvas.commentActions.add({ label: 'Try this action', run() { window.__ran = 1; } })")
    f.wait_for_selector("#insp button:has-text('Try this action')")
    page.wait_for_timeout(300)
    assert f.locator("#insp button:has-text('Try this action')").count() == 1
    assert f.locator("#insp .cm:not(.dkthread) button:has-text('Try this action')").count() == 1
    assert f.locator(".dkthread button:has-text('Try this action')").count() == 0
    assert [t.strip() for t in f.locator(".dkthread .dkacts button").all_text_contents()] == ["Reply", "Resolve"]
    # resolved: no comment action on its note any more, and the note redraws without a reload
    f.click(".dkthread button:has-text('Resolve')")
    f.wait_for_selector(".dkthread.done")
    f.wait_for_selector("#insp .cm.done:not(.dkthread)")
    f.wait_for_function("() => ![...document.querySelectorAll('#insp button')].some((b) => b.textContent === 'Try this action')")
    assert f.locator("#insp button:has-text('Try this action')").count() == 0


def test_comment_the_canvas_draws_nowhere_shows_body_and_actions_in_its_thread(page, bproc, bws):
    """A comment on the whole brief has no inline note in the brief's box: its thread shows the body and the comment
    actions ("Make this a rule" and the like) instead, once; Reply and Resolve stay."""
    f = open_settled(page, bproc, "/docs/brief-cm")
    f.focus('.card[data-id="seed-brief"]')
    page.keyboard.press("Enter")
    f.wait_for_selector(".dkthreads .dkthread")
    settled(page)
    f.evaluate("() => DKCanvas.commentActions.add({ label: 'Try this action', run(c) { window.__ran = c.body; } })")
    t = f.locator(".dkthread")
    t.locator("button:has-text('Try this action')").wait_for()
    assert f.locator("#insp .cm:not(.dkthread)").count() == 0                   # the canvas drew no note of it
    assert t.locator(".dkbody").inner_text() == "Say which release this is for."
    assert t.locator(".who").inner_text().startswith("On the whole text · You · ")
    labels = [x.strip() for x in t.locator(".dkacts button").all_text_contents()]
    assert labels.count("Try this action") == 1 and labels.count("Make this a rule") == 1
    assert labels[:2] == ["Reply", "Resolve"]
    t.locator("button:has-text('Try this action')").click()
    assert f.evaluate("() => window.__ran") == "Say which release this is for."
    t.locator("button:has-text('Make this a rule')").click()                     # the app's dialog, as from a note
    page.wait_for_selector(".ac-dlg")
    page.keyboard.press("Escape")


def test_claim_line_and_unclaim(page, bproc, bws):
    doc = "claim-me"
    f = open_settled(page, bproc, f"/docs/{doc}")
    f.wait_for_selector(".dkclaim:has-text('No one is working on this.')")
    f.click(".dkclaim button:has-text('Claim')")
    f.wait_for_selector(".dkclaim:has-text('is working on this until')")
    text = f.text_content(".dkclaim .dkclaimtext")
    assert re.fullmatch(r"pat is working on this until ([A-Z][a-z]{2} \d{1,2}, )?\d\d:\d\d", text), text
    f.click(".dkclaim button:has-text('Unclaim')")
    f.wait_for_selector(".dkclaim:has-text('No one is working on this.')")
    assert page.evaluate("(d) => DK.api('/api/docs/' + d + '/claims', { method: 'POST', body: {} })", doc)["claims"] == []


def test_hostile_comment_text(page, bproc, bws):
    """Review Focus 3: a comment with markup, RTL, emoji and a long unbroken word shows as text, at 390 px too."""
    set_viewport(page, 390)
    f = open_settled(page, bproc, "/docs/hostile")
    f.wait_for_selector(".dkthreads .dkthread")
    body = f.text_content("#insp .cm:not(.dkthread) p")         # the canvas's inline note shows the body
    assert body.startswith('<img src=x onerror="parent.__pwned=1"><script>') and "שלום עולם 🚀" in body
    assert f.locator(".dkthreads img, .dkthreads script, #insp .cm img, #insp .cm script").count() == 0
    assert f.locator(".dkthread > p").count() == 0                # not shown twice
    page.wait_for_timeout(300)
    assert page.evaluate("() => window.__pwned === undefined") and f.evaluate("() => window.__pwned === undefined")
    assert f.evaluate("() => { const b = document.getElementById('ibody'); return b.scrollWidth <= b.clientWidth + 1; }")
    assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
    assert f.evaluate("() => { const t = document.querySelector('.dkthread'); return t.scrollWidth <= t.clientWidth + 1; }")


# ---------- after each job: the chip, the panel and the action agree ----------

def test_status_panel_action_agree_after_each(page, bproc, bws):
    doc = "seq"
    f = open_settled(page, bproc, f"/docs/{doc}")
    assert agree(page, doc)["key"] == "brief"
    answers(bws, DRAFT)                                              # 1. the first draft
    page.click("#c-rb")
    confirm(f)
    wait_done(page, doc, start_job(page, f, "#c-cfgo"))
    assert agree(page, doc)["key"] == "draft"
    f = canvas(page)                                                 # 2. a review and its picks applied
    n = int(re.match(r"\d+", f.text_content(".revbar .revtxt span")).group(0))
    answers(bws, *([REVIEW] * n), META, DRAFT)
    f.click(".revbar button.btn.pri")
    wait_done(page, doc, start_job(page, f, "text=Yes, run reviews"))
    assert agree(page, doc)["key"] == "draft"
    f = canvas(page)                                                 # 3. a hand edit, rebuilt
    f.locator("#insp p.blk.ed").first.click()
    page.keyboard.press("End")
    page.keyboard.type(" Third.")
    page.keyboard.press("Escape")
    page.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild (1 change)'")
    page.click("#c-rb")
    confirm(f)
    wait_done(page, doc, start_job(page, f, "#c-cfgo"))
    assert agree(page, doc)["key"] == "draft"
    # a second job while one runs is refused, and the bar says to wait
    d = bws.root / ".dockitchen" / "jobs" / "j20261213-235959-0f0f0f"
    (d / "files").mkdir(parents=True)
    (d / "log.txt").write_text("")
    from dockitchen import jobs
    (d / "job.json").write_text(json.dumps({"id": d.name, "tool": "review", "doc": doc, "calls": [["status", doc]],
                                            "status": "running", "pid": None, "workspace": str(bws.root),
                                            "started_at": jobs._now(), "estimate_calls": 2}))
    try:
        page.evaluate("(d) => DK.emit('doc', { doc: d })", doc)
        s = agree(page, doc)
        assert s["key"] == "running" and bar(page)["rb"] is None
        f = canvas(page)
        assert f.evaluate("() => window.__DK_HOST__.wait") == "Wait: Review running"
        err = f.evaluate("() => window.__DK_HOST__.act('review', { step: 's001' }).then(() => null, (e) => e.error)")
        assert err.startswith("Another job is still running on this document")
    finally:
        import shutil
        shutil.rmtree(d)


# ---------- like the mockup ----------

@pytest.mark.parametrize("view", ["confirm", "picks", "comments"])
def test_like_mockup_shots(page, bproc, bws, view):
    width = 1440
    if view in ("confirm", "picks"):
        f = open_settled(page, bproc, "/docs/picks-shot")
        mock = mockup_page(page, "doc-release-notes-larder-1-4", width)
        mock.wait_for_selector("#c-insp.open")
        if view == "confirm":
            page.click("#c-rb")
            confirm(f)
            mock.click("#c-rb")
            mock.wait_for_selector("#c-confirm:not([hidden])")
            props = ["border-top-left-radius", "border-top-width", "padding-top", "padding-left", "row-gap"]
            assert styles(f, "#c-confirm .cfbox", props) == styles(mock, "#c-confirm .cfbox", props)
            h = ["font-size", "font-weight", "line-height"]
            assert styles(f, "#c-cft", h) == styles(mock, "#c-cft", h)
            assert abs(box(f, "#c-confirm .cfbox")[2] - box(mock, "#c-confirm .cfbox")[2]) <= 2      # 560 px wide
            assert f.text_content("#c-cft") == mock.text_content("#c-cft") == "Rebuild with these changes?"
            assert f.text_content("#c-cfgo") == mock.text_content("#c-cfgo") == "Rebuild now"
        else:
            sw = ["width", "height"]
            assert styles(f, "#insp .swrow .swtoggle", sw) == styles(mock, "#c-insp .swrow .swtoggle", sw)
    else:
        f = open_settled(page, bproc, "/docs/comment-shot")
        f.wait_for_selector(".dkthreads .dkthread")
        mock = mockup_page(page, "doc-answer-what-larder-checks", width)
        mock.wait_for_selector("#c-insp.open")
        mock.click("#c-insp .cbtn")
        mock.fill("#c-insp .cform textarea", "Say who this is for.")
        mock.click("#c-insp .cform button[type=submit]")
        mock.wait_for_selector("#c-insp .cm")
        props = ["border-top-left-radius", "border-left-width", "background-color", "font-size", "line-height"]
        assert styles(f, ".dkthread", props) == styles(mock, "#c-insp .cm", props)
        f.locator(".dkthreads").scroll_into_view_if_needed()
        mock.locator("#c-insp .cm").scroll_into_view_if_needed()
    a, m = shot_pair(f"doc-{view}", page, mock, width)
    assert a.stat().st_size > 1000 and m.stat().st_size > 1000
    mock.close()
    if view == "confirm":
        canvas(page).click("#c-cfno")

