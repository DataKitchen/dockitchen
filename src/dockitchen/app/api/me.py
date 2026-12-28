"""The signed-in person's own app settings (Task 48d): the Welcome screen.

    POST /api/me/welcome    {dismissed: bool} -> {welcome}; `dismissed` true is "Don't show this again", false shows it
                            again at the next page load. For the signed-in account only.
    GET  /api/me/voice      {voice, voices: [{name, label}], account: bool}: the person's favorite voice (null for
                            none) and the voices to pick from. `account` false: no signed-in account, so no favorite.
    POST /api/me/voice      {voice: "writers/<name>" | null} -> {voice}: set or clear the favorite (0.6.2). A document
                            the person starts without picking a voice is written in it, unless its template locks
                            its voice. A voice that is not in the workspace is a 400.
    GET  /api/me/slack      {slack_id, account, team}: the person's Slack member ID (0.7), null for none.
    POST /api/me/slack      {slack_id: "U012AB3CD" | null} -> {slack_id}: a review request then tags them in Slack.

`GET /api/workspace` carries `welcome` (true: show it), read by `static/pages/welcome.js` when a page loads. Nobody is
welcomed without a signed-in account, nor while an account must change its password (no app page loads then anyway).
The server config's `welcome: false` hides it for everyone (the test servers use it so the modal does not cover every
other browser test's page).
"""
from __future__ import annotations


from sqlalchemy import update

from dockitchen.app import bridge
from dockitchen.app.routes import ApiError, Request, route
from dockitchen.server import db
from dockitchen.server.models import Account


def show_welcome(account: Account | None, cfg=None) -> bool:
    """Whether a page load should open the Welcome screen for `account`. Never when the config says `welcome: false`,
    and never in laptop mode (`laptop: true`): the first-run screens there are the key screen and the first page."""
    if account is None or (cfg is not None and (not cfg.welcome or getattr(cfg, "laptop", False))):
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


def _voices() -> list[dict]:
    from dockitchen.engine import templates_lib as tl
    with bridge.reads():
        return [{"name": ref, "label": v["label"]} for ref, v in sorted(tl.voice_choices().items())]


@route("GET", "/api/me/voice")
def get_voice(req: Request) -> dict:
    return {"voice": (getattr(req.account, "voice", None) or None) if req.account is not None else None,
            "voices": _voices(), "account": req.account is not None}


@route("POST", "/api/me/voice")
def set_voice(req: Request) -> dict:
    if req.account is None:
        raise ApiError(403, "a favorite voice belongs to a signed-in server account")
    if not isinstance(req.body, dict) or "voice" not in req.body:
        raise ApiError(400, "voice is writers/<name>, or null for none")
    voice = req.body["voice"]
    if voice is not None:
        bridge.check("voice", voice)
        if voice not in {v["name"] for v in _voices()}:
            raise ApiError(400, f"There is no voice {voice}.")
    with db.session() as s:
        s.execute(update(Account).where(Account.id == req.account.id).values(voice=voice))
    return {"voice": voice}


def _slack_id(body) -> str | None:
    """A Slack member ID (U012AB3CD) or None to clear it; anything else is a 400."""
    from dockitchen import notify
    if not isinstance(body, dict) or "slack_id" not in body:
        raise ApiError(400, "slack_id is a Slack member ID (like U012AB3CD), or null for none")
    value = body["slack_id"]
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str) or not notify.SLACK_ID.fullmatch(value.strip().upper()):
        raise ApiError(400, "A Slack member ID looks like U012AB3CD: in Slack, open your profile, choose the three dots "
                            "and Copy member ID.")
    return value.strip().upper()


@route("GET", "/api/me/slack")
def get_slack(req: Request) -> dict:
    """{slack_id, account}: the signed-in person's Slack member ID (0.7), so a review request tags them in Slack."""
    cfg = getattr(req.server, "cfg", None)
    return {"slack_id": (getattr(req.account, "slack_id", None) or None) if req.account is not None else None,
            "account": req.account is not None,
            # a team's server shows the field; one person (a laptop, --single-user) has nobody to be tagged by
            "team": not (getattr(cfg, "laptop", False) or getattr(cfg, "single_user", False))}


@route("POST", "/api/me/slack")
def set_slack(req: Request) -> dict:
    if req.account is None:
        raise ApiError(403, "a Slack member ID belongs to a signed-in server account")
    value = _slack_id(req.body)
    with db.session() as s:
        s.execute(update(Account).where(Account.id == req.account.id).values(slack_id=value))
    return {"slack_id": value}
