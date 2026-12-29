"""Step 2.6 M4, Task 48d: the Welcome screen in the browser. A modal over whatever page a person lands on until they
tick "Don't show this again" and close it (stored for their account, so every browser and device agrees); Close, the
x and Escape close it for now; "Start my first document" goes to /new; Instructions can open it again.

These tests run their own server with `welcome: true` (the test servers are configured `welcome: false` everywhere
else) on a workspace of their own; each starts with the owner's welcome on."""
from __future__ import annotations

import pytest

from .browser import app_server, open_app, wait_for_async
from .compare import SHOTS, set_viewport
from .http import get, post
from .test_settings_page import make_ws

DLG = "#dk-welcome"
OPEN = DLG + "[open]"
# set by welcome.js once the page load's check is done: "shown" or "off"
CHECKED = "() => !!document.documentElement.dataset.dkWelcome"
FOCUS_INSIDE = "() => !!document.activeElement && !!document.activeElement.closest('#dk-welcome')"
HEADING = "Welcome to DocKitchen"
TAGLINE = "Repeatable content, made by your team with AI."
LEAD = ("DocKitchen helps you write documents that get better with every pass. You bring the idea. It drafts from a "
        "template, has a panel of reviewers read it, and makes a new version from the points worth taking. Every step "
        "is saved, so you can go back, change your notes and redraft without losing anything.")
STEPS = [
    "Pick a template. It sets the voice, the shape, the reviewers and where the piece gets published. For more templates "
    "and reviewers, open Settings, then Browse packs.",
    "Write your notes. A working title and whatever you know: the point, the reader, links, a rough outline. Think "
    "and Examples help if you're stuck.",
    "Draft it. With reviewers on, DocKitchen drafts it, has the reviewers read it and applies the points worth taking, "
    "so you get a reviewed first version. You see how many model calls it will make before anything runs.",
    "Steer it on the canvas: comment on a paragraph, switch which review points are applied, edit by hand, or try "
    "another version.",
    "See what changed in each step, and take back any change you don't want.",
    "Ask and publish. On a team server, ask a teammate to review it first. Then publish to the template's destination: a "
    "page, WordPress, or Ghost with its plugin.",
]
WAYS = "Two ways in. Here in the web app, or from Claude Code once you add the DocKitchen MCP server (see Instructions)."


@pytest.fixture(scope="module")
def wproc(_chromium, tmp_path_factory):
    fx = make_ws(tmp_path_factory.mktemp("welcome"), remote=False)
    p = app_server(fx.root, fx.env, welcome=True)
    yield p
    p.stop()


@pytest.fixture
def proc(wproc):
    """The welcome server with the owner's welcome on again."""
    assert post(wproc, "/api/me/welcome", {"dismissed": False}).status == 200
    return wproc


def welcome(proc) -> bool:
    return get(proc, "/api/workspace").json()["welcome"]


def load(page, proc, path="/documents"):
    open_app(page, proc, path)
    page.wait_for_function(CHECKED)
    return page.evaluate("() => document.documentElement.dataset.dkWelcome")


def reload(page):
    page.reload()
    page.wait_for_selector("html[data-dk-ready]")
    page.wait_for_function(CHECKED)
    return page.evaluate("() => document.documentElement.dataset.dkWelcome")


def closed(page) -> None:
    page.wait_for_function("() => !document.querySelector('#dk-welcome[open]')")


def test_welcome_shown_on_first_sign_in(page, proc):
    assert welcome(proc) is True
    assert load(page, proc) == "shown"
    dlg = page.locator(OPEN)
    assert dlg.get_attribute("role") == "dialog" and dlg.get_attribute("aria-modal") == "true"
    labelled = dlg.get_attribute("aria-labelledby")
    assert page.locator(f"#{labelled}").inner_text() == HEADING
    assert page.evaluate(FOCUS_INSIDE)
    assert page.evaluate("() => document.activeElement.id") == "dk-welcome-start"
    tag = dlg.locator(".wtag")
    assert tag.inner_text() == TAGLINE
    assert page.evaluate("() => document.querySelector('#dk-welcome-h').nextElementSibling.classList.contains('wtag')")
    size = "(s) => parseFloat(getComputedStyle(document.querySelector(s)).fontSize)"
    assert page.evaluate(size, "#dk-welcome .wtag") > page.evaluate(size, "#dk-welcome .wlead")
    text = " ".join(dlg.inner_text().split())
    for words in [LEAD, "How it works", *STEPS, WAYS, "Start my first document", "Close", "Don't show this again"]:
        assert " ".join(words.split()) in text, words
    assert dlg.locator("ol > li").count() == 6
    assert not page.is_checked("#dk-welcome-off")
    for _ in range(12):                                    # Tab and Shift+Tab never leave it
        page.keyboard.press("Tab")
        assert page.evaluate(FOCUS_INSIDE)
    for _ in range(12):
        page.keyboard.press("Shift+Tab")
        assert page.evaluate(FOCUS_INSIDE)
    page.screenshot(path=str(SHOTS / "welcome-1440.png"))
    set_viewport(page, 390)
    box = dlg.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 390, box
    assert page.evaluate("() => document.querySelector('#dk-welcome').scrollWidth <= "
                         "document.querySelector('#dk-welcome').clientWidth")
    page.screenshot(path=str(SHOTS / "welcome-390.png"))
    assert page.evaluate("() => [...document.scripts].every(s => s.src || s.nonce)")      # no unsigned inline script


def test_tagline_is_the_package_description():
    """The welcome's tagline is the repo's own: pyproject.toml's description after "DocKitchen: "."""
    import tomllib
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    desc = tomllib.loads((root / "pyproject.toml").read_text())["project"]["description"]
    assert desc == "DocKitchen: " + TAGLINE
    js = (root / "src" / "dockitchen" / "app" / "static" / "pages" / "welcome.js").read_text()
    assert f"'{TAGLINE}'" in js


def test_welcome_close_without_tick_shows_again(page, proc):
    load(page, proc)
    page.focus("body")
    page.keyboard.press("Escape")
    closed(page)
    assert reload(page) == "shown"
    page.click("#dk-welcome-x")
    closed(page)
    assert reload(page) == "shown"
    page.click("#dk-welcome-close")
    closed(page)
    assert welcome(proc) is True
    assert reload(page) == "shown"


def test_welcome_focus_returns_afterwards(page, proc):
    assert load(page, proc, "/instructions") == "shown"
    page.click("#dk-welcome-close")
    closed(page)
    link = page.locator(".welcome-again")
    link.focus()
    link.press("Enter")
    page.wait_for_selector(OPEN)
    page.keyboard.press("Escape")
    closed(page)
    assert page.evaluate("() => document.activeElement.classList.contains('welcome-again')")


def test_welcome_dismissed_stays_off(page, proc, _chromium):
    load(page, proc)
    page.check("#dk-welcome-off")
    page.click("#dk-welcome-close")
    closed(page)
    wait_for_async(page, "() => fetch('/api/workspace').then(r => r.json()).then(w => !w.welcome)")
    assert welcome(proc) is False
    assert reload(page) == "off" and page.locator(DLG + "[open]").count() == 0
    other = _chromium.new_context(viewport={"width": 1440, "height": 800})       # another browser: signs in afresh
    try:
        p2 = other.new_page()
        p2.dk_allowed = set()
        p2.dk_blocked = []
        assert load(p2, proc, "/templates") == "off"
        assert p2.locator(OPEN).count() == 0
    finally:
        other.close()


def test_welcome_start_goes_to_new(page, proc):
    load(page, proc, "/templates")
    page.click("#dk-welcome-start")
    closed(page)
    page.wait_for_function("() => location.pathname === '/new'")
    assert welcome(proc) is True                           # not ticked: it shows again next time
    load(page, proc)
    page.check("#dk-welcome-off")
    page.click("#dk-welcome-start")
    page.wait_for_function("() => location.pathname === '/new'")
    wait_for_async(page, "() => fetch('/api/workspace').then(r => r.json()).then(w => !w.welcome)")


def test_instructions_can_reopen_welcome(page, proc):
    assert post(proc, "/api/me/welcome", {"dismissed": True}).status == 200
    assert load(page, proc, "/instructions") == "off"
    page.wait_for_selector(".iguide section#new")
    link = page.locator("section#new .welcome-again")
    assert link.inner_text() == "Show the welcome again"
    link.click()
    page.wait_for_selector(OPEN)
    assert page.is_checked("#dk-welcome-off")             # it is off, and closing keeps it off
    page.click("#dk-welcome-close")
    closed(page)
    assert welcome(proc) is False
    link.click()
    page.wait_for_selector(OPEN)
    page.uncheck("#dk-welcome-off")                        # unticked: it shows again at the next load
    page.keyboard.press("Escape")
    closed(page)
    wait_for_async(page, "() => fetch('/api/workspace').then(r => r.json()).then(w => w.welcome)")
    assert reload(page) == "shown"
