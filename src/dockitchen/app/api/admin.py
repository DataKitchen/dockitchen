"""The admin pages' API (Task 30), `server/admin_ops.py` over HTTP. Every route is `role="admin"`: the server checks
the role in one dependency, before the handler runs or the body is read, and a refusal is a 403 with a `denied` audit
row (B16 ruling 13). Writes are fetch posts with the session's CSRF header, as everywhere (B5).

    GET  /api/admin/accounts?state=                     {accounts: [AccountRow]}
    POST /api/admin/accounts.create                     {email, name, password, user_id?} -> 201 {account}
    POST /api/admin/accounts/{account}.approve          {user_id?} -> {account}
    POST /api/admin/accounts/{account}.decline          -> {ok}
    POST /api/admin/accounts/{account}.disable          -> {account}
    POST /api/admin/accounts/{account}.enable           -> {account}
    POST /api/admin/accounts/{account}.delete           -> {ok}
    POST /api/admin/accounts/{account}.reset-password   -> {password, account}: the temporary password, this once
    POST /api/admin/accounts/{account}.reset-totp       -> {account}
    POST /api/admin/accounts/{account}.role             {role} -> {account}
    POST /api/admin/accounts/{account}.revoke-tokens    -> {revoked, account}
    POST /api/admin/accounts/{account}.slack            {slack_id: "U012AB3CD" | null} -> {slack_id}: set or clear a
                                                        person's Slack member ID for them (0.7, human review)
    GET  /api/admin/audit?action=&user=&before=&limit=  {rows}: newest first, at most 200
    POST /api/admin/ci.run                              -> {status, ...}: the ci action (`server/ci_action.py`)

`AdminError` is 409 with its message (the last admin, acting on oneself, a request in the wrong state); any other
ValueError is 400; an unknown account 404.
"""
from __future__ import annotations

from dockitchen.app.routes import ApiError, Request, route
from dockitchen.server import admin_ops, db
from dockitchen.server.models import Account

ADMIN = "admin"


def _actor(req: Request) -> Account:
    if req.account is None:
        raise ApiError(403, "the admin pages belong to a signed-in server account")
    return req.account


def _run(fn):
    """`fn(session)` with admin_ops' refusals as API errors."""
    try:
        with db.session() as s:
            return fn(s)
    except admin_ops.AdminError as e:
        raise ApiError(409, str(e)) from None
    except admin_ops.NotFound as e:
        raise ApiError(404, str(e)) from None
    except admin_ops.NotAdmin as e:
        raise ApiError(403, str(e)) from None
    except ValueError as e:
        raise ApiError(400, str(e)) from None


def _account(s, account_id) -> dict:
    acct = s.get(Account, account_id, populate_existing=True)
    return admin_ops.account_row(s, acct).record() if acct is not None else None


def _text(body: dict, name: str) -> str | None:
    value = body.get(name)
    if value is not None and not isinstance(value, str):
        raise ApiError(400, f"{name} must be text")
    return value


@route("GET", "/api/admin/accounts", role=ADMIN)
def list_accounts(req: Request):
    _actor(req)
    state = req.query.get("state") or None
    return _run(lambda s: {"accounts": [r.record() for r in admin_ops.list_accounts(s, state=state)]})


@route("POST", "/api/admin/accounts.create", role=ADMIN)
def create_account(req: Request):
    actor = _actor(req)
    body = req.body or {}
    email, name, password = _text(body, "email"), _text(body, "name"), _text(body, "password")
    user_id = _text(body, "user_id") or None
    if not email or not password:
        raise ApiError(400, "send email, name and password")

    def go(s):
        acct = admin_ops.add_password_account(s, actor, req.server.cfg, email, name or "", password, user_id)
        return 201, {"account": _account(s, acct.id)}
    return _run(go)


def _op(req: Request, fn, *args, answer=None):
    actor = _actor(req)
    account_id = req.params["account"]

    def go(s):
        out = fn(s, actor, account_id, *args)
        result = answer(out) if answer is not None else {}
        row = _account(s, admin_ops._uuid(account_id))
        return {**result, **({"account": row} if row is not None else {"ok": True})}
    return _run(go)


@route("POST", "/api/admin/accounts/{account}.approve", role=ADMIN)
def approve(req: Request):
    return _op(req, admin_ops.approve, _text(req.body or {}, "user_id") or None)


@route("POST", "/api/admin/accounts/{account}.decline", role=ADMIN)
def decline(req: Request):
    return _op(req, admin_ops.decline)


@route("POST", "/api/admin/accounts/{account}.disable", role=ADMIN)
def disable(req: Request):
    return _op(req, admin_ops.disable)


@route("POST", "/api/admin/accounts/{account}.enable", role=ADMIN)
def enable(req: Request):
    return _op(req, admin_ops.enable)


@route("POST", "/api/admin/accounts/{account}.delete", role=ADMIN)
def delete(req: Request):
    return _op(req, admin_ops.delete)


@route("POST", "/api/admin/accounts/{account}.reset-password", role=ADMIN)
def reset_password(req: Request):
    return _op(req, admin_ops.reset_password, answer=lambda temp: {"password": temp})


@route("POST", "/api/admin/accounts/{account}.reset-totp", role=ADMIN)
def reset_totp(req: Request):
    return _op(req, admin_ops.reset_totp)


@route("POST", "/api/admin/accounts/{account}.role", role=ADMIN)
def set_role(req: Request):
    role = _text(req.body or {}, "role")
    if role is None:
        raise ApiError(400, "send role: user or admin")
    return _op(req, admin_ops.set_role, role)


@route("POST", "/api/admin/accounts/{account}.revoke-tokens", role=ADMIN)
def revoke_tokens(req: Request):
    return _op(req, admin_ops.revoke_tokens, answer=lambda n: {"revoked": n})


def _int(value: str | None, name: str) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except ValueError:
        raise ApiError(400, f"{name} must be a number") from None


@route("GET", "/api/admin/audit", role=ADMIN)
def audit_log(req: Request):
    _actor(req)
    q = req.query
    limit = _int(q.get("limit"), "limit") or 50
    before = _int(q.get("before"), "before")
    return _run(lambda s: {"rows": admin_ops.audit_rows(s, action=q.get("action") or None, user=q.get("user") or None,
                                                        before=before, limit=limit)})


@route("POST", "/api/admin/ci.run", role=ADMIN)
def ci_run(req: Request):
    """Start the ci action now: regenerate the documents made from files that changed since the last run, on a
    `dockitchen-ci/` branch (and a pull request, when the server has DOCKITCHEN_CI_GH_TOKEN). The first run only notes
    where the workspace is."""
    from dockitchen.app import bridge
    from dockitchen.server import ci_action
    from dockitchen.server.busy import Busy
    from dockitchen.server.web import requester_for
    actor = _actor(req)
    served = bridge.executor()
    if served is None:
        raise ApiError(409, "ci runs on a server")
    try:
        return ci_action.start(served[0], req.server.cfg, requester_for(actor))
    except Busy as e:
        raise ApiError(409, e.result["line"], **{k: v for k, v in e.result.items() if k != "line"}) from None
    except ci_action.CiRefused as e:
        raise ApiError(409, str(e)) from None


@route("POST", "/api/admin/accounts/{account}.slack", role=ADMIN)
def set_slack(req: Request) -> dict:
    from sqlalchemy import update
    from dockitchen.app.api.me import _slack_id
    from dockitchen.server import audit
    value = _slack_id(req.body)
    actor = _actor(req)

    def go(s):
        acct = s.get(Account, req.params["account"])
        if acct is None:
            raise admin_ops.NotFound("no such account")
        s.execute(update(Account).where(Account.id == acct.id).values(slack_id=value))
        s.commit()
        audit.record(s, "account_slack_set", actor, target=acct.user_id, slack_id=value)
        return {"slack_id": value}
    return _run(go)
