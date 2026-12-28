"""Human review before publishing (0.7): the web app's routes, over server/human_review.py. Team server only (a laptop
server has one person: 409). Writes are fetch posts with the session's CSRF header, as everywhere.

    GET  /api/docs/{doc}/human-review        {request: {id, to, to_label, reviewer, reviewer_id, asked_by, asked_by_id, due,
                                        note, settings, created_at} | null, state: human_review.state | null,
                                        version, mine: bool (I asked), can_answer: bool (signed in, not the asker),
                                        destinations: [{name, label, requires_acceptance}], team: bool,
                                        default_to: the ask form's destination (the first needing a yes), me}
    POST /api/docs/{doc}/human-review        {reviewer, to, due?, note?, notes?} -> 201 {request}: ask for a review. `notes`
                                        are the publish's "key: value" lines (as the Publish box's), held with the
                                        request so the yes covers them.
    POST /api/docs/{doc}/human-review/{comment}.accept    {version, publish?: bool} -> {step, publish?: {job, ...}}
    POST /api/docs/{doc}/human-review/{comment}.changes   {version, note} -> {step, change_comment}
    POST /api/docs/{doc}/human-review/{comment}.cancel    -> {comment}        (the asker only)
    POST /api/docs/{doc}/human-review/{comment}.move      {reviewer} -> {comment}   (the asker only)
    GET  /api/reviews/waiting           {for_you: [...], asked_by_you: [...], count}: the Documents page's list
    GET  /api/reviewers                 {people: [{id, name}]}: who can be asked (every active account but me)

`version` is the document's `main` step the reviewer read: a document that moved on since is a 409 ("read it again").
Accept and publish publishes to the request's destination with the request's settings and `draft: false`, as the
reviewer (a person in the app), right after the yes.
"""
from __future__ import annotations

from dockitchen.app import bridge, events
from dockitchen.app.routes import ApiError, Request, route
from dockitchen.server import human_review as srv


def _who(req: Request):
    requester = bridge.current_requester.get()
    if requester is None or req.account is None:
        raise ApiError(403, "a review belongs to a person signed in to this server")
    return requester


def _call(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except srv.ReviewError as e:
        raise ApiError(e.status, e.message) from None


def _doc(req: Request) -> str:
    doc = bridge.check("doc", req.params["doc"])
    from dockitchen.engine.config import doc_paths
    if not (doc_paths(doc).root / "recipe" / "seed.md").is_file():
        raise ApiError(404, f"no document {doc}")
    return doc


def _destinations() -> list[dict]:
    from dockitchen import human_review
    from dockitchen.engine import templates_lib as tl
    out = []
    for name in tl.list_destinations():
        try:
            out.append({"name": name, "label": human_review.label(name),
                        "requires_acceptance": human_review.requires_acceptance(name)})
        except Exception:  # noqa: BLE001 - a destination file that does not read is left out here
            continue
    return out


def _row(c) -> dict:
    from dockitchen import human_review
    r = c.review or {}
    return {"id": c.id, "to": r.get("to"), "to_label": human_review.label(str(r.get("to") or "")),
            "reviewer": human_review.reviewer_name(c), "reviewer_id": (c.assignees or [None])[0],
            "asked_by": human_review.asker_name(c), "asked_by_id": c.author, "due": c.due, "note": c.body,
            "settings": r.get("settings") or {}, "created_at": c.created_at}


@route("GET", "/api/docs/{doc}/human-review")
def get_review(req: Request) -> dict:
    doc = _doc(req)
    from dockitchen import human_review
    from dockitchen.engine import heads
    team = srv.team(req.server.cfg)
    requester = bridge.current_requester.get()
    with bridge.reads():
        c = human_review.open_request(doc) if team else None
        out = {"request": _row(c) if c is not None else None, "state": human_review.state(doc) if team else None,
               "version": heads.main(doc), "destinations": _destinations(), "team": team,
               "default_to": human_review.needed_target(doc) if team else None}
    me = requester.user_id if requester is not None else None
    out["me"] = me
    out["mine"] = bool(c is not None and me and c.author == me)
    out["can_answer"] = bool(c is not None and me and c.author != me and req.account is not None)
    return out


@route("POST", "/api/docs/{doc}/human-review")
def ask(req: Request):
    doc = _doc(req)
    requester = _who(req)
    body = req.body or {}
    reviewer = body.get("reviewer")
    to = bridge.check("target", body.get("to"))
    due = body.get("due") or None
    if due is not None and not (isinstance(due, str) and len(due) == 10):
        raise ApiError(400, "due is a date, YYYY-MM-DD")
    note = body.get("note")
    if note is not None and not isinstance(note, str):
        raise ApiError(400, "note must be text")
    from dockitchen.app.api.publish import parse_notes
    settings = parse_notes(body.get("notes"))
    with req.server.sessionmaker() as session:
        c = _call(srv.ask, req.server.cfg, bridge.root(), session, requester, req.account, doc, reviewer, to,
                  due=due, note=note, settings=settings)
        session.commit()
    events.publish("doc", doc=doc)
    return 201, {"request": c}


def _answer(req: Request, what: str) -> dict:
    doc = _doc(req)
    requester = _who(req)
    cid = bridge.check("comment", req.params["comment"])
    body = req.body or {}
    version = bridge.check("version", body.get("version"))
    from dockitchen import comments
    with bridge.reads():
        try:
            c = comments.get(doc, cid).to_dict()
        except Exception:  # noqa: BLE001
            raise ApiError(404, f"no review request {cid} on {doc}") from None
    with req.server.sessionmaker() as session:
        out = _call(srv.answer, req.server.cfg, bridge.root(), session, requester, req.account, doc, cid, what,
                    version, body.get("note"), request=c)
        session.commit()
        if what == "accept" and body.get("publish") is True:
            out["publish"] = _publish(req, session, doc, c, requester)
            session.commit()
    events.publish("doc", doc=doc)
    return out


def _publish(req: Request, session, doc: str, c: dict, requester) -> dict:
    """Accept and publish: the request's destination and settings, `draft: false`, as the reviewer in the app."""
    from dockitchen.server import publish as serve_publish
    executor = getattr(req.server, "executor", None)
    if executor is None:
        raise ApiError(409, "accepted; this server cannot start the publish here: publish from the Publish box")
    review = c.get("review") or {}
    settings = {**(review.get("settings") or {}), "draft": "false"}
    out = serve_publish.publish_now(session, executor, doc, None, str(review.get("to")), requester,
                                    settings=settings, person=True)
    events.publish("jobs")
    return out


@route("POST", "/api/docs/{doc}/human-review/{comment}.accept")
def accept(req: Request) -> dict:
    return _answer(req, "accept")


@route("POST", "/api/docs/{doc}/human-review/{comment}.changes")
def changes(req: Request) -> dict:
    return _answer(req, "changes")


@route("POST", "/api/docs/{doc}/human-review/{comment}.cancel")
def cancel(req: Request) -> dict:
    doc = _doc(req)
    requester = _who(req)
    cid = bridge.check("comment", req.params["comment"])
    with req.server.sessionmaker() as session:
        out = _call(srv.cancel, req.server.cfg, bridge.root(), session, requester, req.account, doc, cid)
        session.commit()
    events.publish("doc", doc=doc)
    return out


@route("POST", "/api/docs/{doc}/human-review/{comment}.move")
def move(req: Request) -> dict:
    doc = _doc(req)
    requester = _who(req)
    cid = bridge.check("comment", req.params["comment"])
    with req.server.sessionmaker() as session:
        out = _call(srv.move, req.server.cfg, bridge.root(), session, requester, req.account, doc, cid,
                    (req.body or {}).get("reviewer"))
        session.commit()
    events.publish("doc", doc=doc)
    return out


@route("GET", "/api/reviews/waiting")
def waiting(req: Request) -> dict:
    requester = bridge.current_requester.get()
    if requester is None or not srv.team(req.server.cfg):
        return {"for_you": [], "asked_by_you": [], "count": 0}
    out = srv.waiting(requester.user_id)
    return {**out, "count": len(out["for_you"])}


@route("GET", "/api/reviewers")
def reviewers(req: Request) -> dict:
    if req.account is None or not srv.team(req.server.cfg):
        return {"people": []}
    with req.server.sessionmaker() as session:
        return {"people": [{"id": p.id, "name": p.name} for p in srv.people(session, req.account.user_id)]}
