"""The Packs page's API (0.7, P13): add, update and remove content packs, and a person's one-click yes to an agent's
request.

    GET  /api/packs                       {packs: [entry + used_by], requests: [...], can_change}
    GET  /api/packs/updates               {updates: [{name, tag, newest, update, error?}]}   (asks each pack's repo)
    POST /api/packs/preview   {source, ref?, name?}    admin; -> the add preview (files, what it adds, warnings)
    POST /api/packs/add       {source, ref, name, commit}            admin; -> {entry}
    GET  /api/packs/update?name=<pack>[&ref=]          admin; -> {preview} with the diff, or {up_to_date: true}
    POST /api/packs/update    {name, ref, commit}                    admin; -> {entry, used_by}
    POST /api/packs/remove    {name}                                 admin; -> {entry, used_by}
    GET  /api/packs/request?id=<id>                    -> {request, preview}   (pinned to the commit it named)
    POST /api/packs/approve   {id, commit?}                          admin; -> {entry}
    POST /api/packs/decline   {id}                                   admin; -> {request}

Reads and previews run here (a preview fetches into the pack cache, never into the workspace). Every change is a
command (`dockitchen pack add|update|remove|approve|decline --yes`) run as the signed-in account, like every write:
the command records that account as `approved_by` in packs.lock, and the agent that asked, for a request, as
`requested_by`. The commit the person saw is passed along, so a tag that moved since is refused ("look again"). On a
server each change is an audit row (`pack_added`, `pack_updated`, `pack_removed`, `pack_declined`); on a team server
only an admin may change packs. The `packs` watcher sends `packs {pending: <count>}` when the requests change, so the
page (and the prompt on every page) shows a new request at once.
"""
from __future__ import annotations

import logging
import re

from dockitchen.app import bridge, watch
from dockitchen.app.routes import ApiError, Request, route

LOG = logging.getLogger("dockitchen.app.packs")
NAME = re.compile(r"[a-z][a-z0-9-]{0,38}[a-z0-9]")
REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/+-]{0,199}")
SHA = re.compile(r"[0-9a-f]{40}")
RID = re.compile(r"r[0-9]{8}-[0-9]{6}-[0-9a-f]{6}")
SOURCE = re.compile(r"[A-Za-z0-9/~.][^\s\x00-\x1f\x7f]{0,2047}")


def _field(body, key: str, pattern: re.Pattern, required: bool = True) -> str | None:
    v = (body or {}).get(key) if isinstance(body, dict) else None
    if v is None or v == "":
        if required:
            raise ApiError(400, f"{key} is missing")
        return None
    if not isinstance(v, str) or not pattern.fullmatch(v):
        raise ApiError(400, f"{key} is not valid")
    return v


def _can_change(req: Request) -> bool:
    return req.account is None or getattr(req.account, "role", "") == "admin"


def _audit(req: Request, action: str, **fields) -> None:
    """One audit row on a server (none for a call outside a signed-in request); never raises."""
    if req.account is None:
        return
    try:
        from dockitchen.server import audit, db
        with db.session() as s:
            audit.record(s, action, req.account, via="app", **fields)
    except Exception:  # noqa: BLE001 - the change is made and committed; a missing row is logged
        LOG.exception("could not audit %s", action)


def _pack_error(e: Exception) -> ApiError:
    return ApiError(409 if _conflict(str(e)) else 400, str(e))


def _conflict(text: str) -> bool:
    """A change the person didn't see (a tag that moved, a request that changed or went): look again (409)."""
    return any(w in text for w in ("look again", "pinned", "no pending pack request", "no longer"))


def _cli(argv: list[str]) -> dict:
    """Run the change as a command; its error as 409 when the pack or request changed since it was shown, else 400."""
    out = bridge.run_cli(argv, raise_on_error=False)
    if "error" in out:
        raise ApiError(409 if _conflict(str(out["error"])) else 400, str(out["error"]))
    return out


@route("GET", "/api/packs")
def list_packs(req: Request) -> dict:
    from dockitchen import packs
    from dockitchen.packs import pull
    with bridge.reads():
        try:
            have = packs.installed()
        except packs.PackError as e:
            raise ApiError(409, str(e)) from None
        rows = [{"name": e.name, "source": e.source, "tag": e.tag, "commit": e.commit, "approved_by": e.approved_by,
                 "approved_at": e.approved_at, "requested_by": e.requested_by, "used_by": pull.used_by(e.name)}
                for e in have.values()]
        pending = pull.requests(bridge.root())
    return {"packs": rows, "requests": pending, "can_change": _can_change(req)}


@route("GET", "/api/packs/updates")
def updates(req: Request) -> dict:
    from dockitchen import packs
    from dockitchen.packs import pull
    try:
        return {"updates": pull.updates()}
    except packs.PackError as e:
        raise ApiError(409, str(e)) from None


@route("POST", "/api/packs/preview", role="admin")
def preview(req: Request) -> dict:
    from dockitchen import packs
    from dockitchen.packs import pull
    source = _field(req.body, "source", SOURCE)
    ref = _field(req.body, "ref", REF, required=False)
    name = _field(req.body, "name", NAME, required=False)
    try:
        return {"preview": pull.preview_add(source, ref, name).as_dict()}
    except packs.PackError as e:
        raise _pack_error(e) from None


def _entry_fields(entry: dict | None) -> dict:
    e = entry or {}
    return {k: e.get(k) for k in ("name", "source", "tag", "commit", "approved_by", "requested_by") if e.get(k)}


@route("POST", "/api/packs/add", role="admin")
def add(req: Request) -> dict:
    source = _field(req.body, "source", SOURCE)
    ref = _field(req.body, "ref", REF)
    name = _field(req.body, "name", NAME)
    commit = _field(req.body, "commit", SHA)
    out = _cli(["pack", "add", f"--ref={ref}", f"--name={name}", f"--commit={commit}", "--yes", "--",
                          source])
    _audit(req, "pack_added", **_entry_fields(out.get("entry")))
    return {"entry": out.get("entry")}


@route("GET", "/api/packs/update", role="admin")
def update_preview(req: Request) -> dict:
    from dockitchen import packs
    from dockitchen.packs import pull
    name = _field(req.query, "name", NAME)
    ref = _field(req.query, "ref", REF, required=False)
    try:
        p = pull.preview_update(name, ref)
    except packs.PackError as e:
        raise _pack_error(e) from None
    return {"up_to_date": True} if p is None else {"preview": p.as_dict(), "used_by": pull.used_by(name)}


@route("POST", "/api/packs/update", role="admin")
def update(req: Request) -> dict:
    name = _field(req.body, "name", NAME)
    ref = _field(req.body, "ref", REF)
    commit = _field(req.body, "commit", SHA)
    out = _cli(["pack", "update", name, f"--ref={ref}", f"--commit={commit}", "--yes"])
    row = next((r for r in out.get("packs") or [] if r.get("name") == name), {})
    if name not in (out.get("updated") or []):
        raise ApiError(409, f"{name} was not updated; look again")
    _audit(req, "pack_updated", from_tag=row.get("tag"), **_entry_fields(row.get("entry")))
    from dockitchen.packs import pull
    with bridge.reads():
        used = pull.used_by(name)
    return {"entry": row.get("entry"), "used_by": used}


@route("POST", "/api/packs/remove", role="admin")
def remove(req: Request) -> dict:
    name = _field(req.body, "name", NAME)
    out = _cli(["pack", "remove", name, "--yes"])
    _audit(req, "pack_removed", used_by=out.get("used_by") or [], **_entry_fields(out.get("entry")))
    return {"entry": out.get("entry"), "used_by": out.get("used_by") or []}


@route("GET", "/api/packs/request")
def request_preview(req: Request) -> dict:
    from dockitchen import packs
    from dockitchen.packs import pull
    rid = _field(req.query, "id", RID)
    with bridge.reads():
        try:
            rec = pull.get_request(rid, bridge.root())
        except packs.PackError as e:
            raise ApiError(404, str(e)) from None
    try:
        p = pull.request_preview(rec)
    except packs.PackError as e:
        raise _pack_error(e) from None
    return {"request": rec, "preview": p.as_dict() if p is not None else None}


@route("POST", "/api/packs/approve", role="admin")
def approve(req: Request) -> dict:
    rid = _field(req.body, "id", RID)
    commit = _field(req.body, "commit", SHA, required=False)
    out = _cli(["pack", "approve", rid, *([f"--commit={commit}"] if commit else []), "--yes"])
    rec = out.get("request") or {}
    action = {"add": "pack_added", "update": "pack_updated", "remove": "pack_removed"}.get(rec.get("action"))
    if action:
        _audit(req, action, request=rid, agent=rec.get("agent"),
               **{**_entry_fields(out.get("entry")), "requested_by": rec.get("requested_by") or ""})
    return {"entry": out.get("entry"), "request": rec}


@route("POST", "/api/packs/decline", role="admin")
def decline(req: Request) -> dict:
    rid = _field(req.body, "id", RID)
    out = _cli(["pack", "decline", rid])
    rec = out.get("request") or {}
    _audit(req, "pack_declined", request=rid, pack_action=rec.get("action"), name=rec.get("name"),
           source=rec.get("source"), requested_by=rec.get("requested_by"))
    return {"request": rec}


def _scan() -> tuple:
    from dockitchen.packs import pull
    d = pull.requests_dir(bridge.root())
    if not d.is_dir():
        return ()
    return tuple(sorted((f.name, f.stat().st_mtime_ns) for f in d.glob("r*.json")))


def _changed(old, new) -> list[tuple[str, dict]]:
    return [("packs", {"pending": len(new)})]


watch.register("packs", _scan, _changed, every=1.0)
