"""A document's views in a browser (Step 2.6, plan B17, Task 48c): the shared header's Notes · Canvas · Read, the
canvas's Notes card (the way back to the notes), and the bar that says the notes changed after the draft, with
Redraft showing its plan in the app's confirm before anything runs. Part 2: the Notes view itself, /docs/<doc>/notes
(the New document page's parts for an existing document): its banner, saving on blur and before the page is left,
Redraft and Switch template each asking first, and a claimed document opening read-only."""
from __future__ import annotations

import datetime as dt
import json

import pytest
import yaml

from .browser import app_server, open_app
from .http import request, write_headers
from .test_doc_notes import NOTES, TITLE, _article, _new_drafted
from .test_actions_page import settled
from .test_doc_page import canvas, open_doc
from .workspace import _js, build_app_ws


@pytest.fixture(scope="module")
def vws(tmp_path_factory):
    f = build_app_ws(tmp_path_factory.mktemp("docviews"))
    _article(f)
    _column(f)
    for doc in ("viewed", "edited", "saved", "redraftv", "switchv", "claimedv", "failsave", "claimbar"):
        _new_drafted(f, doc)
    _js(f, "new", "bare")                   # no template
    inputs = f.root.parent / "undrafted-inputs.yaml"
    inputs.write_text(yaml.safe_dump({"title": "Drafted later", "brief": "Some notes, no draft yet."}))
    _js(f, "new", "undrafted", "--template", "article", "--inputs-file", str(inputs))
    return f


def _column(f) -> None:
    """A second template with a title and notes, to switch to; its shape differs, so the draft goes out of date."""
    t = f.root / "org" / "templates" / "column"
    t.mkdir(parents=True)
    (t / "template.yaml").write_text(yaml.safe_dump({
        "name": "column", "label": "Column", "description": "a short opinion", "version": 1, "voice": "writers/house",
        "inputs": [{"key": "title", "label": "Working title", "required": True},
                   {"key": "brief", "label": "Notes", "type": "text"}],
        "brief": "brief.md", "shape": {"required": ["section:faq"]}, "review": {"panel": ["editor"]}}, sort_keys=False))
    (t / "brief.md").write_text("# {title}\n\nA column.\n")


@pytest.fixture(scope="module")
def vproc(_chromium, vws):
    p = app_server(vws.root, vws.env)
    yield p
    p.stop()


def views(page) -> list:
    return page.evaluate("""() => [...document.querySelectorAll('nav[aria-label="Document views"] a')].map((a) =>
      ({ text: a.textContent, href: a.getAttribute('href'), current: a.getAttribute('aria-current'),
         dot: !!a.querySelector('[aria-label="changed since the draft"]') }))""")


def test_doc_views_header_on_all_three(page, vproc):
    open_doc(page, vproc, "/docs/viewed")
    tabs = views(page)
    assert [(t["text"], t["href"], t["current"]) for t in tabs] == [
        ("Notes", "/docs/viewed/notes", None), ("Canvas", "/docs/viewed", "page"), ("Read", "/docs/viewed/read", None)]
    assert not any(t["dot"] for t in tabs)
    assert page.locator("#docbar .dcrumb a", has_text="Documents").get_attribute("href") == "/documents"
    page.click("#docbar .dcrumb a")                          # the tabs leave with the document
    page.wait_for_function("() => location.pathname === '/documents'")
    assert page.locator('nav[aria-label="Document views"]').count() == 0
    # Read: the server's reading page carries the same three links, Read current
    page.goto(vproc.url + "/docs/viewed/read")
    tabs = views(page)
    assert [(t["text"], t["href"], t["current"]) for t in tabs] == [
        ("Notes", "/docs/viewed/notes", None), ("Canvas", "/docs/viewed", None), ("Read", "/docs/viewed/read", "page")]
    page.click('nav[aria-label="Document views"] a:has-text("Canvas")')
    page.wait_for_selector("html[data-dk-ready]")
    assert page.evaluate("() => location.pathname") == "/docs/viewed"
    # Notes: the Notes view, Notes current; its Canvas tab goes back in the app
    page.click('nav[aria-label="Document views"] a:has-text("Notes")')
    page.wait_for_selector("#v-doc[data-notes-drawn]")
    assert page.evaluate("() => location.pathname") == "/docs/viewed/notes"
    tabs = views(page)
    assert [(t["text"], t["href"], t["current"]) for t in tabs] == [
        ("Notes", "/docs/viewed/notes", "page"), ("Canvas", "/docs/viewed", None), ("Read", "/docs/viewed/read", None)]
    assert page.locator("#docbar .dcrumb a", has_text="Documents").count() == 1
    assert page.locator("#c-title").inner_text() == TITLE
    page.click('nav[aria-label="Document views"] a:has-text("Canvas")')
    canvas(page)
    assert views(page)[1]["current"] == "page"


def test_canvas_notes_card_and_changed_bar(page, vproc):
    f = open_doc(page, vproc, "/docs/viewed")
    card = f.locator(".card.dk-notes")
    card.wait_for()
    assert card.get_attribute("data-id").endswith("-brief")
    assert card.locator(".dkn-label").inner_text().lower() == "notes"
    assert card.locator(".dkn-changed").count() == 0
    assert card.locator(".dkn-title").inner_text() == TITLE
    assert card.locator(".dkn-text").inner_text().startswith("Tests all passed.")
    assert card.locator(".dkn-meta").inner_text() == "Template: Article · angle: Passing tests are not right data."
    assert card.locator("a.dkn-edit").get_attribute("href") == "/docs/viewed/notes"
    assert f.locator("#dk-notesbar").count() == 0
    card.locator(".dkn-title").click()                         # the box is still the brief: its tabs open
    f.wait_for_selector("#insp.open")
    assert "Seed" in f.inner_text("#itabs")


def test_changed_notes_show_on_canvas_and_redraft_asks_first(page, vproc):
    put = request(vproc.port, "PUT", "/api/docs/edited/notes", write_headers(vproc),
                  json.dumps({"title": TITLE, "notes": NOTES + "\n\nFinance found it first."}))
    assert put.status == 200 and put.json()["changed"] is True, put.text
    n = put.json()["stale_steps"]
    f = open_doc(page, vproc, "/docs/edited")
    f.locator(".card.dk-notes .dkn-changed").wait_for()
    assert f.locator(".card.dk-notes").get_attribute("aria-label").startswith("Notes, changed since the draft")
    bar = f.locator("#dk-notesbar")
    assert bar.locator(".dknb-line").inner_text() == (
        f"Your notes changed after this draft. {n} step{'s are' if n != 1 else ' is'} out of date.")
    assert bar.locator("a", has_text="Review the notes").get_attribute("href") == "/docs/edited/notes"
    page.wait_for_function("() => !!document.querySelector('nav[aria-label=\"Document views\"] a[data-view=notes] .dvdot')")
    assert views(page)[0]["dot"] is True
    jobs_before = request(vproc.port, "GET", "/api/jobs", {"Cookie": vproc.cookies}).json()
    bar.locator("button", has_text="Redraft").click()
    box = f.locator("#c-confirm")
    box.wait_for()
    assert box.locator("h2").inner_text() == "Redraft from these notes?"
    assert "model call" in box.locator("#c-cfcost").inner_text()
    assert request(vproc.port, "GET", "/api/jobs", {"Cookie": vproc.cookies}).json() == jobs_before   # nothing ran yet
    box.locator("#c-cfno").click()
    assert f.locator("#c-confirm").count() == 0
    # the original notes back: no dot, no bar
    put = request(vproc.port, "PUT", "/api/docs/edited/notes", write_headers(vproc),
                  json.dumps({"title": TITLE, "notes": NOTES}))
    assert put.json()["changed"] is False
    open_doc(page, vproc, "/docs/edited")
    f = canvas(page)
    f.locator(".card.dk-notes").wait_for()
    assert f.locator(".card.dk-notes .dkn-changed").count() == 0 and f.locator("#dk-notesbar").count() == 0
    assert views(page)[0]["dot"] is False



def test_a_refresh_before_the_canvas_first_loads_draws_each_card_once(page, vproc):
    """The canvas's first data.json answers after a doc event's refresh has drawn the canvas (CI, 0.6 D1a): the
    refresh's data stands, and no card shows twice (it did: the first load drew a second set on top)."""
    import time
    held: dict = {"n": 0, "first": None}

    def hold_first(route):
        held["n"] += 1
        if held["n"] == 1:              # the canvas's own first load: answered after the refresh has drawn the canvas
            held["first"] = route.request
            end = time.time() + 20
            while time.time() < end and not (held["n"] >= 2 and drawn()):
                page.wait_for_timeout(50)
        route.continue_()

    def drawn() -> bool:                # the refresh's data has drawn the canvas's cards
        return page.evaluate("() => { const f = document.querySelector('iframe.cv'), w = f && f.contentWindow;"
                             " return !!(w && w.document && w.document.querySelector('.card')); }")
    page.route("**/data.json*", hold_first)
    try:
        open_app(page, vproc, "/docs/edited")
        page.wait_for_function("() => !!document.querySelector('iframe.cv')")
        while held["first"] is None:
            page.wait_for_timeout(50)
        put = request(vproc.port, "PUT", "/api/docs/edited/notes", write_headers(vproc),
                      json.dumps({"title": TITLE, "notes": NOTES + "\n\nA refresh first."}))
        assert put.status == 200, put.text
        assert held["first"].response().finished() is None        # the first load has answered, after the refresh's
        assert held["n"] >= 2
        settled(page)
        f = canvas(page)
        f.locator('.card[data-id="s001-brief"]').first.wait_for()
        ids = f.evaluate("() => [...document.querySelectorAll('.card')].map((c) => c.dataset.id)")
        assert len(ids) == len(set(ids)), ids
    finally:
        page.unroute_all(behavior="wait")
        request(vproc.port, "PUT", "/api/docs/edited/notes", write_headers(vproc), json.dumps({"title": TITLE, "notes": NOTES}))


# ---------- the Notes view (part 2) ----------

def open_notes(page, proc, doc: str):
    open_app(page, proc, f"/docs/{doc}/notes")
    page.wait_for_selector("#v-doc[data-notes-drawn]")


def notes_api(proc, doc: str) -> dict:
    r = request(proc.port, "GET", f"/api/docs/{doc}/notes", {"Cookie": proc.cookies})
    assert r.status == 200, r.text
    return r.json()


def test_notes_view_loads_and_saves(page, vproc):
    doc = "saved"
    puts = []
    page.on("request", lambda r: puts.append(r.post_data) if r.method == "PUT" and r.url.endswith(f"/api/docs/{doc}/notes") else None)
    open_notes(page, vproc, doc)
    banner = page.locator(".nv-banner").inner_text()
    assert banner.startswith("Drafted ") and banner.endswith(
        " · now on version 1. These are the notes the draft was written from. Edit them and nothing reruns until "
        "you choose Redraft."), banner
    assert "reviewed by" not in banner                         # no review yet: the banner does not say "by 0"
    assert page.locator("#nd-title").input_value() == TITLE and page.locator("#nd-notes").input_value() == NOTES
    assert page.locator("#nd-tab-think").get_attribute("aria-selected") == "true"      # opens on Think
    assert "Article" in page.locator(".nd-tbar").inner_text() and page.locator(".nd-tbar button").inner_text() == "Switch"
    foot = page.locator(".nd-foot")
    assert "Notes match the draft" in foot.inner_text()
    assert foot.locator("a", has_text="Open canvas").get_attribute("href") == f"/docs/{doc}"
    assert foot.locator("button", has_text="Redraft").count() == 0
    from .compare import SHOTS
    SHOTS.mkdir(exist_ok=True)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.screenshot(path=str(SHOTS / "notes-1440.png"))
    # typing saves nothing; leaving the field does
    page.locator("#nd-notes").fill(NOTES + "\n\nFinance found it first.")
    page.wait_for_timeout(300)
    assert puts == []
    page.locator("#nd-title").focus()
    page.wait_for_function("() => (document.querySelector('#nv-save') || {}).textContent === 'Saved'")
    assert len(puts) == 1 and "Finance found it first." in json.loads(puts[0])["notes"]
    got = notes_api(vproc, doc)
    assert got["notes"].endswith("Finance found it first.") and got["changed"] is True
    n = got["stale_steps"]
    assert foot.locator(".nv-changed").inner_text() == f"Notes changed since the draft · {n} step{'s' if n != 1 else ''} out of date"
    assert foot.locator("button", has_text="Redraft from these notes").count() == 1
    assert "Shows the plan and its model calls first; old versions stay on the canvas." in foot.inner_text()
    page.wait_for_function("() => !!document.querySelector('nav[aria-label=\"Document views\"] a[data-view=notes] .dvdot')")
    page.screenshot(path=str(SHOTS / "notes-1440-changed.png"))
    # leaving a field with nothing changed saves nothing
    page.locator("#nd-notes").focus()
    page.locator("#nd-title").focus()
    page.wait_for_timeout(300)
    assert len(puts) == 1
    # an edit the page is left with is saved on the way out
    page.locator("#nd-title").fill(TITLE + " (2)")
    page.evaluate("() => DK.go('/documents')")
    for _ in range(50):
        if notes_api(vproc, doc)["title"] == TITLE + " (2)":
            break
        page.wait_for_timeout(100)
    assert notes_api(vproc, doc)["title"] == TITLE + " (2)"
    assert len(puts) == 2


def test_notes_view_before_the_draft(page, vproc):
    open_notes(page, vproc, "undrafted")
    assert page.locator(".nv-banner").count() == 0
    foot = page.locator(".nd-foot")
    assert "Include reviewers when I draft it" in foot.inner_text()
    assert foot.locator("a", has_text="Open canvas").get_attribute("href") == "/docs/undrafted"
    jobs_before = request(vproc.port, "GET", "/api/jobs", {"Cookie": vproc.cookies}).json()
    foot.locator("button", has_text="Draft it").click()
    dlg = page.locator(".ac-dlg[role=dialog]")
    assert dlg.locator("h2").inner_text() == "Write the first draft?"
    dlg.locator("button", has_text="Cancel").click()
    assert page.locator(".ac-dlg").count() == 0
    assert request(vproc.port, "GET", "/api/jobs", {"Cookie": vproc.cookies}).json() == jobs_before


def test_notes_view_redraft_confirms(page, vproc):
    doc = "redraftv"
    put = request(vproc.port, "PUT", f"/api/docs/{doc}/notes", write_headers(vproc),
                  json.dumps({"title": TITLE, "notes": NOTES + "\n\nA new paragraph."}))
    assert put.status == 200 and put.json()["changed"] is True
    open_notes(page, vproc, doc)
    jobs_before = request(vproc.port, "GET", "/api/jobs", {"Cookie": vproc.cookies}).json()
    page.locator(".nd-foot button", has_text="Redraft from these notes").click()
    dlg = page.locator(".ac-dlg[role=dialog]")
    dlg.wait_for()
    assert dlg.locator("h2").inner_text() == "Redraft from these notes?"
    assert "model call" in dlg.locator(".nd-cfcost").inner_text()
    assert "nothing is deleted" in dlg.inner_text()
    assert page.evaluate("() => document.activeElement.closest('[role=dialog]') !== null")
    assert request(vproc.port, "GET", "/api/jobs", {"Cookie": vproc.cookies}).json() == jobs_before   # nothing ran
    page.keyboard.press("Escape")
    assert page.locator(".ac-dlg").count() == 0
    assert request(vproc.port, "GET", "/api/jobs", {"Cookie": vproc.cookies}).json() == jobs_before


def test_notes_view_switch_template_shows_plan(page, vproc):
    doc = "switchv"
    open_notes(page, vproc, doc)
    page.locator(".nd-tbar button", has_text="Switch").click()
    assert page.locator("#nd-tab-template").get_attribute("aria-selected") == "true"
    page.locator(".nd-tlist [role=option]", has_text="Column").click()
    dlg = page.locator(".ac-dlg[role=dialog]")
    dlg.wait_for()
    assert dlg.locator("h2").inner_text() == "Switch to the Column template?"
    text = dlg.inner_text()
    assert "1 step goes out of date" in text and "model call" in dlg.locator(".nd-cfcost").inner_text()
    assert notes_api(vproc, doc)["template"] == "article"     # the plan switched nothing
    dlg.locator("button", has_text="Cancel").click()
    assert page.locator(".ac-dlg").count() == 0 and notes_api(vproc, doc)["template"] == "article"
    page.locator(".nd-tlist [role=option]", has_text="Column").click()
    page.locator(".ac-dlg button", has_text="Switch").click()
    page.wait_for_function("() => document.querySelector('.nd-tbar').textContent.includes('Column')")
    got = notes_api(vproc, doc)
    assert got["template"] == "column" and got["title"] == TITLE and got["notes"] == NOTES


def test_redraft_bar_is_off_while_someone_else_claims_the_document(page, vproc, vws):
    doc = "claimbar"
    put = request(vproc.port, "PUT", f"/api/docs/{doc}/notes", write_headers(vproc),
                  json.dumps({"title": TITLE, "notes": NOTES + "\n\nA late change."}))
    assert put.status == 200 and put.json()["changed"] is True, put.text
    until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=4)).replace(microsecond=0).isoformat()
    since = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    (vws.root / ".claims").mkdir(exist_ok=True)
    claim = vws.root / ".claims" / f"{doc}.yaml"
    claim.write_text(yaml.safe_dump({"who": "sam", "since": since, "note": "", "expires": until}))
    try:
        f = open_doc(page, vproc, f"/docs/{doc}")
        go = f.locator("#dk-notesbar button.dknb-redraft")
        go.wait_for()
        f.locator("#dk-notesbar .dknb-said", has_text="sam is working on this document.").wait_for()
        assert go.is_disabled()
        # 0.7.2 (a CI flake): a live refresh redraws the bar (the claim file's own doc event does, a moment later). The
        # new bar is off, and says whose claim, at once: not on until its own claims answer lands
        assert f.evaluate("""() => DKCanvas.refresh().then(() => {
            const b = document.querySelector('#dk-notesbar');
            return [b.querySelector('button.dknb-redraft').disabled, b.querySelector('.dknb-said').textContent]; })""") \
            == [True, "sam is working on this document."]
    finally:
        claim.unlink()


def test_notes_view_claimed_is_read_only(page, vproc, vws):
    doc = "claimedv"
    until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=4)).replace(microsecond=0).isoformat()
    since = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    (vws.root / ".claims").mkdir(exist_ok=True)
    (vws.root / ".claims" / f"{doc}.yaml").write_text(
        yaml.safe_dump({"who": "sam", "since": since, "note": "rewriting the intro", "expires": until}))
    puts = []
    page.on("request", lambda r: puts.append(r.url) if r.method in ("PUT", "POST") and f"/api/docs/{doc}/" in r.url else None)
    open_notes(page, vproc, doc)
    claim = page.locator(".nv-claim")
    assert "claimed by sam" in claim.inner_text() and claim.get_attribute("role") == "status"
    assert page.locator("#nd-title").evaluate("(e) => e.readOnly") is True
    assert page.locator("#nd-notes").evaluate("(e) => e.readOnly") is True
    assert page.locator(".nd-tbar button").count() == 0                  # no Switch
    assert page.locator(".nd-foot button").count() == 0                  # no Redraft, no Draft it
    assert page.locator(".nd-foot a", has_text="Open canvas").count() == 1
    page.locator("#nd-notes").focus()
    page.keyboard.type("more")
    page.locator("#nd-title").focus()
    page.wait_for_timeout(300)
    assert page.locator("#nd-notes").input_value() == NOTES and puts == []


def test_notes_view_stops_when_the_save_fails(page, vproc):
    """Redraft, Switch and Draft it save first; a failed save stops them with the reason, before any plan or job."""
    doc = "failsave"
    page.route(f"**/api/docs/{doc}/notes", lambda route: route.fulfill(
        status=500, content_type="application/json", body=json.dumps({"error": "the disk is full"}))
        if route.request.method == "PUT" else route.continue_())
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" and f"/api/docs/{doc}/" in r.url else None)
    put = request(vproc.port, "PUT", f"/api/docs/{doc}/notes", write_headers(vproc),
                  json.dumps({"title": TITLE, "notes": NOTES + "\n\nChanged once."}))
    assert put.json()["changed"] is True
    open_notes(page, vproc, doc)
    page.locator("#nd-notes").fill(NOTES + "\n\nChanged on screen, never saved.")
    page.locator(".nd-foot button", has_text="Redraft from these notes").click()
    err = page.locator(".nd-foot [role=alert]")
    err.wait_for()
    assert "The notes were not saved (the disk is full), so nothing ran." in err.inner_text()
    assert page.locator(".ac-dlg").count() == 0 and posts == []
    assert "Not saved: the disk is full" in page.locator("#nv-save").inner_text()
    # Switch stops the same way
    page.locator(".nd-tbar button", has_text="Switch").click()
    page.locator(".nd-tlist [role=option]", has_text="Column").click()
    page.wait_for_function("() => (document.querySelector('.nd-foot [role=alert]') || {}).textContent"
                           " && document.querySelector('.nd-foot [role=alert]').textContent.includes('not saved')")
    assert page.locator(".ac-dlg").count() == 0 and posts == []
    assert notes_api(vproc, doc)["template"] == "article"


def test_notes_view_attach_a_template(page, vproc):
    """A document with no template: read-only fields, Attach a template, and an attach that puts nothing out of date
    runs without a confirm."""
    open_notes(page, vproc, "bare")
    assert "has no template yet" in page.locator(".nv-claim").inner_text()
    assert page.locator("#nd-notes").evaluate("(e) => e.readOnly") is True
    assert page.locator("#nd-tab-template").get_attribute("aria-selected") == "true"
    assert page.locator(".nd-tbar button").inner_text() == "Attach a template"
    page.locator(".nd-tlist [role=option]", has_text="Article").click()
    page.wait_for_function("() => document.querySelector('.nd-tbar') && document.querySelector('.nd-tbar').textContent.includes('Article')"
                           " && !!document.querySelector('#v-doc[data-notes-drawn]')")
    assert page.locator(".ac-dlg").count() == 0
    assert notes_api(vproc, "bare")["template"] == "article"
    assert page.locator(".nd-tbar button").inner_text() == "Switch"


# ---------- the document header's two rows, the step panel's paths (Task 48e) ----------

HEADER = """() => { const r = (s) => { const e = document.querySelector(s); if (!e) return null; const b = e.getBoundingClientRect();
    return { top: b.top, bottom: b.bottom, left: b.left, right: b.right, height: b.height, shown: !!(b.width && b.height) }; };
  return { app: r('.top .in'), bar: r('#docbar'), top: r('.top'), frame: r('iframe.cv'), view: r('#v-doc'), title: r('#c-title'),
           tabs: r('#c-views'), acts: r('.top .dacts'),
           hdr: getComputedStyle(document.documentElement).getPropertyValue('--hdr-h').trim(),
           over: [document.documentElement.scrollWidth, window.innerWidth],
           titleFont: [getComputedStyle(document.querySelector('#c-title')).fontSize, getComputedStyle(document.querySelector('#c-title')).fontWeight] }; }"""


def _header(page) -> dict:
    page.wait_for_timeout(150)
    # --hdr-h follows the header through a ResizeObserver, whose callback can come later than 150 ms on a slow
    # runner (0.7.3: once on Windows, 125px for a 165px header): wait for it to catch up, then measure
    page.wait_for_function("() => { const t = document.querySelector('.top');"
                           " return !t || getComputedStyle(document.documentElement).getPropertyValue('--hdr-h').trim()"
                           " === t.clientHeight + 'px'; }")
    return page.evaluate(HEADER)


@pytest.mark.parametrize("width", [1440, 1024, 390])
def test_doc_header_two_rows(page, vproc, width):
    from .compare import SHOTS, set_viewport
    set_viewport(page, width)
    f = open_doc(page, vproc, "/docs/viewed")
    for path in ("/docs/viewed", "/docs/viewed/notes"):
        if path.endswith("/notes"):
            page.click('nav[aria-label="Document views"] a:has-text("Notes")')
            page.wait_for_selector("#v-doc[data-notes-drawn]")
        h = _header(page)
        assert abs(h["app"]["height"] - 52) <= 0.5, (path, width, h["app"])         # the app row keeps its 52px
        bar = h["bar"]
        assert bar["shown"] and bar["top"] >= h["app"]["bottom"] - 0.5, (path, width, h)   # the document bar is a second row
        if width > 1000:
            assert abs(bar["height"] - 47) <= 2, (path, width, bar)                 # about 46px and its hairline
            assert h["tabs"]["top"] >= bar["top"] and h["acts"]["right"] <= width - 20, h
        assert abs(h["view"]["top"] - h["top"]["bottom"]) <= 0.5, (path, width, h)  # the page starts under the header
        assert h["hdr"] == f"{round(h['top']['height'] - 1)}px", h                  # --hdr-h: the header's height
        assert h["over"][0] <= h["over"][1], (path, width, h["over"])               # nothing pushes the page sideways
        assert h["titleFont"] == ["16px", "600"]
    # the canvas and its side panel start below the header
    page.click('nav[aria-label="Document views"] a:has-text("Canvas")')
    f = canvas(page)
    if f.locator("#insp.open").count():                    # it opens on the draft (full width on a phone)
        f.click("#iclose")
    f.locator('.card[data-id$="-step"]').first.click()
    f.wait_for_selector("#insp.open")
    page.wait_for_timeout(350)
    h = _header(page)
    assert h["frame"]["top"] >= h["top"]["bottom"] - 0.5 and h["over"][0] <= h["over"][1], h
    # the panel in page coordinates: its top (the frame's top plus its own offset in the frame) is under the header
    insp = h["frame"]["top"] + f.evaluate("() => document.querySelector('#insp').getBoundingClientRect().top")
    title = h["frame"]["top"] + f.evaluate("() => document.querySelector('#ititle').getBoundingClientRect().top")
    assert insp >= h["top"]["bottom"] - 0.5 and title > h["top"]["bottom"], (insp, title, h["top"])
    if width in (1440, 1024):
        SHOTS.mkdir(exist_ok=True)
        for theme in ("light", "dark"):
            page.evaluate("(t) => DK.theme.set(t)", theme)
            page.wait_for_timeout(250)
            page.screenshot(path=str(SHOTS / f"doc-two-rows-{width}-{theme}.png"))
        page.evaluate("() => DK.theme.set('auto')")
    # Read: the server's own page; its view links sit at the top and nothing scrolls sideways
    page.goto(vproc.url + "/docs/viewed/read")
    got = page.evaluate("""() => [document.querySelector('nav.dkviews').getBoundingClientRect().top,
      document.documentElement.scrollWidth, window.innerWidth]""")
    assert got[0] <= 1 and got[1] <= got[2], got


def test_step_panel_hides_paths(page, vproc):
    f = open_doc(page, vproc, "/docs/viewed")
    f.evaluate("() => localStorage.removeItem('dk-canvas-details')")
    if f.locator("#insp.open").count():
        f.click("#iclose")
    f.locator('.card[data-id$="-step"]').first.click()
    f.wait_for_selector("#insp.open")
    meta = f.inner_text("#imeta")
    assert meta == "Step 1 · Input", meta
    assert "recipe/" not in f.inner_text("#insp")                              # no path shows until Details opens
    det = f.locator("#idetails")
    assert det.is_visible() and det.get_attribute("aria-expanded") == "false" and det.evaluate("(b) => b.tagName") == "BUTTON"
    hint = f.inner_text("#cstate")
    assert "recipe/" not in hint
    assert hint == "Comments here change this step's instruction. That makes the later steps run again.", hint
    det.click()
    assert det.get_attribute("aria-expanded") == "true"
    assert f.inner_text("#ipaths").startswith("recipe/steps/s001-") and "recipe/" in f.inner_text("#insp")
    # remembered per browser: the next box opens with Details open, until it is closed again
    f.locator("#iclose").click()
    f.locator('.card[data-id$="-brief"] .dkn-title').click()
    f.wait_for_selector("#insp.open")
    assert f.locator("#idetails").get_attribute("aria-expanded") == "true" and f.inner_text("#ipaths") == "recipe/seed.md"
    f.locator("#idetails").click()
    assert f.locator("#ipaths").is_hidden() and "recipe/" not in f.inner_text("#insp")
    assert f.evaluate("() => localStorage.getItem('dk-canvas-details')") == "0"


def test_canvas_notes_card_reads_at_fit_zoom(page, vproc):
    f = open_doc(page, vproc, "/docs/viewed")
    f.locator(".card.dk-notes").wait_for()
    f.click("#zfit")
    page.wait_for_timeout(300)
    got = f.evaluate("""() => { const c = document.querySelector('.card.dk-notes'), s = parseFloat(getComputedStyle(document.querySelector('#world')).getPropertyValue('--s')) || 1;
      const other = document.querySelector('.card[data-id$="-persona"]'), px = (e, p) => parseFloat(getComputedStyle(e)[p]);
      const edit = c.querySelector('.dkn-edit').getBoundingClientRect(), card = c.getBoundingClientRect();
      return { w: c.offsetWidth, ow: other.offsetWidth, s, title: px(c.querySelector('.dkn-title'), 'fontSize') * s,
               oh3: px(other.querySelector('h3'), 'fontSize') * s, edit: px(c.querySelector('.dkn-edit'), 'fontSize') * s,
               editW: edit.width / card.width, inside: edit.bottom <= card.bottom + 0.5 }; }""")
    assert got["w"] == got["ow"], got                                            # as wide as the other input cards
    assert got["title"] >= got["oh3"] - 0.5, got                                 # the title reads like the cards beside it
    assert got["edit"] >= 11.5 and got["editW"] < 0.9 and got["inside"], got     # Edit notes: a normal button, on the card


def test_panel_path_rule_spares_model_names(page):
    """Task 48e fix round: only real repo paths go behind Details; a model name with a slash stays in the meta line."""
    import re
    from pathlib import Path
    src = (Path(__file__).resolve().parents[2] / "src" / "dockitchen" / "flow_canvas.html").read_text(encoding="utf-8")
    rx = re.search(r"const FILEY = (/.+/i);\n", src).group(1)
    got = page.evaluate(f"""() => {{ const R = {rx};
      return ['recipe/steps/s001-x.md', 'release-notes/recipe/steps/s2-review.md', 'recipe/seed.md', 'document.md',
              'reviews/editor.md', 'writing/personas/house', 'vendor/model-name', 'openai/gpt-5', 'Claude Opus 5.5',
              'Review call · x', 'Writer persona = system prompt', 'earlier version'].map((v) => R.test(v)); }}""")
    assert got == [True, True, True, True, True, True, False, False, False, False, False, False], got
