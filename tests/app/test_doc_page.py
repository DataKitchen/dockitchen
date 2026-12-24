"""The document view in a browser (Step 2.5, Task 4; Design calls 7-9): the canvas in the app's frame opens where the
state says, the top bar shows the status and the action due now, the bottom bar the document's meta and colour key,
the text panel takes the app's chrome and theme, unregistered actions are hidden, a doc event reloads the data in
place, a newer document is read only, and the long title ellipsizes (the app row folds at 960 px). Screenshot pairs against the mockup."""
from __future__ import annotations

import json
import re

import pytest
import yaml

import json_cases as jc

from .browser import app_server, open_app
from .compare import SHOTS, box, mockup_page, resized, set_viewport, shot_pair, styles

LONG = "A very long title " * 17          # about 300 characters


def frame(page):
    return page.frame_locator("iframe.cv")


def canvas(page):
    """The canvas frame once it has drawn and asked the app for its host."""
    page.wait_for_function("() => { const f = document.querySelector('iframe.cv'); const w = f && f.contentWindow;"
                           " return !!(w && w.__DK_HOST__ && (w.document.querySelector('.card') || w.document.documentElement.classList.contains('dk-empty'))); }")
    return next(f for f in page.frames if f.url.rstrip("/").endswith("/canvas"))


def open_doc(page, proc, path: str):
    open_app(page, proc, path)
    f = canvas(page)
    page.wait_for_function("() => document.querySelector('#c-status') && document.querySelector('#c-status').textContent !== ''")
    page.wait_for_timeout(200)
    return f


def clear_actions(page) -> None:
    """No host actions registered (Task 10 adds them; these tests stand alone)."""
    page.evaluate("() => { for (const k of Object.keys(DK.hostActions)) delete DK.hostActions[k]; }")


def rerender(page) -> None:
    page.evaluate("() => DK.rerender()")
    canvas(page)
    page.wait_for_timeout(300)


def current(f) -> dict:
    return f.evaluate("() => DKCanvas.current()")


def bar(page) -> dict:
    return page.evaluate("""() => { const q = (s) => document.querySelector(s);
      return { title: q('#c-title').textContent, status: q('#c-status').textContent, rb: q('#c-rb').hidden ? null : q('#c-rb').textContent,
               rbDisabled: q('#c-rb').disabled, pub: q('#c-pub').hidden ? null : q('#c-pub').textContent }; }""")


# ---------- where it opens ----------

def test_opens_on_current_text(page, proc, app_ws):
    f = open_doc(page, proc, f"/docs/{app_ws.docs_by_state['draft-ready']}")
    assert f.is_visible("#insp.open")
    assert current(f)["node"] == "s001-out" and "Latest draft" in f.text_content("#imeta")
    assert f.evaluate("() => document.activeElement === document.body")        # no focus ring on load
    assert not f.is_visible("#story")                                          # What happened starts hidden
    assert bar(page)["status"] == "Draft ready"
    # the history starts collapsed on every first open, whatever this browser chose before
    assert f.evaluate("() => { const b = document.getElementById('histbtn'); return b.hidden || b.getAttribute('aria-pressed') === 'true'; }")


def test_step_link_wins(page, proc, app_ws):
    d = app_ws.docs_by_state["two-versions"]
    f = open_doc(page, proc, f"/docs/{d}/steps/s001")
    assert current(f)["step"] == "s001" and current(f)["node"] == "s001-out"
    f2 = open_doc(page, proc, f"/docs/{d}")
    assert current(f2)["node"] != "s001-out"                                   # without the link: the latest text


def test_picks_state_opens_pick_box_and_action_matches(page, proc, app_ws):
    d, step = app_ws.docs_by_state["waiting-picks"], app_ws.review_step
    open_doc(page, proc, f"/docs/{d}")
    label = page.evaluate("() => !!(DK.hostActions.rebuild && DK.hostActions.rebuild.label)")
    page.evaluate("() => { window.__label = DK.hostActions.rebuild && DK.hostActions.rebuild.label; }")
    clear_actions(page)
    # a stub that keeps the real action's label hook (Task 10 owns the Rebuild label, 2026-12-13)
    page.evaluate("() => { window.__sent = []; const f = (p) => { window.__sent.push(p); return {}; }; f.label = window.__label;"
                  " DK.hostAction('rebuild', f); }")
    assert label
    rerender(page)
    f = canvas(page)
    assert current(f)["node"] == f"{step}-pick" and f.is_visible("#insp.open")
    b = bar(page)
    assert b["status"] == "Waiting for your picks" and b["rb"] == "Rebuild (2 picks)" and not b["rbDisabled"]
    # switch one point off: the count follows; Rebuild sends the edits, comments and the picks
    f.locator(".swrow input[type=checkbox]").first.uncheck()
    page.wait_for_function("() => document.querySelector('#c-rb').textContent === 'Rebuild (1 pick)'")
    page.click("#c-rb")
    page.wait_for_function("() => window.__sent.length === 1")
    sent = page.evaluate("window.__sent[0]")
    assert sent["edits"] == [] and sent["comments"] == []
    assert sent["picks"]["review"] == step and len(sent["picks"]["points"]) == 1
    assert re.fullmatch(r"editor \d+", sent["picks"]["points"][0])


def test_disabled_switches_look_disabled(page, proc, app_ws):
    open_doc(page, proc, f"/docs/{app_ws.docs_by_state['waiting-picks']}")
    clear_actions(page)                                   # no Rebuild: the picks cannot change here
    rerender(page)
    f = canvas(page)
    sw = f.locator("#insp .swrow input[type=checkbox]").first
    assert sw.is_disabled()
    knob = f.evaluate("() => { const i = document.querySelector('#insp .swrow input'); const k = getComputedStyle(i.nextElementSibling);"
                      " return [k.opacity, getComputedStyle(i).cursor]; }")
    assert knob == ["0.55", "not-allowed"]
    page.evaluate("() => DK.hostAction('rebuild', () => ({}))")
    rerender(page)
    f = canvas(page)
    on = f.evaluate("() => { const i = document.querySelector('#insp .swrow input'); return [i.disabled, getComputedStyle(i.nextElementSibling).opacity]; }")
    assert on == [False, "1"]


def test_brief_opens_diagram_action_write_first_draft(page, proc, app_ws):
    d = app_ws.docs_by_state["brief-only"]
    open_doc(page, proc, f"/docs/{d}")
    clear_actions(page)
    page.evaluate("() => { window.__drafts = 0; DK.hostAction('draft', () => { window.__drafts++; return {}; }); }")
    rerender(page)
    f = canvas(page)
    assert not f.is_visible("#insp.open") and current(f)["node"] is None
    # the plan, like the mockup: the inputs, the first draft not run, the template's steps, Publish
    ids = f.eval_on_selector_all(".card", "(c) => c.map((x) => x.dataset.id)")
    assert {"seed-brief", "seed-persona", "first-call", "first-out", "publish"} <= set(ids), ids
    assert "not run" in f.text_content('.card[data-id="first-out"]').lower()
    assert f.locator(".card.pending").count() >= 2
    b = bar(page)
    assert b["status"] == "Brief only" and b["rb"] == "Write the first draft" and b["pub"] is None
    page.click("#c-rb")
    page.wait_for_function("() => window.__drafts === 1")


def test_long_planned_title_shows_in_full_on_hover_and_focus(page, proc, app_ws):
    """Zoomed out, the plan's long step title ("Step 4: Meta-reviewer picks the points (not run)") is cut at two
    lines; hovering or focusing its card shows all of it."""
    open_doc(page, proc, f"/docs/{app_ws.docs_by_state['brief-only']}")
    f = canvas(page)
    f.wait_for_selector(".world.far", state="attached")
    card = '.card[data-id="planned-4"]'
    # Cut: a line or more is hidden. Less than half a line is the font's own overhang past a tight line-height (Windows'
    # fonts reach further than macOS' and Linux'), not a hidden line.
    cut = (f"() => {{ const h = document.querySelector('{card} h3');"
           " return h.scrollHeight - h.clientHeight > parseFloat(getComputedStyle(h).lineHeight) / 2; }")
    whole = f"() => !({cut})()"
    assert f.text_content(f"{card} h3") == "Step 4: Meta-reviewer picks the points (not run)"
    assert f.evaluate(cut)                                         # cut while nothing points at it
    f.hover(card)
    f.wait_for_function(whole, timeout=5000)                       # the hover style lands with the next frame
    page.mouse.move(2, 400)
    f.wait_for_function(cut)
    f.focus(card)
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")                                     # keyboard focus (:focus-visible)
    f.wait_for_function(f"() => document.activeElement === document.querySelector('{card}')")
    f.wait_for_function(whole, timeout=5000)


# ---------- bars and style ----------

def test_bottom_bar_meta_and_colour_key(page, proc, app_ws):
    f = open_doc(page, proc, f"/docs/{app_ws.docs_by_state['draft-ready']}")
    meta = f.text_content("#dkslot-footer-meta")
    parts = [s.strip() for s in f.eval_on_selector_all("#dkslot-footer-meta > span", "(s) => s.map((x) => x.textContent)")]
    assert parts[0] == "post" and parts[1].startswith("Step 1") and re.fullmatch(r"\d+ words", parts[2]), meta
    assert re.fullmatch(r"Changed by pat, [A-Z][a-z]{2} \d{1,2}, \d\d:\d\d", parts[3]), meta
    key = f.locator(".zfoot .fkey")
    assert key.is_visible() and key.get_attribute("aria-label") == "Box colours"
    assert [x.strip() for x in key.locator("span").all_text_contents()][:4] == ["Input file", "Model call", "Draft", "Review"]
    assert f.is_visible(".zfoot #fit, .zfoot .zoomctl, .zfoot .tools")
    assert not f.is_visible(".bar") and not f.is_visible("#theme")
    # the meta and the key share the bottom bar with the zoom: one row at 1440
    assert abs(box(f, "#dkslot-footer-meta")[1] - box(f, ".zfoot .fkey")[1]) < 12


def test_text_panel_app_style(page, proc, app_ws):
    f = open_doc(page, proc, f"/docs/{app_ws.docs_by_state['draft-ready']}")
    mock = mockup_page(page, "doc-release-notes-larder-1-4")
    mock.wait_for_selector("#c-insp.open")
    app_tab = styles(f, "#itabs button[aria-selected=true]", ["border-bottom-width", "border-top-left-radius", "font-family", "font-size", "font-weight"])
    mock_tab = styles(mock, "#c-itabs button[aria-selected=true]", ["border-bottom-width", "border-top-left-radius", "font-family", "font-size", "font-weight"])
    assert app_tab == mock_tab
    assert app_tab["border-bottom-width"] == "2px" and app_tab["border-top-left-radius"] == "0px"
    props = ["border-top-left-radius", "font-family", "font-size", "height"]
    assert styles(f, "#insp .x", props) == styles(mock, "#c-insp .x", props)
    assert styles(f, "#insp .x", props)["border-top-left-radius"] == "8px"
    assert styles(f, "#insp", ["font-family"]) == styles(mock, "#c-insp", ["font-family"])
    assert "-apple-system" in styles(f, "#insp", ["font-family"])["font-family"]
    assert styles(f, "#ititle", ["font-size", "font-weight"]) == styles(mock, "#c-ititle", ["font-size", "font-weight"])


def test_theme_follows_app(page, proc, app_ws):
    f = open_doc(page, proc, f"/docs/{app_ws.docs_by_state['draft-ready']}")
    for mode in ("dark", "light"):
        page.evaluate("(m) => DK.theme.set(m)", mode)
        page.wait_for_function("(m) => document.querySelector('iframe.cv').contentDocument.documentElement.dataset.theme === m", arg=mode)
    page.evaluate("() => DK.theme.set('dark')")
    f = canvas(page)
    page.reload()
    f = canvas(page)
    assert f.evaluate("document.documentElement.dataset.theme") == "dark"        # a new frame starts in the app's theme
    bg = f.evaluate("getComputedStyle(document.querySelector('#insp')).backgroundColor")
    assert bg == "rgb(24, 31, 27)"                                               # --ac-surface, dark
    page.evaluate("() => DK.theme.set('auto')")


def test_unregistered_actions_hidden(page, proc, app_ws):
    open_doc(page, proc, f"/docs/{app_ws.docs_by_state['two-versions']}")
    clear_actions(page)
    rerender(page)
    f = canvas(page)
    assert f.locator(".card").count() > 0 and f.locator(".card .dots").count() == 0     # no step menu (loop, branch, prune)
    assert f.locator(".overall textarea, .revbar, .cbtn, .lanebtn, .scis, .mkrule").count() == 0
    assert f.evaluate("() => ['comment.add', 'review', 'pick', 'publish', 'rebuild', 'prune'].every((n) => !__DK_HOST__.can(n))")
    # names an object has by inheritance are no actions
    assert f.evaluate("() => ['constructor', 'toString', '__proto__', 'hasOwnProperty'].every((n) => !__DK_HOST__.can(n))")
    assert page.evaluate("() => DK.hostActions.constructor === undefined && Object.getPrototypeOf(DK.hostActions) === null")
    b = bar(page)
    assert b["rb"] is None and b["pub"] is None
    # one registered: only its control comes back
    page.evaluate("() => DK.hostAction('pick', () => ({}))")
    rerender(page)
    f = canvas(page)
    assert f.locator(".lanebtn").count() >= 1 and f.locator(".overall textarea, .revbar, .card .dots").count() == 0
    page.evaluate("() => DK.hostAction('prune', () => ({}))")      # a step-menu action: the menu buttons come back
    rerender(page)
    assert canvas(page).locator(".card .dots").count() > 0


def test_doc_event_reloads_without_navigation(page, proc, app_ws):
    d = app_ws.docs_by_state["draft-ready"]
    f = open_doc(page, proc, f"/docs/{d}")
    page.evaluate("() => { window.__mark = 1; }")
    f.evaluate("() => { window.__mark = 1; window.__datas = 0; DKCanvas.on('data', () => window.__datas++); }")
    seen = []
    page.on("request", lambda r: seen.append(r.url))
    page.evaluate("(d) => DK.emit('doc', { doc: d })", d)
    f.wait_for_function("() => window.__datas === 1")
    assert any(u.endswith("/canvas/data.json") for u in seen) and any(f"/api/docs/{d}" in u for u in seen)
    assert page.evaluate("window.__mark") == 1 and f.evaluate("window.__mark") == 1
    assert f.is_visible("#insp.open") and current(f)["node"] == "s001-out"
    page.evaluate("() => DK.emit('doc', { doc: 'some-other' })")                   # another document: nothing
    page.wait_for_timeout(300)
    assert f.evaluate("window.__datas") == 1


# ---------- odd documents: read only, a long title ----------

@pytest.fixture(scope="module")
def odd(_chromium, tmp_path_factory):
    f = jc.build(tmp_path_factory.mktemp("oddws"))

    def js(*argv):
        code, out, err = jc.run_json([*argv, "--json"], f.env, f.root)
        assert code in (0, 1), (argv, out, err)
        return json.loads(out)

    for doc, text in (("long", f"<text># {LONG.strip()}\n\nSome words.</text>"), ("newer", f"<text>{jc.DRAFT}</text>")):
        js("new", doc, "--template", "post", "--input", f"title={doc}")
        jc.add_step(f, "s001", doc=doc, after="seed", action="draft", persona="writers/house", body="Draft.\n")
        f.responses.write_text(json.dumps([text]))
        js("run", doc, "s001", "--no-review", "--no-steps")
    lock = f.docs / "newer" / "recipe" / "lock.yaml"
    data = yaml.safe_load(lock.read_text())
    data["saved_with"] = "dockitchen 99.0.0"
    lock.write_text(yaml.safe_dump(data))
    p = app_server(f.root, f.env)
    yield p
    p.stop()


def test_read_only_banner(page, odd):
    f = open_doc(page, odd, "/docs/newer")
    page.evaluate("() => DK.hostAction('rebuild', () => ({}))")
    rerender(page)
    f = canvas(page)
    ro = page.locator("#c-ro")
    assert ro.is_visible() and ro.text_content() == "Saved with dockitchen 99.0.0. Upgrade to edit."
    assert bar(page)["rb"] is None
    assert f.evaluate("() => __DK_HOST__.readOnly && !__DK_HOST__.can('rebuild') && !__DK_HOST__.can('comment.add')")
    assert f.text_content("#cstate").startswith("Read only: Saved with dockitchen 99.0.0")
    assert f.locator(".overall textarea, .revbar").count() == 0


def test_title_ellipsis_and_fold_at_960(page, odd):
    open_doc(page, odd, "/docs/long")
    for width in (1280, 961, 960):                 # the document bar is its own row (Task 48e): the app row folds at 960
        resized(page, width)
        folded = page.evaluate("() => document.querySelector('.top').classList.contains('folded')")
        assert folded == (width <= 960)
        t = page.evaluate("""() => { const e = document.querySelector('#c-title'), cs = getComputedStyle(e);
          return [e.scrollWidth > e.clientWidth, cs.textOverflow, cs.whiteSpace, e.textContent.length]; }""")
        assert t[0] and t[1] == "ellipsis" and t[2] == "nowrap" and t[3] > 250, t
        assert abs(box(page, ".top .in")[3] - 52) <= 0.5                     # the app row: nothing wraps
        x, _, w, _ = box(page, "#c-status")
        assert x + w <= width                                                # the chip stays on screen
    SHOTS.mkdir(exist_ok=True)
    page.screenshot(path=str(SHOTS / "doc-longtitle-1280-app.png"))


# ---------- like the mockup ----------

@pytest.mark.parametrize("width", [1440, 1280, 1000, 700, 390])
def test_like_mockup_shots(page, proc, app_ws, width):
    f = open_doc(page, proc, f"/docs/{app_ws.docs_by_state['waiting-picks']}")
    mock = mockup_page(page, "doc-release-notes-larder-1-4", width)
    mock.wait_for_selector("#c-insp.open")
    set_viewport(page, width)
    page.wait_for_timeout(300)
    a, m = shot_pair("doc-picks", page, mock, width)
    assert a.stat().st_size > 1000 and m.stat().st_size > 1000
    # the chrome matches: the brand and Jobs where the mockup has them, the app row folded at 960px the same
    # way (the mockup's own row is taller where its sample shows Rebuild and Publish), the status chip; the canvas
    # fills the rest
    for sel in (".brand", "#jobsbtn", "#c-theme"):     # top and right edges (the mockup's Jobs shows a count)
        (ax, ay, aw, _), (mx, my, mw, _) = box(page, sel), box(mock, sel)
        assert abs(ay - my) <= 2 and abs(ax + aw - mx - mw) <= 2, sel
    folded = page.evaluate("() => document.querySelector('.top').classList.contains('folded')")
    assert folded == mock.evaluate("() => document.querySelector('.top').classList.contains('folded')") == (width <= 960)
    assert abs(box(page, ".top .in")[3] - 52) <= 0.5                           # the app row; the document bar is below it
    assert page.is_visible("#c-status") and mock.is_visible("#c-status")
    assert abs(box(page, "#c-title")[1] - box(mock, "#c-title")[1]) <= 8
    fb = box(page, "iframe.cv")
    assert abs(fb[1] + fb[3] - 800) <= 1 and abs(fb[2] - width) <= 1
    # the text panel: full width on a phone, beside the diagram on a desktop
    pw = box(f, "#insp")[2]
    assert (abs(pw - width) <= 1) if width <= 560 else (pw < width)
    if width >= 1000:                                                          # an open draft takes 60% of the screen
        assert abs(pw - 0.6 * box(f, "html")[2]) <= 2, pw
    mock.close()
    if width == 1440:
        brief = mockup_page(page, "doc-answer-run-larder-in-ci", width)
        open_doc(page, proc, f"/docs/{app_ws.docs_by_state['brief-only']}")
        shot_pair("doc-brief", page, brief, width)
        brief.close()


def test_a_running_job_shows_on_the_canvas_and_holds_rebuild(page, proc, app_ws):
    """D1a (0.6): a job on the document, wherever it started (the draft page's Write it, Jobs, chat), reaches the canvas
    as the host's `wait`: a banner says so and actions that make steps (Rebuild, Review, Delete ...) are refused with
    the app's busy message; text edits and comments stay open as unsent changes. A job that stops says why there
    (jobEnded), not "Done"."""
    f = open_doc(page, proc, f"/docs/{app_ws.docs_by_state['draft-ready']}")
    f.evaluate("() => { window.__DK_HOST__.wait = 'Wait: Chris is writing the first draft'; window.DKCanvas.waitChanged(); }")
    f.wait_for_function("() => document.getElementById('banner').textContent.includes('Chris is writing the first draft')")
    assert "You can keep editing and commenting: Rebuild, Review and Delete wait until it finishes" in f.inner_text("#banner")
    assert "Rebuild waits until it finishes" in f.inner_text("#cstate")
    assert f.evaluate("() => document.querySelectorAll('#ibody .blk[contenteditable=true]').length") > 0
    refused = f.evaluate("() => window.__DK_HOST__.act('review', {}).then(() => 'ran', (e) => e.error)")
    assert refused == "Another job is still running on this document. Wait for it to finish; progress is in Jobs."
    f.evaluate("() => { window.__DK_HOST__.wait = ''; window.DKCanvas.waitChanged(); }")
    f.evaluate("() => window.DKCanvas.jobEnded({status: 'done', stopped: true, line: \"Chris's Write it stopped because "
               "the AI model refused the server's key. The document is as it was before it\"})")
    assert "stopped because the AI model refused the server's key" in f.inner_text("#banner")
    assert "err" in f.get_attribute("#banner", "class")
