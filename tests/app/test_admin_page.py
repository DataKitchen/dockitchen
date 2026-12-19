"""Step 2.6 M2, Task 30: the `/admin` page in a real Chromium, on a `served` server. The header links it only for an
admin (`<meta name="dk-role">`); a user sees no link, and the page shows a user no account data (the API refuses)."""
from __future__ import annotations

import pytest

from dockitchen import portable
from dockitchen.server import accounts
from server.conftest import _served_ws, served  # noqa: F401 - fixtures
from server.harness import OWNER_EMAIL, OWNER_PASSWORD

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

USER = "una@example.org"
USER_PW = "a long user passphrase"


def _sign_in(page, url, email, password):
    page.goto(url + "/signin")
    page.fill("input[name=email]", email)
    page.fill("input[name=password]", password)
    page.click("#dk-signin button[type=submit]")
    page.wait_for_function("() => location.pathname !== '/signin'")


def test_admin_page_only_for_admins(page, served):  # noqa: F811 - the fixture imported above
    srv = served()
    with srv["app"].state.sessionmaker() as d:
        accounts.create(d, USER, "Una", "password", "user", password=USER_PW, approved_by="owner")
    page.dk_allowed.add(srv["url"])

    _sign_in(page, srv["url"], OWNER_EMAIL, OWNER_PASSWORD)
    page.goto(srv["url"] + "/documents")
    page.wait_for_selector("html[data-dk-ready]")
    page.wait_for_selector("#navtabs a[href='/admin']")
    page.click("#navtabs a[href='/admin']")
    page.wait_for_selector(f".adm-table td:text('{USER}')")
    assert page.query_selector(f".adm-table td:text('{OWNER_EMAIL}')") is not None

    page.context.clear_cookies()
    _sign_in(page, srv["url"], USER, USER_PW)
    page.goto(srv["url"] + "/documents")
    page.wait_for_selector("html[data-dk-ready]")
    assert page.query_selector("#navtabs a[href='/admin']") is None
    page.goto(srv["url"] + "/admin")
    page.wait_for_selector("html[data-dk-ready]")
    page.wait_for_selector(".adm-denied")
    assert OWNER_EMAIL not in page.content()
    assert page.query_selector(".adm-table") is None
