"""The canvas's two hosts (Step 2.5, Task 4). Built for claude.ai (or opened as a file, or in the Library), the canvas
runs exactly as before: with a stub `window.claude`, a comment, a review request and a pick still write the store
collections, with the same fields, that they wrote at 0.1.0. Served by the app (<html data-host="app">) it gives
way to the app: no header, no Theme of its own, no instructions, no welcome."""
from __future__ import annotations

import functools
import http.server
import json
import subprocess
import threading
from pathlib import Path

import pytest

import json_cases as jc
from dockitchen.library import page_html

from .browser import open_app

ROOT = Path(__file__).resolve().parents[2]

# A store that records what the page writes: window.__writes = [{coll, op, id, keys}]. Snapshots fire once (empty)
# and again after each write, the way claude.ai's store does. The Slack wake-up succeeds and is recorded too.
STUB = """
(() => {
  const W = window.__writes = [], subs = {}, data = {};
  let n = 0;
  const snap = (c) => ({ docs: Object.entries(data[c] || {}).map(([id, v]) => ({ id, data: () => v })) });
  const fire = (c) => (subs[c] || []).forEach((cb) => cb(snap(c)));
  const rec = (c, op, id, v) => { (data[c] = data[c] || {})[id] = v; W.push({ coll: c, op, id, keys: Object.keys(v || {}).sort() }); setTimeout(() => fire(c), 0); };
  const coll = (c) => ({
    add: async (v) => { const id = 'r' + (++n); rec(c, 'add', id, v); return { id }; },
    doc: (id) => ({
      set: async (v) => rec(c, 'set', id, v), update: async (v) => rec(c, 'update', id, v),
      delete: async () => { W.push({ coll: c, op: 'delete', id, keys: [] }); delete (data[c] || {})[id]; setTimeout(() => fire(c), 0); },
      onSnapshot: (cb) => { setTimeout(() => cb({ exists: false, data: () => null }), 0); return () => {}; },
    }),
    onSnapshot: (cb) => { (subs[c] = subs[c] || []).push(cb); setTimeout(() => cb(snap(c)), 0); return () => {}; },
  });
  const db = { collection: coll };
  window.__wakes = [];
  window.DK_WAKE_CHANNEL = 'CTEST';   // a workspace's defaults.wake_channel (2026-12-18); a current page sets it from data.json
  const mcp = { callTool: async (srv, tool, args) => { window.__wakes.push([srv, tool, args.message]); return {}; } };
  const user = { id: async () => 'u-pat', profiles: async () => ({ 'u-pat': { name: 'Pat' } }) };
  window.claude = { use: async (name) => ({ db, user, mcp, comments: {} })[name] || null };
  try { localStorage.setItem('dk-writer-flow-welcome-dismissed', '1'); } catch (e) {}
})();
"""

# What 0.1.0 wrote (collection, operation, fields); the v0.1.0 run below checks this table against that release.
EXPECTED = {
    "comment": ("comments", "add", ["at", "by", "doc", "node", "pid", "quote", "run", "status", "step", "tab", "text"]),
    "review": ("reviewreq", "add", ["at", "by", "doc", "node", "reviewers", "status", "step"]),
    "pick": ("pickreq", "add", ["at", "by", "doc", "head", "status", "step"]),
}


def _page_source(which: str) -> str:
    if which == "current":
        return (ROOT / "src" / "dockitchen" / "flow_canvas.html").read_text(encoding="utf-8")
    r = subprocess.run(["git", "show", f"{which}:src/dockitchen/flow_canvas.html"], cwd=ROOT, capture_output=True,
                       text=True)
    if r.returncode:
        pytest.skip(f"{which} is not in this clone (git fetch --tags to compare the canvas with it)")
    return r.stdout


@pytest.fixture(scope="module")
def served(app_ws, tmp_path_factory):
    """Each document's flow/data.json beside a canvas page built the way `dockitchen canvas` builds it, over HTTP."""
    site = tmp_path_factory.mktemp("canvassite")
    for doc in ("draft-ready", "two-versions", "waiting-picks"):
        d = site / doc
        d.mkdir()
        code, out, err = jc.run_json(["canvas", doc], app_ws.env, app_ws.root)      # fresh: after the meta-review
        assert code == 0, err
        (d / "data.json").write_bytes((app_ws.docs / doc / "flow" / "data.json").read_bytes())
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site))
    handler.log_message = lambda *a, **k: None
    handler.extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, ".html": "text/html; charset=utf-8"}
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield site, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _open(page, served, which: str, doc: str):
    site, url = served
    src = site / f"{which}.html"
    src.write_text(_page_source(which), encoding="utf-8")
    (site / doc / "index.html").write_text(page_html(src), encoding="utf-8")
    page.dk_allowed.add(url)
    # the claude.ai page asks for its web fonts; answer here, offline
    page.route("https://fonts.googleapis.com/**", lambda r: r.fulfill(body="", content_type="text/css"))
    page.add_init_script(STUB)
    page.goto(f"{url}/{doc}/index.html")
    page.wait_for_selector(".card")
    if which != "current":          # before the "opens on text" change (2026-12-12) the reader opened the draft
        page.wait_for_timeout(300)
        if not page.is_visible("#insp.open"):
            page.locator(".card.k-doc.latest").first.click()
    page.wait_for_function("() => !!document.querySelector('#insp.open')")


def _writes(page, coll: str) -> list[dict]:
    page.wait_for_function(f"() => window.__writes.some((w) => w.coll === '{coll}')")
    return [w for w in page.evaluate("window.__writes") if w["coll"] == coll]


@pytest.mark.parametrize("which", ["current", "v0.1.0"])
def test_claude_mode_unchanged(page, served, which):
    _open(page, served, which, "draft-ready")
    assert page.evaluate("document.documentElement.dataset.host") is None
    assert page.is_visible(".bar") and page.is_visible("#theme")
    # a comment on the whole draft
    page.click(".overall > summary")
    page.fill(".overall textarea", "Shorter, please.")
    page.click(".overall button[type=submit]")
    w = _writes(page, "comments")[0]
    assert (w["coll"], w["op"], w["keys"]) == EXPECTED["comment"]
    # a review request: the record, then the wake-up
    page.click(".revbar .btn.pri")
    page.click("text=Yes, run reviews")
    w = _writes(page, "reviewreq")[0]
    assert (w["coll"], w["op"], w["keys"]) == EXPECTED["review"]
    page.wait_for_function("() => window.__wakes.length > 0")
    assert page.evaluate("window.__wakes[0][2]").startswith("[dockitchen] review doc=draft-ready ref=reviewreq/")
    # a pick between two versions
    page.goto("about:blank")
    _open(page, served, which, "two-versions")
    page.locator("#insp button", has_text="Close").click()          # the text panel covers the diagram's buttons
    page.locator(".lanebtn:not(:disabled)").first.click()
    page.locator(".confirm button.pri, dialog button.pri, .cfbox button.pri").filter(has_text="Pick").first.click()
    w = _writes(page, "pickreq")[0]
    assert (w["coll"], w["op"], w["keys"]) == EXPECTED["pick"]


def _more_writes(page, served, which: str, review_step: str) -> list[tuple]:
    """A hand edit, a publish request and a delete-steps request on the draft; a point switched on the picks."""
    _open(page, served, which, "draft-ready")
    blk = page.locator("#ibody .blk.ed").first
    blk.click()
    page.keyboard.press("End")
    page.keyboard.type(" More.")
    page.locator("#ititle").click()                                     # leaving the paragraph saves the edit
    _writes(page, "edits")
    page.locator("#insp button", has_text="Close").click()
    page.locator('.card[data-id="publish"]').click()
    page.locator("#ibody .pub .btn.pri.big").click()
    page.locator("text=Yes, publish").click()
    _writes(page, "publish")
    got = page.evaluate("window.__writes")
    page.goto("about:blank")                                         # a request in flight disables the others: a new load
    _open(page, served, which, "draft-ready")
    page.locator("#insp button", has_text="Close").click()
    page.locator('.card[data-id="s001-step"] .dots, .card[data-id="s001-call"] .dots').first.click(force=True)
    page.locator("button[role=menuitem]", has_text="Delete s001").click()
    page.locator("button.danger", has_text="Delete").click()
    _writes(page, "prunereq")
    got += page.evaluate("window.__writes")
    page.goto("about:blank")
    _open(page, served, which, "waiting-picks")
    if not page.is_visible('#insp .swrow'):            # 0.1.0 opened the draft: go to the picks
        page.locator("#insp button", has_text="Close").click()
        page.locator(f'.card[data-id="{review_step}-pick"]').click()
    page.locator("#insp .swrow input[type=checkbox]").first.click(force=True)
    _writes(page, "metapicks")
    got += page.evaluate("window.__writes")
    return [(w["coll"], w["op"], tuple(w["keys"])) for w in got
            if w["coll"] in ("edits", "publish", "prunereq", "metapicks")]


def test_claude_mode_edits_publish_prune_metapicks_unchanged(page, served, app_ws):
    now = _more_writes(page, served, "current", app_ws.review_step)
    colls = [c for c, _, _ in now]
    for c in ("edits", "publish", "prunereq", "metapicks"):
        assert c in colls, (c, now)
    _page_source("v0.1.0")        # skips, with its reason, when this clone has no v0.1.0 tag to compare with
    old_page = page.context.new_page()
    old_page.dk_allowed = page.dk_allowed
    then = _more_writes(old_page, served, "v0.1.0", app_ws.review_step)
    old_page.close()
    # first write of each collection: the same operation and the same fields as 0.1.0
    first = lambda ws: {c: (op, keys) for c, op, keys in reversed(ws)}   # noqa: E731
    assert first(now) == first(then), (now, then)


def test_app_mode_hides_own_header_theme_instructions(page, proc):
    open_app(page, proc)
    page.evaluate("localStorage.setItem('dk-writer-flow-theme', 'dark'); localStorage.removeItem('dk-writer-flow-welcome-dismissed')")
    page.goto(proc.url + "/docs/draft-ready/canvas/")      # outside the app's page: the read-only fallback host
    page.wait_for_selector(".card")
    assert page.evaluate("document.documentElement.dataset.host") == "app"
    assert not page.is_visible(".bar") and not page.is_visible("#theme") and not page.is_visible("#help")
    assert page.evaluate("document.documentElement.dataset.theme") is None     # not the canvas's remembered theme
    assert page.locator("#welcome").is_hidden()
    assert page.locator(".instructions, #instructions, .tv").count() == 0
    assert page.locator(".zfoot .fkey").count() == 1 and page.locator(".bar .legend").count() == 0
    assert page.locator("link[href*='fonts.googleapis']").count() == 0
    # read only without the app around it: no comment box, no review button, no pick buttons
    assert page.locator(".overall textarea, .revbar, .lanebtn").count() == 0


def test_claude_mode_review_bar_without_reviewers_names_no_zero_calls(page, served):
    """Claude mode, the meta-reviewer not applying on its own and no reviewers listed in the data (the workspace's
    whole panel runs): the bar says a call per reviewer, never "about 0 model calls" (final review, Minor 13)."""
    site, _ = served
    d = site / "no-reviewers"
    d.mkdir(exist_ok=True)
    data = json.loads((site / "draft-ready" / "data.json").read_text())
    (d / "data.json").write_text(json.dumps({**data, "doc": data["doc"], "reviewers": [], "auto_meta": False}))
    _open(page, served, "current", "no-reviewers")
    span = page.text_content(".revbar .revtxt span")
    assert span.startswith("All reviewers, then you pick the points ") and span.endswith(" one model call per reviewer"), span
    page.click(".revbar .btn.pri")
    line = page.text_content(".revconfirm span")
    assert line.endswith("? One model call per reviewer.") and "0 model calls" not in line, line
