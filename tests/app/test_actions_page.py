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

from .browser import app_server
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
    for doc in ("edit-me", "review-me", "branch-me", "comment-me", "claim-me", "hostile", "comment-shot"):
        _drafted(f, doc)
    _picks(f, "picks-shot")
    _js(f, "new", "seq", "--template", "post", "--input", "title=In sequence")
    _js(f, "comment", "add", "hostile", "--body", HOSTILE, "--step", "s001")
    _js(f, "comment", "add", "comment-shot", "--body", "Say who this is for.", "--step", "s001")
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


def wait_done(page, doc: str, timeout: float = 90) -> dict:
    """The document's job has finished, and the page shows the state it left."""
    deadline = time.time() + timeout
    while True:
        s = state(page, doc)
        if s["key"] != "running":
            break
        assert time.time() < deadline, f"the job on {doc} did not finish"
        time.sleep(0.4)
    page.wait_for_function("() => !(DK.jobs && DK.jobs.running && DK.jobs.running(%s))" % json.dumps(doc), timeout=30000)
    return s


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
    f = open_doc(page, bproc, f"/docs/{doc}")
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
    f.click("#c-cfgo")
    s = wait_done(page, doc)
    assert s["key"] == "draft" and s["last_step"]
    agree(page, doc)


# ---------- rebuild with hand edits ----------

def test_edit_then_rebuild_n_changes(page, bproc, bws):
    doc = "edit-me"
    f = open_doc(page, bproc, f"/docs/{doc}")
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
    f.click("#c-cfgo")
    s = wait_done(page, doc)
    assert s["last_step"]["id"] != "s001"
    agree(page, doc)
    f = canvas(page)
    f.wait_for_function("() => document.querySelector('#ibody').textContent.includes('Edited by hand.')")
    assert bar(page)["rb"] == "Rebuild" and page.get_attribute("#c-rb", "aria-disabled") == "true"   # all sent


# ---------- rebuild with picks ----------

def test_picks_switch_then_rebuild_n_picks(page, bproc, bws):
    doc = bws.docs_by_state["waiting-picks"]
    f = open_doc(page, bproc, f"/docs/{doc}")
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
    f.click("#c-cfgo")
    s = wait_done(page, doc)
    assert s["key"] != "picks"
    agree(page, doc)


# ---------- review ----------

def test_review_from_text_panel(page, bproc, bws):
    """Run reviews: the reviewers, the meta-reviewer, then its picks applied as a new version (one job)."""
    doc = "review-me"
    f = open_doc(page, bproc, f"/docs/{doc}")
    n = int(re.match(r"\d+", f.text_content(".revbar .revtxt span")).group(0))
    answers(bws, *([REVIEW] * n), META, DRAFT)
    f.click(".revbar button.btn.pri")
    f.click("text=Yes, run reviews")
    s = wait_done(page, doc)
    assert s["key"] == "draft" and s["last_step"]["id"] != "s001"
    agree(page, doc)
    f = canvas(page)
    assert f.locator(".card:has-text('Meta-reviewer picks the points')").count() == 1


# ---------- branch, then pick a version ----------

def test_branch_then_pick_version(page, bproc, bws):
    doc = "branch-me"
    f = open_doc(page, bproc, f"/docs/{doc}")
    answers(bws, DRAFT, DRAFT)
    r = f.evaluate("""() => window.__DK_HOST__.act('branch', { step: 's001', then: 'none', pick: '', ceiling: 2,
      versions: [{ name: 'short', label: 'Short', instruction: 'Shorter.' }, { name: 'long', label: 'Long', instruction: 'Longer.' }] })""")
    assert re.fullmatch(r"The versions are being written, up to \d+ model calls\. Progress is in Jobs\.", r["message"])
    s = wait_done(page, doc)
    assert s["key"] == "versions" and {v["name"] for v in s["versions"]} == {"short", "long"}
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
    page.wait_for_function("(d) => DK.api('/api/docs/' + d).then((s) => s.versions.some((v) => v.picked && v.name === %s))"
                           % json.dumps(other["name"]), arg=doc)
    canvas(page).wait_for_selector(f'.lanebtn[data-lane="{other["name"]}"]:has-text("Picked")')
    agree(page, doc)


# ---------- comments and claims in the text panel ----------

def test_comment_add_reply_resolve_in_panel(page, bproc, bws):
    doc = "comment-me"
    f = open_doc(page, bproc, f"/docs/{doc}")
    f.hover("#insp p.blk")
    f.click("button.pcm")
    f.fill(".cform textarea", "Make it shorter.")
    f.click(".cform button[type=submit]")
    f.wait_for_selector(".dkthreads .dkthread:has-text('Make it shorter.')")
    assert f.text_content(".dkthreads h3") == "Comments on this step (1 open)"
    assert f.text_content(".dkthread .who").startswith("You · ")
    page.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild (1 change)'")
    f.click(".dkthread button:has-text('Reply')")
    f.fill(".dkrform textarea", "Shorter how?")
    f.click(".dkrform button[type=submit]")
    f.wait_for_selector(".dkthread .dkreply:has-text('Shorter how?')")
    f.click(".dkthread button:has-text('Resolve')")
    f.wait_for_selector(".dkthread.done")
    assert "resolved" in f.text_content(".dkthread.done .who")
    assert f.locator(".dkthread.done button:has-text('Resolve')").count() == 0
    page.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild'")   # nothing left to send
    listed = page.evaluate("(d) => DK.api('/api/docs/' + d + '/comment.list', { method: 'POST', body: {} })", doc)["comments"]
    top = next(c for c in listed if not c.get("thread_parent"))
    assert top["status"] == "resolved" and any(c.get("thread_parent") == top["id"] for c in listed)


def test_claim_line_and_unclaim(page, bproc, bws):
    doc = "claim-me"
    f = open_doc(page, bproc, f"/docs/{doc}")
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
    f = open_doc(page, bproc, "/docs/hostile")
    f.wait_for_selector(".dkthreads .dkthread")
    body = f.text_content(".dkthread p")
    assert body.startswith('<img src=x onerror="parent.__pwned=1"><script>') and "שלום עולם 🚀" in body
    assert f.locator(".dkthreads img, .dkthreads script").count() == 0
    page.wait_for_timeout(300)
    assert page.evaluate("() => window.__pwned === undefined") and f.evaluate("() => window.__pwned === undefined")
    assert f.evaluate("() => { const b = document.getElementById('ibody'); return b.scrollWidth <= b.clientWidth + 1; }")
    assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
    assert f.evaluate("() => { const t = document.querySelector('.dkthread'); return t.scrollWidth <= t.clientWidth + 1; }")


# ---------- after each job: the chip, the panel and the action agree ----------

def test_status_panel_action_agree_after_each(page, bproc, bws):
    doc = "seq"
    f = open_doc(page, bproc, f"/docs/{doc}")
    assert agree(page, doc)["key"] == "brief"
    answers(bws, DRAFT)                                              # 1. the first draft
    page.click("#c-rb")
    confirm(f)
    f.click("#c-cfgo")
    wait_done(page, doc)
    assert agree(page, doc)["key"] == "draft"
    f = canvas(page)                                                 # 2. a review and its picks applied
    n = int(re.match(r"\d+", f.text_content(".revbar .revtxt span")).group(0))
    answers(bws, *([REVIEW] * n), META, DRAFT)
    f.click(".revbar button.btn.pri")
    f.click("text=Yes, run reviews")
    wait_done(page, doc)
    assert agree(page, doc)["key"] == "draft"
    f = canvas(page)                                                 # 3. a hand edit, rebuilt
    f.locator("#insp p.blk.ed").first.click()
    page.keyboard.press("End")
    page.keyboard.type(" Third.")
    page.keyboard.press("Escape")
    page.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild (1 change)'")
    page.click("#c-rb")
    confirm(f)
    f.click("#c-cfgo")
    wait_done(page, doc)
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
        f = open_doc(page, bproc, "/docs/picks-shot")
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
        f = open_doc(page, bproc, "/docs/comment-shot")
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

