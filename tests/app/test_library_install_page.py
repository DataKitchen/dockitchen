"""The Library's "Get the DocKitchen app" section in a real Chromium (0.2.2), served the way claude.ai serves the page:
over HTTP beside its data.json, with a stub `window.claude`. Closed at first; opened, it shows the three ways to work
and the install line with this package's version, fits a 390px phone without sideways scrolling and asks for nothing
(the `page` fixture fails on any request to another origin; the page's web fonts are answered here, offline).

Set DK_LIBRARY_SHOTS=<folder> to also save the section at 390 and 1440, light and dark."""
from __future__ import annotations

import functools
import http.server
import os
import threading
from pathlib import Path

import pytest

import dockitchen
from dockitchen import library

STUB = """
(() => {
  const coll = () => ({ add: async () => ({ id: 'r1' }), doc: () => ({ set: async () => {}, update: async () => {},
    delete: async () => {}, onSnapshot: (cb) => { setTimeout(() => cb({ exists: false, data: () => null }), 0); return () => {}; } }),
    onSnapshot: (cb) => { setTimeout(() => cb({ docs: [] }), 0); return () => {}; } });
  const user = { id: async () => 'u-pat', profiles: async () => ({}) };
  window.claude = { use: async (name) => ({ db: { collection: coll }, user, comments: {} })[name] || null };
})();
"""
INSTALL = f"uv tool install --force git+https://github.com/DataKitchen/dockitchen@v{dockitchen.__version__}"


@pytest.fixture
def served(tmp_workspace):
    tmp_workspace()
    library.build()
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(library.OUT))
    handler.log_message = lambda *a, **k: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _open(page, url: str, width: int, scheme: str = "light"):
    page.set_viewport_size({"width": width, "height": 900})
    page.emulate_media(color_scheme=scheme)
    page.dk_allowed.add(url)
    page.route("https://fonts.googleapis.com/**", lambda r: r.fulfill(body="", content_type="text/css"))
    page.add_init_script(STUB)
    page.goto(f"{url}/index.html")
    page.wait_for_selector("#getapp > summary")


@pytest.mark.parametrize("width", [390, 1440])
def test_section_opens_and_fits(page, served, width):
    _open(page, served, width)
    toggle = "getComputedStyle(document.querySelector('.ga-toggle'), '::after').content"
    assert page.evaluate("document.getElementById('getapp').open") is False
    assert not page.is_visible("#ga-install-line")
    assert page.evaluate(toggle) == '"Show"'
    page.click("#getapp > summary")
    assert page.is_visible("#ga-install-line")
    assert page.evaluate(toggle) == '"Hide"'
    assert page.inner_text("#ga-install-line") == INSTALL
    assert page.locator(".ga-ways h3").all_inner_texts() == ["The web Library", "The installed app", "Claude Code"]
    tops = [b["y"] for b in (h.bounding_box() for h in page.locator(".ga-ways h3").all())]
    assert (len(set(tops)) == 1) == (width == 1440)      # side by side on a desktop, stacked on a phone
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.mark.parametrize("width", [390, 600, 759, 760, 1440])
def test_instructions_panel_stays_on_screen(page, served, width):
    """The open Instructions panel lies inside the viewport, 8 to 12px or more from each side (2026-12-14: at 390 it ran
    off the left edge)."""
    _open(page, served, width)
    page.click("#howto > summary")
    page.click("#hw-t-setup")
    box = page.locator("#howto .hpanel").bounding_box()
    assert box["x"] >= 8 and box["x"] + box["width"] <= width - 8, (width, box)
    if width < 760:
        assert box["x"] <= 12 and box["x"] + box["width"] >= width - 12, (width, box)


def test_footer_without_documents(page, served):
    """An empty Library has no build date: the footer says no "Invalid Date" and names no "Writer" (2026-12-14)."""
    _open(page, served, 1440)
    page.wait_for_function("() => document.getElementById('foot').textContent.length > 0")
    foot = page.inner_text("#foot")
    assert foot == "The list is rebuilt when a document changes and shows here once it is republished."


def test_footer_with_a_date(page, served):
    data = library.OUT / "data.json"
    import json
    d = json.loads(data.read_text())
    d["built"] = "2026-12-13T10:00+00:00"
    data.write_text(json.dumps(d))
    _open(page, served, 1440)
    page.wait_for_function("() => document.getElementById('foot').textContent.length > 0")
    foot = page.inner_text("#foot")
    assert foot.startswith("Newest change ") and "2026" in foot and "Invalid" not in foot and "Writer" not in foot


def test_screenshots(page, served):
    out = os.environ.get("DK_LIBRARY_SHOTS")
    if not out:
        pytest.skip("set DK_LIBRARY_SHOTS=<folder> to save the screenshots")
    Path(out).mkdir(parents=True, exist_ok=True)
    for scheme in ("light", "dark"):
        for width in (390, 1440):
            _open(page, served, width, scheme)
            page.click("#getapp > summary")
            page.locator("#getapp").screenshot(path=str(Path(out) / f"library-install-{width}-{scheme}.png"))
            page.screenshot(path=str(Path(out) / f"library-top-{width}-{scheme}-open.png"))
            page.click("#getapp > summary")
            page.screenshot(path=str(Path(out) / f"library-top-{width}-{scheme}-closed.png"))
            page.click("#howto > summary")
            page.click("#hw-t-setup")
            page.locator("#howto .hpanel").screenshot(path=str(Path(out) / f"instructions-setup-{width}-{scheme}.png"))
            page.keyboard.press("Escape")
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.screenshot(path=str(Path(out) / f"library-footer-{width}-{scheme}.png"))
