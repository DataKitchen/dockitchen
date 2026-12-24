"""Changes in this step (0.6.1), in a browser: the draft's tab lists each change with its cause, folds the unchanged
paragraphs, steps through the changes, and reverts one as a new step with no model call (then Undo). An older step is
read only; a job on the document, or an unsent edit on the paragraph, disables the revert and says why."""
from __future__ import annotations

import os
import subprocess

import pytest

from .browser import app_server
from .test_actions_page import open_settled, settled
from .workspace import _drafted, _js, build_app_ws

TAB = "Changes in this step"


def _edited(f, doc: str) -> str:
    """A drafted document with a hand edit on p1 (its current version): the edit step."""
    _drafted(f, doc)
    step = _js(f, "add", doc, "edit", "--scope", "paragraph", "--target", "p1", "--body", "Other words, and more.")["step"]
    _js(f, "run", doc, step)
    return step


@pytest.fixture(scope="module")
def cws(tmp_path_factory):
    f = build_app_ws(tmp_path_factory.mktemp("changespage"))
    f.edit_steps = {doc: _edited(f, doc) for doc in ("rv-flow", "rv-busy", "rv-tab", "rv-look")}
    env = {**os.environ, **f.env}
    for args in (("add", "-A"), ("commit", "-q", "-m", "more documents")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env=env)
    return f


@pytest.fixture(scope="module")
def cproc(_chromium, cws):
    p = app_server(cws.root, cws.env)
    yield p
    p.stop()


def open_tab(f, step: str) -> None:
    f.wait_for_function("(s) => DKCanvas.open(s)", arg=step)
    f.click(f"#itabs button:has-text('{TAB}')")
    f.wait_for_selector("#insp .chg")


def view(f) -> dict:
    return f.evaluate("""() => { const q = (s) => document.querySelector('#insp ' + s), all = (s) => [...document.querySelectorAll('#insp ' + s)];
      return { head: q('.chghead p').textContent, meta: q('.chgmeta').textContent, pos: q('.chgpos').textContent,
               note: q('.chgnote').textContent, rows: all('.chgrow.ch').map((r) => r.dataset.para),
               dels: all('.chgrow.ch del.ed-del').map((d) => d.textContent), inss: all('.chgrow.ch mark.ed-ins').map((d) => d.textContent),
               side: all('.chgrow.ch .chgside').map((s) => s.textContent), folds: all('.chgfold').map((b) => b.textContent),
               buttons: all('.chg button.btn').map((b) => [b.textContent, b.disabled]) }; }""")


def test_the_tab_lists_each_change_with_its_cause_then_reverts_it_and_undoes(page, cproc, cws):
    doc, step = "rv-flow", cws.edit_steps["rv-flow"]
    f = open_settled(page, cproc, f"/docs/{doc}")
    open_tab(f, step)
    v = view(f)
    assert v["head"].startswith("What step 2 changed in ") and v["meta"].endswith("1 change"), v
    assert v["rows"] == ["p1"] and v["pos"] == "Change 1 of 1", v
    assert any("removed: " in d for d in v["dels"]) and any("added: " in d for d in v["inss"]), v    # said to a screen reader
    assert v["side"][0].startswith("Hand edit"), v
    assert v["folds"] and all(x.startswith("Show ") and "unchanged paragraph" in x for x in v["folds"]), v
    assert ["Revert paragraph", False] in v["buttons"] and ["Revert whole step", False] in v["buttons"], v
    # the line above the tab says what can be done here (it said "Read only." until 2026-12-24); attribution is off,
    # and one hand edit leaves no cause to explain, so no note about it
    assert f.text_content("#cstate") == "Revert a change to take it back: a new step, with no model call.", f.text_content("#cstate")
    assert not f.query_selector("#insp .chgatt")
    # the row's three columns are laid out: the app shell hides its own top `.bar`, which once took the row's marker too
    txt, side = f.evaluate("() => ['.txt', '.chgside'].map((s) => document.querySelector('#insp .chgrow.ch ' + s).getBoundingClientRect().width)")
    assert txt > side > 0, (txt, side)
    # Whole document shows every paragraph, nothing folded
    f.click("#insp .chgseg button:has-text('Whole document')")
    f.wait_for_function("() => !document.querySelector('#insp .chgfold') && document.querySelectorAll('#insp .chgrow.same').length > 0")
    # revert the paragraph: a new step, no model call, Undo in the banner
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(f"/api/docs/{doc}/revert")) as resp:
        f.click("#insp .chgside button:has-text('Revert paragraph')")
    out = resp.value.json()
    assert resp.value.status == 200 and out["reverts"] == step and out["reverted"] == ["p1"], out
    f.wait_for_function("() => /^Reverted paragraph 1\\. Made .*, with no model call\\./.test(document.getElementById('btext').textContent)")
    settled(page)
    # the edit step is no longer the current version: its tab is read only now (once the new data has landed)
    f.wait_for_function("(s) => DKCanvas.open(s)", arg=out["step"], timeout=60000)
    open_tab(f, step)
    v = view(f)
    assert v["note"].startswith("Read only: only the latest draft"), v
    # one read-only message: the tab's, which says why; the line above it does not repeat a bare "Read only."
    assert "Read only" not in f.text_content("#cstate"), f.text_content("#cstate")
    assert f.evaluate("() => [...document.querySelectorAll('#insp .chgnote')].filter((x) => /read only/i.test(x.textContent)).length") == 1
    assert not [b for b in v["buttons"] if b[0].startswith("Revert")], v
    # the revert step's own tab names what it reverted; Undo makes one more step that puts the edit back
    settled(page)
    open_tab(f, out["step"])
    f.wait_for_selector("#insp .chgnav button:has-text('Undo this revert')", timeout=60000)
    # a refresh can still land here: the revert's own doc event may come after settled() saw none in flight. On
    # 0.6.1 it put the box back on its first tab and took this button away (the flake on CI); the tab now stays.
    f.evaluate("() => { const h = window.__DK_HOST__; return h.data().then((d) => h._data.forEach((cb) => cb(d))); }")
    f.wait_for_selector("#insp .chgnav button:has-text('Undo this revert')", timeout=5000)
    v = view(f)
    assert v["head"].startswith("What step 3 took back in ") and v["side"][0].startswith("Revert of step 2"), v
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(f"/api/docs/{doc}/revert")) as resp:
        f.click("#insp .chgnav button:has-text('Undo this revert')")
    undo = resp.value.json()
    assert resp.value.status == 200 and undo["reverts"] == out["step"], undo


def test_revert_is_disabled_while_a_job_runs_and_on_an_unsent_edit(page, cproc, cws):
    doc, step = "rv-busy", cws.edit_steps["rv-busy"]
    f = open_settled(page, cproc, f"/docs/{doc}")
    push = "(w) => { const h = window.__DK_HOST__; h.wait = w; return h.data().then((d) => h._data.forEach((cb) => cb(d))); }"
    f.evaluate(push, "Wait: Review running")
    open_tab(f, step)
    v = view(f)
    assert v["note"] == "Wait: Review running: revert waits until it finishes.", v
    assert ["Revert paragraph", True] in v["buttons"] and ["Revert whole step", True] in v["buttons"], v
    f.evaluate(push, "")
    # an unsent edit on the changed paragraph: its revert is off, and the note says why
    f.click("#itabs button:has-text('Post')")
    f.locator('#insp p.blk.ed[data-pid="p1"]').click()
    page.keyboard.press("End")
    page.keyboard.type(" Typed.")
    f.click("#itabs button:has-text('Writer')")
    f.wait_for_function("() => DKCanvas.changes().edits.length === 1")
    f.click(f"#itabs button:has-text('{TAB}')")
    f.wait_for_selector("#insp .chg")
    v = view(f)
    assert ["Revert paragraph", True] in v["buttons"], v
    assert "You have an unsent edit here. Rebuild or discard it first." in v["side"][0], v


def test_a_data_refresh_keeps_the_open_tab(page, cproc, cws):
    """0.6.2: every data refresh (a doc event, a job ending) reopened the box on its first tab (Post), so a writer on
    "Changes in this step" was thrown back to the text. The open tab stays open across a refresh."""
    doc, step = "rv-tab", cws.edit_steps["rv-tab"]
    f = open_settled(page, cproc, f"/docs/{doc}")
    open_tab(f, step)
    push = "() => { const h = window.__DK_HOST__; return h.data().then((d) => h._data.forEach((cb) => cb(d))); }"
    sel = "() => (document.querySelector('#itabs button[aria-selected=\"true\"]') || {}).textContent"
    for _ in range(2):
        f.evaluate(push)
        f.wait_for_selector("#insp .chg")
        assert f.evaluate(sel) == TAB
    # the refresh also keeps the tab through the page's own reload (DKCanvas.refresh)
    f.evaluate("() => DKCanvas.refresh()")
    f.wait_for_selector("#insp .chg")
    assert f.evaluate(sel) == TAB


# A step's tab data, changed in the page (the host's data, pushed again): entries with no cause, an older step, a
# table changed whole, paid attribution off on a step that applied several points.
RESHAPE = """(a) => { const h = window.__DK_HOST__; return h.data().then((d) => {
  const n = d.nodes.find((x) => (x.tabs || []).some((t) => t.changes && t.changes.step === a.step)), ch = n.tabs.find((t) => t.changes).changes;
  if (a.old) ch.head = false;
  if (a.bare) ch.entries.forEach((e) => { e.causes = []; });
  ch.entries = ch.entries.filter((e) => e.para !== 'p9');   // the host may hand back the same object
  if (a.table) ch.entries.push({ kind: 'changed', block: 'table', para: 'p9', causes: [],
    old: '| a | b |\\n|---|---|\\n| 1 | 2 |', new: '| a | b |\\n|---|---|\\n| 1 | 3 |' });
  if (a.points) { ch.points = a.points; ch.attribution = { state: 'off' }; }
  h._data.forEach((cb) => cb(d)); }); }"""


def test_the_layout_and_labels_follow_what_the_rows_hold(page, cproc, cws):
    """2026-12-24, after a design review: no row with a note or a button leaves no empty side column; a table changed
    whole says Removed and Added; the attribution-off note shows only where causes are missing from several points."""
    doc, step = "rv-look", cws.edit_steps["rv-look"]
    f = open_settled(page, cproc, f"/docs/{doc}")
    open_tab(f, step)
    assert not f.query_selector("#insp .chg.noside")                       # a cause and a revert: the side column stays
    # an older step (no revert) whose changes have no known cause: no side column, the text takes the row's width
    f.evaluate(RESHAPE, {"step": step, "old": True, "bare": True, "table": True})
    f.wait_for_selector("#insp .chg.noside .chgblk")
    assert not f.query_selector("#insp .chgside")
    w = f.evaluate("""() => { const r = document.querySelector('#insp .chgrow.ch'), t = r.querySelector('.txt');
      return [t.getBoundingClientRect().width, r.getBoundingClientRect().width]; }""")
    assert w[0] > w[1] - 40, w
    # the table changed whole: a visible Removed over the old one and Added over the new one, and the screen-reader words
    labs = f.evaluate("() => [...document.querySelectorAll('#insp .chgblk')].map((b) => [b.className, b.querySelector('.blklab').textContent, b.querySelector('.sr').textContent])")
    assert labs == [["chgblk old", "Removed", "removed: "], ["chgblk new", "Added", "added: "]], labs
    deco = f.evaluate("() => getComputedStyle(document.querySelector('#insp .chgblk.old .blklab')).display")
    assert deco == "inline-block", deco                                     # so the old block's strike does not cross it
    # attribution off: no note for a step that applied one point; a note when several points left changes unexplained
    f.evaluate(RESHAPE, {"step": step, "bare": True, "table": True, "points": ["P1"]})
    f.wait_for_function("() => document.querySelectorAll('#insp .chgblk').length === 2")
    assert not f.query_selector("#insp .chgatt")
    f.evaluate(RESHAPE, {"step": step, "bare": True, "table": True, "points": ["P1", "P2"]})
    f.wait_for_selector("#insp .chgatt")
    assert f.text_content("#insp .chgatt") == "Matching each change to its point or comment is off for this workspace."
