"""0.6.2: Sign out in the app's top bar. The server had `POST /signout` (audited "signout") and nothing in the app
called it. The top bar shows the signed-in person's name beside Jobs and the theme; its menu has Sign out, which posts
/signout (with the CSRF header every app POST sends) and goes to /signin. The session is over: an API call then gets
401. A laptop-mode server has no sign-in, so no button."""
from __future__ import annotations

import pytest

from .browser import open_app
from .compare import resized
from .test_first_page import laptop_server, open_laptop


@pytest.fixture(scope="module")
def laptop(_chromium):
    srv = laptop_server()
    yield srv
    srv.stop()


def test_sign_out_ends_the_session_and_lands_on_signin(page, proc):
    open_app(page, proc, "/documents")
    page.wait_for_selector("#acctbtn:not([hidden])")
    assert page.inner_text("#acctbtn") == "Pat"
    assert page.get_attribute("#acctbtn", "aria-expanded") == "false"
    page.click("#acctbtn")
    assert page.get_attribute("#acctbtn", "aria-expanded") == "true"
    item = page.locator("#acct .menu button[role=menuitem]", has_text="Sign out")
    item.wait_for()
    with page.expect_response(lambda r: r.url.endswith("/signout") and r.request.method == "POST") as resp:
        item.click()
    assert resp.value.status == 200
    page.wait_for_function("() => location.pathname === '/signin'")
    page.wait_for_selector("input[name=email]")
    status = page.evaluate("() => fetch('/api/workspace', {credentials: 'same-origin'}).then((r) => r.status)")
    assert status == 401


def test_the_top_bar_names_whoever_is_signed_in_and_escape_closes_the_menu(page, proc):
    open_app(page, proc, "/templates")
    page.wait_for_selector("#acctbtn:not([hidden])")
    page.click("#acctbtn")
    page.locator("#acct .menu").wait_for()
    assert "Pat" in page.inner_text("#acct .menu")
    page.keyboard.press("Escape")
    assert page.locator("#acct .menu").count() == 0
    assert page.evaluate("() => document.activeElement.id") == "acctbtn"


def test_no_sign_out_on_a_laptop(page, laptop):
    open_laptop(page, laptop, "/documents")
    page.wait_for_timeout(300)
    assert page.is_hidden("#acct")


@pytest.mark.parametrize("width", [390, 760, 1440])
def test_the_name_never_squeezes_the_theme_button(page, proc, width):
    """The name gives way first on a narrow window: the theme button keeps its 34px square, everything stays on screen."""
    open_app(page, proc, "/documents")
    page.wait_for_selector("#acctbtn:not([hidden])")
    resized(page, width)               # the resize event itself, not a fixed pause (0.7.3: 100 ms was not always enough)
    theme, acct = page.locator("#c-theme").bounding_box(), page.locator("#acctbtn").bounding_box()
    assert theme["width"] == 34 and theme["height"] == 34
    assert acct["x"] >= theme["x"] + theme["width"] and acct["x"] + acct["width"] <= width
