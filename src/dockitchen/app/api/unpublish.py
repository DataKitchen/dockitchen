"""The Documents table's Unpublish (0.5.2).

    POST /api/docs/{doc}/unpublish   {target, head?}
         Take the document off destination `target` (one of the row's `unpublish` choices, `/api/documents`): on
         `dockitchen serve` an `unpublish` job at once for the signed-in account, with an `unpublish` audit row
         (`server/publish.unpublish_now`); with no server set, a background job running the same command. A destination
         that cannot unpublish, or that the document is not published to, is a 409 that runs nothing.

Anyone who may publish may unpublish. The page leaves the site and its file is kept (`unpublish.py`).
"""
from __future__ import annotations

from dockitchen.app import bridge, events
from dockitchen.app.routes import ApiError, Request, route


@route("POST", "/api/docs/{doc}/unpublish")
def unpublish(req: Request) -> dict:
    from dockitchen import unpublish as unpub
    from dockitchen.engine.config import doc_paths
    doc = bridge.check("doc", req.params["doc"])
    body = req.body or {}
    target = bridge.check("target", body.get("target"))
    head = bridge.check("version", body["head"]) if body.get("head") else None
    with bridge.reads():
        if not (doc_paths(doc).root / "recipe" / "seed.md").is_file():
            raise ApiError(404, f"no document {doc}")
        offered = [c for c in unpub.choices(doc) if c["target"] == target and (not head or c["head"] == head)]
    if not offered:
        raise ApiError(409, f"{doc} cannot be unpublished from {target}: it is not published there, or that "
                            f"destination cannot unpublish")
    if not head and len({(c["path"] or c["head"] or c["url"]) for c in offered}) > 1:
        raise ApiError(409, f"This document was published to {target} more than once. Pick which one to unpublish.")
    head = head or offered[0]["head"]
    executor = getattr(req.server, "executor", None)
    if executor is not None:
        from dockitchen.server import publish as serve_publish
        requester = bridge.current_requester.get()
        if requester is None:           # fail closed: a job always belongs to an account
            raise ApiError(403, "an unpublish needs the account that asks for it")
        with req.server.sessionmaker() as session:
            out = serve_publish.unpublish_now(session, executor, doc, target, requester, head=head,
                                               person=True)
    else:
        from dockitchen.server.publish import unpublish_call
        out = bridge.start_job("unpublish", doc, [unpublish_call(doc, target, head)], {}, person=True)
    events.publish("jobs")
    return {**out, "target": target, "head": head}
