"""A document's views in a browser (Step 2.6, plan B17, Task 48c): the shared header's Notes · Canvas · Read, the
canvas's Notes card (the way back to the notes), and the bar that says the notes changed after the draft, with
Redraft showing its plan in the app's confirm before anything runs. Part 1: the Notes view itself is Task 48c part 2,
so nothing here opens it."""
from __future__ import annotations

import json

import pytest

from .browser import app_server
from .http import request, write_headers
from .test_doc_notes import NOTES, TITLE, _article, _new_drafted
from .test_doc_page import canvas, open_doc
from .workspace import build_app_ws


@pytest.fixture(scope="module")
def vws(tmp_path_factory):
    f = build_app_ws(tmp_path_factory.mktemp("docviews"))
    _article(f)
    for doc in ("viewed", "edited"):
        _new_drafted(f, doc)
    return f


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

