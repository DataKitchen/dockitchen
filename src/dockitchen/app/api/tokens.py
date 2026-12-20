# Adapted from DataKitchen's TestGen Enterprise (DataKitchen, Inc.)
"""Personal access tokens in the web app (Step 2.6 M1, Task 20), for the signed-in account (`server/pat.py`):

    GET  /api/tokens                    {tokens: [{id, name, created, expires, last_used, status, revoked_by}],
                                         instance, default_days, max_days, warn_days}
    POST /api/tokens.create             {name, days?} -> 201 {token, summary}: the token's plain text, this once
    POST /api/tokens/{token_id}.revoke  -> {summary}; 404 for a token that is not the account's own

Every write goes through the app's CSRF gate (the page uses fetch with the session's header). The token is in the
create response only: no other route, log line or audit record has it.
"""
from __future__ import annotations

from dockitchen.app.routes import ApiError, Request, route
from dockitchen.server import db, pat


def _account(req: Request):
    if req.account is None:
        raise ApiError(403, "personal access tokens belong to a signed-in server account")
    return req.account


def _who(req: Request) -> str:
    return _account(req).user_id


def _info(req: Request) -> dict:
    return {"instance": req.server.cfg.instance, "default_days": pat.DEFAULT_DAYS, "max_days": pat.MAX_DAYS,
            "warn_days": pat.WARN_DAYS}


@route("GET", "/api/tokens")
def list_tokens(req: Request):
    account = _account(req)
    with db.session() as session:
        return {"tokens": [t.record() for t in pat.list_for(session, account)], **_info(req)}


@route("POST", "/api/tokens.create")
def create_token(req: Request):
    account = _account(req)
    body = req.body or {}
    days = body.get("days", pat.DEFAULT_DAYS)
    try:
        with db.session() as session:
            token, summary = pat.create(session, account, body.get("name"), days, instance=req.server.cfg.instance)
    except pat.PatError as e:
        raise ApiError(400, str(e)) from None
    return 201, {"token": token, "summary": summary.record()}


@route("POST", "/api/tokens/{token_id}.revoke")
def revoke_token(req: Request):
    account = _account(req)
    with db.session() as session:
        summary = pat.revoke(session, account, req.params["token_id"], _who(req))
    if summary is None:
        raise ApiError(404, "no such token, or it is revoked already")
    return {"summary": summary.record()}
