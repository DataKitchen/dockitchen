"""The signed-in person's own app settings (Task 48d): the Welcome screen.

    POST /api/me/welcome    {dismissed: bool} -> {welcome}; `dismissed` true is "Don't show this again", false shows it
                            again at the next page load. For the signed-in account only.

`GET /api/workspace` carries `welcome` (true: show it), read by `static/pages/welcome.js` when a page loads. Nobody is
welcomed without a signed-in account, nor while an account must change its password (no app page loads then anyway).
DOCKITCHEN_TEST_NO_WELCOME=1 is test only, never set in production: the test suite sets it so the modal does not cover
every other browser test's page.
"""
from __future__ import annotations

import os

from sqlalchemy import update

from dockitchen.app.routes import ApiError, Request, route
from dockitchen.server import db
from dockitchen.server.models import Account


def show_welcome(account: Account | None, laptop: bool = False) -> bool:
    """Whether a page load should open the Welcome screen for `account`. Never in laptop mode (`laptop: true`): the
    first-run screens there are the key screen and the first page."""
    if account is None or laptop or os.environ.get("DOCKITCHEN_TEST_NO_WELCOME") == "1":
        return False
    return not account.welcome_dismissed and not account.must_change_password


@route("POST", "/api/me/welcome")
def set_welcome(req: Request) -> dict:
    if req.account is None:
        raise ApiError(403, "the welcome belongs to a signed-in server account")
    dismissed = (req.body or {}).get("dismissed")
    if not isinstance(dismissed, bool):
        raise ApiError(400, "dismissed is true or false")
    with db.session() as s:
        s.execute(update(Account).where(Account.id == req.account.id).values(welcome_dismissed=dismissed))
    return {"welcome": not dismissed}
