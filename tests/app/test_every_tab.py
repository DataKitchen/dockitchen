"""Every view of the app, one by one (Step 2.5 Task 16): it loads, logs no console error and no uncaught error, asks
nothing of another origin (the `page` fixture fails the test on either), and has no horizontal overflow at 390 px.
Each view is also screenshotted beside the mockup's at 1440, 960 and 390 px into tests/app/_shots/ (git-ignored)
for the whole-app design review."""
from __future__ import annotations

import pytest

from .browser import open_app
from .compare import mockup_page, set_viewport, shot_pair
from .test_doc_page import canvas

VIEWS = ("documents", "templates", "template-page", "settings", "instructions", "doc", "jobs", "publish")
REVIEW_WIDTHS = (1440, 960, 390)

# the mockup's own view for each (its hash route, then what to open)
MOCK = {"documents": "documents", "templates": "templates", "template-page": "templates-answer-page",
        "settings": "settings", "instructions": "instructions", "doc": "doc-release-notes-larder-1-4",
        "jobs": "documents", "publish": "doc-answer-what-larder-checks"}


def _open(page, proc, ws, view: str) -> None:
    """Open `view` in the app and wait until it has drawn."""
    if view in ("documents", "jobs"):
        open_app(page, proc, "/documents")
        page.wait_for_selector("#main tr.row")
        if view == "jobs":
            page.click("#jobsbtn")
            page.wait_for_selector("#jobs:not([hidden]) #joblist > *")
    elif view == "templates":
        open_app(page, proc, "/templates")
        page.wait_for_selector("#main[data-templates-drawn]")
    elif view == "template-page":
        open_app(page, proc, "/templates/post")
        page.wait_for_selector("#main[data-templates-drawn] form.form")
    elif view == "settings":
        open_app(page, proc, "/settings")
        page.wait_for_selector("#main h1")
        page.wait_for_selector("#main .panel")
    elif view == "instructions":
        open_app(page, proc, "/instructions")
        page.wait_for_selector("#main h1")
    elif view in ("doc", "publish"):
        open_app(page, proc, f"/docs/{ws.docs_by_state['draft-ready']}")
        canvas(page)
        page.wait_for_function("() => document.querySelector('#c-status').textContent !== ''")
        if view == "publish":
            page.wait_for_selector("#c-pub:not([hidden])")
            page.click("#c-pub")
            page.wait_for_selector(".pubpanel .pubopt")


def _open_mock(page, view: str, width: int):
    mock = mockup_page(page, MOCK[view], width)
    if view == "jobs":
        mock.click("#jobsbtn")
        mock.wait_for_selector("#jobs:not([hidden])")
    elif view == "publish":
        mock.dispatch_event(".card.k-publish", "click")
        mock.wait_for_selector("#c-insp.open .pubopts")
    elif view == "doc":
        mock.wait_for_selector("#c-insp.open")
    return mock


def _no_overflow(page, view: str) -> None:
    assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth"), f"{view}: the page scrolls sideways"
    assert page.evaluate("() => document.body.scrollWidth <= window.innerWidth"), f"{view}: the body scrolls sideways"
    for sel in ("#jobs:not([hidden])", ".pubpanel"):
        if page.locator(sel).count():
            assert page.evaluate(f"() => {{ const e = document.querySelector('{sel}'); const r = e.getBoundingClientRect();"
                                 f" return e.scrollWidth <= e.clientWidth + 1 && r.right <= window.innerWidth + 1 && r.left >= -1; }}"), \
                f"{view}: {sel} overflows at {page.viewport_size['width']} px"
    cv = page.query_selector("iframe.cv")       # the canvas document: its own page and its open box stay in its frame
    if cv is not None and cv.is_visible():
        f = cv.content_frame()
        assert f.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1"), \
            f"{view}: the canvas scrolls sideways"
        assert f.evaluate("() => { const e = document.querySelector('#insp.open'); if (!e) return true;"
                          " const r = e.getBoundingClientRect(); return r.right <= window.innerWidth + 1 && r.left >= -1"
                          " && e.scrollWidth <= e.clientWidth + 1; }"), f"{view}: the canvas's open box overflows"


@pytest.mark.parametrize("view", VIEWS)
def test_every_tab(page, proc, app_ws, view):
    console: list[str] = []
    page.on("console", lambda m: console.append(m.text) if m.type == "error" else None)
    _open(page, proc, app_ws, view)
    page.wait_for_timeout(300)
    assert page.locator("#main").is_visible() or page.locator("#v-doc").is_visible()
    for width in REVIEW_WIDTHS:
        set_viewport(page, width)
        page.wait_for_function("(w) => window.innerWidth === w", arg=width)
        page.wait_for_timeout(150)
        if width == 390:
            _no_overflow(page, view)
        if view == "publish" and width == 390:      # on a phone the box's text lines up with its title (the mockup's 16 px)
            left = "(s) => document.querySelector(s).getBoundingClientRect().left"
            assert page.evaluate(left, ".pubpanel .what") == page.evaluate(left, ".pubpanel h2"), width
        mock = _open_mock(page, view, width)
        a, m = shot_pair(f"every-{view}", page, mock, width)
        assert a.stat().st_size > 1000 and m.stat().st_size > 1000
        mock.close()
    assert not console, f"{view}: console errors: {console}"
