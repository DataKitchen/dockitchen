"""The writing-first New document page (Step 2.6, plan B17, Task 48b): `/new`, the template `category:`, starting a
document from a title and notes with or without reviewers, `dockitchen think` (one model call each) and its job, and
the examples of how other documents started. The browser tests skip where Chromium is missing."""
from __future__ import annotations

import json
import os
import subprocess
import time

import pytest
import yaml

import json_cases as jc
from dockitchen import jobs
from dockitchen.app import bridge
from dockitchen.app.routes import ApiError
from dockitchen.engine import templates_lib as tl

from .browser import app_server, open_app
from .http import get, post, running
from .test_templates_api import add_template

ESSAY = {"label": "Essay", "description": "An argument, written down.", "category": "Email",
         "inputs": [{"key": "title", "label": "Title", "required": True},
                    {"key": "brief", "label": "Notes", "type": "text"},
                    {"key": "links", "label": "Pages it may link to", "type": "list"}],
         "review": {"panel": ["editor"]}}
ANGLES = {"items": [{"title": f"Angle {n}", "why": f"Why {n}."} for n in range(1, 5)]}


def _cli(ws, *argv):
    code, out, err = jc.run_json([*argv, "--json"], ws.env, ws.root)
    assert code == 0, (argv, out, err)
    return json.loads(out)


def _git(ws, *args, date: str | None = None):
    env = {**os.environ, **ws.env}
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    subprocess.run(["git", *args], cwd=ws.root, check=True, capture_output=True, env=env)


def _example(ws, doc: str, brief: str, words: int, date: str, published: int = 0, question: str = "") -> None:
    """A document made from `essay` with `brief`, a first draft of `words` words under two `##` headings, committed at
    `date`, published `published` times."""
    _cli(ws, "new", doc, "--template", "essay", "--input", f"title={doc.title()}", "--input", f"brief={brief}")
    body = " ".join(["word"] * words)
    draft = f"# {doc.title()}\n\n## First part\n\n{body}\n\n## Second part\n\nEnd.\n"
    jc.add_step(ws, "s001", doc=doc, after="seed", action="draft", persona="writers/house", body="Draft it.\n")
    ws.responses.write_text(json.dumps([f"<text>{draft}</text>"]))
    _cli(ws, "run", doc, "s001", "--no-review", "--no-steps")
    ws.responses.write_text("[]")
    if published:
        recs = {f"site@v{n}": {"at": f"2026-12-1{n}T00:00:00+00:00"} for n in range(published)}
        (ws.docs / doc / "published.json").write_text(json.dumps(recs))
    _git(ws, "add", "-A")
    _git(ws, "commit", "-q", "-m", f"{doc}", date=date)


@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    f = jc.build(tmp_path_factory.mktemp("newpage"))
    mp = pytest.MonkeyPatch()
    for k, v in f.env.items():
        mp.setenv(k, v)
    add_template(f, "essay", ESSAY)
    _git(f, "add", "-A")
    _git(f, "commit", "-q", "-m", "essay template")
    _example(f, "short-one", "A short start.", 40, "2026-12-15T10:00:00+00:00", published=2)
    _example(f, "long-one", "1. First point\n2. Second point", 400, "2026-12-01T10:00:00+00:00")
    _example(f, "middle-one", "Thesis: one table, two verdicts.", 120, "2026-12-10T10:00:00+00:00", published=1)
    _example(f, "pasted", "Imported from a Google Doc.", 900, "2026-12-11T10:00:00+00:00")
    yield f
    mp.undo()


@pytest.fixture(autouse=True)
def _workspace_env(ws, monkeypatch):
    for k, v in ws.env.items():
        monkeypatch.setenv(k, v)
    from dockitchen import workspace
    workspace._load.cache_clear()


@pytest.fixture(scope="module")
def app(ws):
    with running(ws.root) as a:
        yield a


# ---------- the template's category ----------

def test_template_category_groups(ws, app):
    ts = {t["name"]: t for t in get(app, "/api/templates").json()["templates"]}
    assert ts["essay"]["category"] == "Email" and ts["post"]["category"] == ""
    assert ts["essay"]["calls_draft"] == 1 and ts["essay"]["calls"] == 4
    assert (ts["essay"]["title_key"], ts["essay"]["notes_key"], ts["essay"]["links_key"]) == ("title", "brief", "links")
    assert ts["post"]["notes_key"] is None
    sch = tl.schema()
    good = {"name": "xx", "label": "X", "version": 1, "voice": "writers/house", "brief": "b.md", "category": "Email"}
    packaged = json.loads(tl.PACKAGED_SCHEMA.read_text())
    assert tl.check_schema(good, packaged, "template", packaged) == []
    assert tl.check_schema({**good, "category": "x" * 41}, packaged, "template", packaged)
    assert tl.check_schema({**good, "category": ""}, packaged, "template", packaged)
    assert sch is not None


# ---------- starting a document from a title and notes ----------

def test_new_page_requires_template(app):
    r = get(app, "/new")
    assert r.status == 200 and '<meta name="dk-csrf"' in r.text and "/static/pages/new.js" in r.text
    assert post(app, "/api/templates//start", {"title": "x", "notes": "y"}).status in (400, 404)
    assert post(app, "/api/templates/nothing/start", {"title": "x", "notes": "y"}).status == 404


def test_start_maps_title_and_notes(ws, app):
    r = post(app, "/api/templates/essay/start", {"title": "Green and wrong", "notes": "Tests passed.\nStill wrong.",
                                                 "inputs": {"links": "/a/\n/b/"}})
    assert r.status == 200, r.text
    saved = yaml.safe_load((ws.docs / r.json()["doc"] / "recipe" / "inputs.yaml").read_text())
    assert saved["title"] == "Green and wrong" and saved["brief"] == "Tests passed.\nStill wrong."
    assert saved["links"] in ("/a/\n/b/", ["/a/", "/b/"])
    r = post(app, "/api/templates/post/start", {"title": "No notes here", "notes": "Some notes"})
    assert r.status == 400 and "notes" in r.json()["error"]


def test_new_page_draft_without_reviewers(app, monkeypatch):
    seen = []

    def fake(tool, doc, calls, files=None, estimate_calls=None):
        seen.append((calls, estimate_calls))
        return {"job": "20261220-000000-abcd", "status": "running", "doc": doc, "estimate_calls": estimate_calls}
    monkeypatch.setattr(bridge, "start_job", fake)
    r = post(app, "/api/templates/essay/start", {"title": "Only a draft", "notes": "n", "draft": True, "reviews": False})
    assert r.status == 200 and r.json()["estimate_calls"] == 1
    doc = r.json()["doc"]
    assert seen[-1] == ([["add", doc, "draft", "--scope=document", "--body-file={file:body.md}"],
                         ["run", doc, "{step}", "--no-review"]], 1)
    r = post(app, "/api/templates/essay/start", {"title": "With reviewers", "notes": "n", "draft": True})
    assert r.status == 200 and r.json()["estimate_calls"] == 4
    assert seen[-1][0][1] == ["run", r.json()["doc"], "{step}"]
    assert post(app, "/api/templates/essay/start", {"title": "x", "notes": "n", "reviews": "no"}).status == 400


def test_new_page_start_made_but_draft_did_not_start(ws, app, monkeypatch):
    """A budget or a busy document stops the draft after `new` made the document: the error names it (`doc`)."""
    def refuse(tool, doc, calls, files=None, estimate_calls=None):
        raise ApiError(429, "You have used today's model calls.")
    monkeypatch.setattr(bridge, "start_job", refuse)
    r = post(app, "/api/templates/essay/start", {"title": "Over budget", "notes": "Some notes.", "draft": True})
    body = r.json()
    assert r.status == 429 and body["doc"] == "over-budget", body
    assert "was made, but its first draft did not start" in body["error"]
    assert (ws.docs / "over-budget" / "recipe" / "inputs.yaml").is_file()


# ---------- think: one model call each ----------

def test_think_helper_is_one_call(ws, app, tmp_path, monkeypatch):
    from dockitchen import backends, think
    from dockitchen.backends.fake import FakeBackend
    notes = tmp_path / "notes.md"
    notes.write_text("Working title: Green and wrong\n\nTests passed. The dashboard was wrong.\n")
    fake = FakeBackend([json.dumps(ANGLES)])
    monkeypatch.setattr(backends, "backend_for", lambda model: (fake, model))
    got = think.think("angles", notes.read_text(), "essay")
    assert len(fake.calls) == 1 and got == [{"title": f"Angle {n}", "why": f"Why {n}."} for n in range(1, 5)]
    assert "Tests passed." in fake.calls[0][1] and "Essay" in fake.calls[0][1]

    fake2 = FakeBackend([json.dumps({"items": [{"template": "nothing", "reason": "made up"},
                                               {"template": "essay", "reason": "It argues a point."},
                                               {"template": "post", "reason": "Or a post."},
                                               {"template": "notes", "reason": "A third."}]})])
    monkeypatch.setattr(backends, "backend_for", lambda model: (fake2, model))
    got = think.think("suggest-template", notes.read_text(), None)
    assert len(fake2.calls) == 1
    assert got == [{"template": "essay", "reason": "It argues a point."}, {"template": "post", "reason": "Or a post."}]

    # the command itself, on the fake backend: one JSON object, one call
    ws.responses.write_text(json.dumps([json.dumps(ANGLES)]))
    out = _cli(ws, "think", "angles", f"--notes-file={notes}", "--template=essay")
    assert out["kind"] == "angles" and len(out["items"]) == 4
    ws.responses.write_text("[]")

    seen = {}

    def fake_job(tool, doc, calls, files=None, estimate_calls=None):
        seen.update(tool=tool, doc=doc, calls=calls, files=files, estimate=estimate_calls)
        return {"job": "20261220-000000-abcd", "status": "running", "doc": doc, "estimate_calls": estimate_calls}
    monkeypatch.setattr(bridge, "start_job", fake_job)
    r = post(app, "/api/new/think", {"kind": "angles", "title": "Green", "notes": "$(touch pwned)\nTwo", "template": "essay"})
    assert r.status == 200 and r.json() == {"job": "20261220-000000-abcd", "estimate_calls": 1}
    assert seen["tool"] == "think" and seen["doc"] is None and seen["estimate"] == 1
    assert seen["calls"] == [["think", "angles", "--notes-file={file:notes.md}", "--template=essay"]]
    assert "$(touch pwned)" in seen["files"]["notes.md"] and "Green" in seen["files"]["notes.md"]
    assert post(app, "/api/new/think", {"kind": "poem", "title": "x", "notes": "y"}).status == 400
    assert post(app, "/api/new/think", {"kind": "angles", "title": "", "notes": " "}).status == 400
    assert post(app, "/api/new/think", {"kind": "angles", "title": "x", "notes": "y", "template": "nothing"}).status == 404


def test_think_job_runs_and_its_result_reads(ws, app):
    ws.responses.write_text(json.dumps([json.dumps({"items": ["Who found it?", "When?", "How long?", "What now?"]})]))
    try:
        r = post(app, "/api/new/think", {"kind": "questions", "title": "Green", "notes": "Tests passed."})
        assert r.status == 200, r.text
        job = r.json()["job"]
        for _ in range(300):
            r = get(app, f"/api/new/think/{job}")
            assert r.status == 200, r.text
            got = r.json()
            if got["status"] not in ("queued", "running"):
                break
            time.sleep(0.1)
        assert got["status"] == "done", got
        assert got["kind"] == "questions" and got["items"] == ["Who found it?", "When?", "How long?", "What now?"]
        rec = json.loads((ws.root / jobs.DIR / job / "job.json").read_text())
        assert rec["tool"] == "think" and rec["estimate_calls"] == 1 and rec["doc"] is None
    finally:
        ws.responses.write_text("[]")
    assert get(app, "/api/new/think/j20261220-000000-abcdef").status == 404


# ---------- examples ----------

def test_examples_cache_runs_one_git_log(app, monkeypatch):
    """The examples are read with one `git log` for all documents' first commit times, not one per document."""
    from dockitchen.app.api import new
    real = subprocess.run
    logs = []

    def counting(argv, *a, **kw):
        if list(argv[:2]) == ["git", "log"]:
            logs.append(list(argv))
        return real(argv, *a, **kw)
    monkeypatch.setattr(new.subprocess, "run", counting)
    new._cache.clear()
    r = get(app, "/api/new/examples?sort=newest")
    assert r.status == 200, r.text
    rows = r.json()["examples"]
    assert len([x for x in rows if x["doc"] in ("long-one", "middle-one", "short-one")]) == 3
    assert len(logs) == 1, logs
    assert {x["doc"]: x["created"][:10] for x in rows}["long-one"] == "2026-12-01"


def test_examples_sorted_longest_first(app):
    mine = ("long-one", "middle-one", "short-one")

    def get_rows(q=""):
        r = get(app, "/api/new/examples" + q)
        assert r.status == 200, r.text
        return [row for row in r.json()["examples"] if row["doc"] in mine + ("pasted", jc.DOC)]
    rows = get_rows()
    names = [r["doc"] for r in rows]
    assert names == ["long-one", "middle-one", "short-one"]     # no "Imported" brief, no document without a brief
    top = rows[0]
    assert top["template"] == "Essay" and top["title"] == "Long-One"
    assert top["brief"] == "1. First point\n2. Second point" and top["question"] == ""
    assert top["headings"] == ["First part", "Second part"] and top["words"] > 400
    assert top["steps"] == 1 and top["history"] == ["First draft"] and top["published"] == 0
    assert top["created"].startswith("2026-12-01")
    assert [r["doc"] for r in get_rows("?sort=newest")] == ["short-one", "middle-one", "long-one"]
    pub = get_rows("?sort=published")
    assert [(r["doc"], r["published"]) for r in pub] == [("short-one", 2), ("middle-one", 1), ("long-one", 0)]
    assert "Published to Site" in pub[0]["history"][-1]
    assert get(app, "/api/new/examples?sort=random").status == 400


# ---------- the page ----------

@pytest.fixture(scope="module")
def new_proc(_chromium, ws):
    p = app_server(ws.root, ws.env)
    yield p
    p.stop()


def test_documents_new_button_links_to_new(page, new_proc):
    open_app(page, new_proc, "/documents")
    page.wait_for_selector(".ph .acts a.btn.pri")
    assert page.locator(".ph .acts a.btn.pri").get_attribute("href") == "/new"


def test_new_page_layout_and_template_pick(page, new_proc):
    open_app(page, new_proc, "/new")
    page.wait_for_selector("#main[data-new-drawn]")
    from .compare import SHOTS
    SHOTS.mkdir(exist_ok=True)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.screenshot(path=str(SHOTS / "new-1440-empty.png"))
    draft = page.locator(".nd-foot .nd-nodraft")
    assert draft.is_disabled() and draft.inner_text() == "Pick a template to draft"
    assert "Required before you can draft." in page.locator(".nd-tbar").inner_text()
    tabs = page.locator("[role=tab]")
    assert tabs.count() == 3 and tabs.nth(0).get_attribute("aria-selected") == "true"
    assert "Required" in tabs.nth(0).inner_text()
    assert "All 3 templates" in page.locator(".nd-alllabel").text_content()
    assert page.locator(".nd-cats button", has_text="Email").count() == 1
    page.locator(".nd-tlist [role=option]", has_text="Essay").click()
    assert "Essay" in page.locator(".nd-tbar").inner_text() and page.locator(".nd-tbar button").inner_text() == "Change"
    assert "Picked" in tabs.nth(0).inner_text()
    assert "about 4 model calls" in page.locator(".nd-foot").inner_text()
    page.locator(".nd-foot input[type=checkbox]").uncheck()
    assert "1 model call" in page.locator(".nd-foot").inner_text()
    page.fill("#nd-title", "Green dashboard, wrong numbers")
    page.fill("#nd-notes", "Tests all passed. The revenue dashboard was still wrong, and finance found it first.")
    page.screenshot(path=str(SHOTS / "new-1440.png"))
    page.fill("#nd-notes", "\n".join(f"Line {n} of my notes." for n in range(80)))
    # the notes grow, so the page column scrolls, never the textarea
    sizes = page.evaluate("""() => { const t = document.querySelector('#nd-notes'), c = document.querySelector('.nd-main');
      return [t.scrollHeight - t.clientHeight, c.scrollHeight > c.clientHeight, document.documentElement.scrollHeight
              - document.documentElement.clientHeight]; }""")
    assert sizes[0] <= 2 and sizes[1] and sizes[2] <= 2, sizes
    page.screenshot(path=str(SHOTS / "new-1440-long.png"))


def test_new_page_examples_and_modal(page, new_proc):
    open_app(page, new_proc, "/new")
    page.wait_for_selector("#main[data-new-drawn]")
    page.locator("[role=tab]", has_text="Examples").click()
    page.wait_for_selector(".nd-ex-list button")
    first = page.locator(".nd-ex-list button").first
    assert "Essay" in first.inner_text() and "words" in first.inner_text()
    assert "1. First point" in page.locator(".nd-ex-cur blockquote").inner_text()
    from .compare import SHOTS
    page.set_viewport_size({"width": 1440, "height": 900})
    page.screenshot(path=str(SHOTS / "new-1440-examples.png"))
    page.locator(".nd-ex-cur button", has_text="Full view").click()
    dlg = page.locator("[role=dialog]")
    assert dlg.is_visible() and "First part" in dlg.inner_text()
    assert page.evaluate("() => document.activeElement.closest('[role=dialog]') !== null")
    for _ in range(6):                      # the focus stays inside the dialog
        page.keyboard.press("Tab")
        assert page.evaluate("() => document.activeElement.closest('[role=dialog]') !== null")
    page.screenshot(path=str(SHOTS / "new-1440-full-view.png"))
    page.keyboard.press("Escape")
    assert page.locator("[role=dialog]").count() == 0
    page.fill("#nd-notes", "")
    page.locator(".nd-ex-cur button", has_text="Start my notes like this").click()
    assert page.locator("#nd-notes").input_value() == "1. \n2. "


def test_new_page_think_angles(page, new_proc, ws):
    open_app(page, new_proc, "/new")
    page.wait_for_selector("#main[data-new-drawn]")
    page.fill("#nd-title", "Green and wrong")
    page.fill("#nd-notes", "Tests passed. The dashboard was wrong.")
    ws.responses.write_text(json.dumps([json.dumps(ANGLES)]))
    try:
        page.locator("[role=tab]", has_text="Think").click()
        page.locator(".nd-helpers button", has_text="Find angles").click()
        page.wait_for_selector("#nd-angle-3", timeout=30000)
    finally:
        ws.responses.write_text("[]")
    from .compare import SHOTS
    page.set_viewport_size({"width": 1440, "height": 900})
    page.screenshot(path=str(SHOTS / "new-1440-think.png"))
    page.locator("#nd-angle-1").click()
    assert page.locator("#nd-notes").input_value().startswith("Angle: Angle 2\n")
    assert page.locator("#nd-angle-1").get_attribute("aria-pressed") == "true"
    page.set_viewport_size({"width": 390, "height": 800})
    # the page's own parts fit a phone (the app's top bar collapses on its own, outside this page)
    wide = page.evaluate("""() => [...document.querySelectorAll('.nd, .nd *')].filter(e => e.getBoundingClientRect().right > 391)
      .slice(0, 8).map(e => e.tagName + '.' + e.className + ' ' + Math.round(e.getBoundingClientRect().right))""")
    assert not wide, wide
    page.screenshot(path=str(SHOTS / "new-390.png"), full_page=True)


def test_new_page_draft_refused_after_the_document_was_made(page, new_proc):
    """The start answers 429 with `doc` (the document was made, its draft did not start): the foot shows the error and
    an Open link, the stored notes are cleared, and nothing can start a second document (no <slug>-2)."""
    starts = []

    def refuse(route):
        starts.append(route.request.post_data)
        route.fulfill(status=429, content_type="application/json",
                      body=json.dumps({"error": "refused-doc was made, but its first draft did not start: "
                                                "You have used today's model calls.", "doc": "refused-doc"}))
    page.route("**/api/templates/*/start", refuse)
    open_app(page, new_proc, "/new")
    page.wait_for_selector("#main[data-new-drawn]")
    page.locator(".nd-tlist [role=option]", has_text="Essay").click()
    page.fill("#nd-title", "Refused doc")
    page.fill("#nd-notes", "Notes that went into the document.")
    page.locator(".nd-foot .nd-draft", has_text="Draft it").click()
    page.locator(".ac-dlg button", has_text="Write it now").click()
    link = page.locator(".nd-foot a", has_text="Open refused-doc")
    link.wait_for()
    assert link.get_attribute("href") == "/docs/refused-doc"
    assert "did not start" in page.locator(".nd-foot [role=alert]").inner_text()
    assert page.locator(".nd-foot button").count() == 0          # no Draft it, no Save notes: no retry
    page.locator("#nd-notes").fill("More notes after the refusal.")
    assert len(starts) == 1
    page.reload()
    page.wait_for_selector("#main[data-new-drawn]")
    assert page.locator("#nd-notes").input_value() == "" and page.locator("#nd-title").input_value() == ""


def test_start_like_buttons_look_disabled(page, new_proc):
    """Task 48e: "Start my notes like this" looks disabled when the notes are not empty (aria-disabled) and when the
    document is locked (disabled), on the page and in the full view, whatever its own variant's colours."""
    open_app(page, new_proc, "/new")
    page.wait_for_selector("#main[data-new-drawn]")
    page.fill("#nd-notes", "Some notes already.")
    page.locator("[role=tab]", has_text="Examples").click()
    page.wait_for_selector(".nd-ex-list button")
    look = """(b) => { const cs = getComputedStyle(b), p = document.createElement('i'); document.body.append(p);
      p.style.color = getComputedStyle(document.documentElement).getPropertyValue('--sunken'); const sunken = getComputedStyle(p).color;
      p.style.color = getComputedStyle(document.documentElement).getPropertyValue('--muted'); const muted = getComputedStyle(p).color; p.remove();
      return [cs.backgroundColor === sunken, cs.color === muted, cs.cursor, parseFloat(cs.opacity) < 1]; }"""
    inline = page.locator(".nd-ex-cur button", has_text="Start my notes like this")
    assert inline.get_attribute("aria-disabled") == "true"
    assert inline.evaluate(look) == [True, True, "not-allowed", True]
    page.locator(".nd-ex-cur button", has_text="Full view").click()
    modal = page.locator("[role=dialog] button", has_text="Start my notes like this")
    assert modal.get_attribute("aria-disabled") == "true" and "nd-dark" in modal.get_attribute("class")
    assert modal.evaluate(look) == [True, True, "not-allowed", True]
    modal.hover()
    assert modal.evaluate(look) == [True, True, "not-allowed", True]
    # locked: the real `disabled` (startLikeButton's locked branch) gets the same look
    modal.evaluate("(b) => { b.removeAttribute('aria-disabled'); b.disabled = true; }")
    assert modal.evaluate(look) == [True, True, "not-allowed", True]
    page.keyboard.press("Escape")
    inline = page.locator(".nd-ex-cur button", has_text="Start my notes like this")
    inline.evaluate("(b) => { b.removeAttribute('aria-disabled'); b.disabled = true; }")
    assert inline.evaluate(look) == [True, True, "not-allowed", True]


def test_new_page_think_shows_drain_note(page, new_proc, ws, monkeypatch):
    """A think job queued while the server drains says so, in the Think tab, until it starts."""
    def queued(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"status": "queued", "note": "The server is finishing its work before an "
                                                                   "upgrade. This starts when it is back."}))
    page.route("**/api/new/think/*", lambda r: queued(r) if r.request.method == "GET" else r.continue_())
    open_app(page, new_proc, "/new")
    page.wait_for_selector("#main[data-new-drawn]")
    page.fill("#nd-title", "Green and wrong")
    page.fill("#nd-notes", "Tests passed. The dashboard was wrong.")
    page.locator("[role=tab]", has_text="Think").click()
    page.locator(".nd-helpers button", has_text="Find angles").click()
    note = page.locator(".nd-wait")
    note.wait_for(timeout=30000)
    assert note.inner_text() == "The server is finishing its work before an upgrade. This starts when it is back."


def test_new_page_voice_pick_and_locked_voice(page, new_proc):
    """0.6.2 G: the foot's Voice picker. Its default names whose voice it is (the template's here: this server has no
    account, so no favorite); a picked voice goes with the start; a template that locks its voice shows only that
    voice, disabled, and says why, and the start sends no voice."""
    bodies = []

    def capture(route):
        bodies.append(json.loads(route.request.post_data))
        route.fulfill(status=400, content_type="application/json", body=json.dumps({"error": "stop here"}))
    page.route("**/api/templates/*/start", capture)
    open_app(page, new_proc, "/new")
    page.wait_for_selector("#main[data-new-drawn]")
    page.locator(".nd-tlist [role=option]", has_text="Post").click()
    page.locator(".nd-tlist [role=option]", has_text="Essay").click()
    sel = page.locator("#nd-voice")
    sel.wait_for()
    page.wait_for_function("() => document.querySelectorAll('#nd-voice option').length > 1")
    assert sel.locator("option").first.inner_text() == "House (the template's)"
    sel.select_option("writers/house")
    page.fill("#nd-title", "Voice pick")
    page.fill("#nd-notes", "Notes.")
    page.locator(".nd-foot .nd-link", has_text="Save notes, draft later").click()
    page.wait_for_selector(".nd-foot .nd-err")
    assert bodies[-1]["voice"] == "writers/house"

    def locked(route):
        r = route.fetch()
        data = r.json()
        for t in data["templates"]:
            if t["name"] == "essay":
                t.update(voice="writers/house", voice_locked=True)
        route.fulfill(response=r, body=json.dumps(data))
    page.route("**/api/templates", locked)
    open_app(page, new_proc, "/new")
    page.wait_for_selector("#main[data-new-drawn]")
    page.locator(".nd-tlist [role=option]", has_text="Essay").click()
    page.wait_for_selector(".nd-vlock")
    assert page.locator("#nd-voice").is_disabled()
    assert page.locator("#nd-voice option").count() == 1
    assert "locks its voice" in page.locator(".nd-vlock").inner_text()
    page.locator(".nd-foot .nd-link", has_text="Save notes, draft later").click()
    for _ in range(100):
        if len(bodies) == 2:
            break
        page.wait_for_timeout(50)
    assert len(bodies) == 2 and bodies[-1]["voice"] is None
