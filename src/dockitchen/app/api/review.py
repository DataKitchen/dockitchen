"""Human review before publishing (0.7): the web app's routes, over server/human_review.py. Team server only (a laptop
server has one person: 409). Writes are fetch posts with the session's CSRF header, as everywhere.

    GET  /api/docs/{doc}/human-review        {request: {id, to, to_label, reviewer, reviewer_id, asked_by, asked_by_id, due,
                                        note, settings, created_at} | null, state: human_review.state | null,
                                        version, mine: bool (I asked), can_answer: bool (signed in, not the asker),
                                        destinations: [{name, label, requires_acceptance}], team: bool,
                                        default_to: the ask form's destination (the first needing a yes), me,
                                        can_ask: bool (a team server, signed in, no request open: the top bar's
                                        Ask for a review…), fixes: [{step, after, by, by_name}] (the open request's
                                        typo fixes), paragraphs: [{id, text}] (the current version's, for one who
                                        can answer: Fix a typo)}
    POST /api/docs/{doc}/human-review        {reviewer, to, due?, note?, notes?} -> 201 {request}: ask for a review. `notes`
                                        are the publish's "key: value" lines (as the Publish box's), held with the
                                        request so the yes covers them.
    POST /api/docs/{doc}/human-review/{comment}.accept    {version, publish?: bool} -> {step, publish?: {job, ...}}
    POST /api/docs/{doc}/human-review/{comment}.changes   {version, note} -> {step, change_comment}
    POST /api/docs/{doc}/human-review/{comment}.fix       {version, paragraph, text} -> {job, base, pinned} (0.7.1)
    POST /api/docs/{doc}/human-review/{comment}.cancel    -> {comment}        (the asker only)
    POST /api/docs/{doc}/human-review/{comment}.move      {reviewer} -> {comment}   (the asker only)
    GET  /api/reviews/waiting           {for_you: [...], asked_by_you: [...], count, team}: the Documents page's list
                                        (team: false off a team server or signed out, where the list never shows)
    GET  /api/reviewers                 {people: [{id, name}]}: who can be asked (every active account but me)

`version` is the document's `main` step the reviewer read: a document that moved on since is a 409 ("read it again").
Fix a typo (0.7.1) is the reviewer's hand edit of one paragraph, by the one who may answer only (the asker: 403): the
normal per-paragraph edit (the conflict check against `version`, then an `edit` step on the current draft, run as a
job with the reviewer's name), marked `review_fix: <request>` on the step. The panel moves the version it holds to
that step only when the step went straight on the version it held (`fixes[].after`, `by` the reviewer): an edit by
anyone else in between still makes Accept answer "changed since you read it", and Accept covers the fixed version.
Accept and publish publishes to the request's destination with the request's settings and `draft: false`, as the
reviewer (a person in the app), right after the yes.
"""
from __future__ import annotations

import re

from dockitchen import mcp_tools
from dockitchen.app import bridge, events
from dockitchen.app.routes import ApiError, Request, route
from dockitchen.server import human_review as srv

PARAGRAPH = re.compile(mcp_tools.ELEMENT)
TEXT_MAX = 100_000
_STEP_BY = re.compile(r"^s[0-9]{12}-([a-z0-9]{1,16})$")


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
    out["can_ask"] = bool(team and me and req.account is not None and c is None)
    out["fixes"] = []
    if c is not None:
        with bridge.reads():
            out["fixes"] = _fixes(doc, c.id)
            if out["can_answer"]:
                out["paragraphs"] = _paragraphs(doc, out["version"])
    return out


def _fixes(doc: str, cid: str) -> list[dict]:
    """The typo fixes made while reviewing request `cid`: its `edit` steps marked `review_fix` whose run finished,
    oldest first. A fix whose run stopped keeps its step but has no run: never listed, so the panel never moves onto
    it (review.js follow)."""
    from dockitchen.changes import who_made
    from dockitchen.engine import store
    from dockitchen.engine.steps import list_steps
    out = []
    for s in list_steps(doc):
        if s.action == "edit" and (s.extra or {}).get("review_fix") == cid and store.latest_run(doc, s.id) is not None:
            m = _STEP_BY.match(s.id)
            out.append({"step": s.id, "after": s.after, "by": m.group(1) if m else None, "by_name": who_made(s), "ran": True})
    return out


def _one_paragraph(text: str) -> bool:
    """Is `text` exactly one paragraph, as the paragraph edit will read it (engine/document.py, runner.py's
    `Document.parse(body)`)? Not a heading, an image, an element marker or a second block; and no line of it would be
    a heading or an image on its own line either, so a later edit that splits it adds no structure. Past the parser:
    no `![` anywhere (an inline image still shows as one when published) and no line that is a markdown heading (the
    parser knows `#` to `###`; `####` is one in the published markdown too)."""
    from dockitchen.engine.document import Document
    els = Document.parse(text).elements
    if len(els) != 1 or els[0].kind != "paragraph" or els[0].id or "![" in text:
        return False
    for line in text.splitlines():
        one = Document.parse(line).elements
        if len(one) != 1 or one[0].kind != "paragraph" or one[0].id or _atx(line):
            return False
    return True


def _atx(line: str) -> bool:
    """A markdown heading line: 1 to 6 `#`, then a space or nothing."""
    s = line.lstrip()
    n = len(s) - len(s.lstrip("#"))
    return 1 <= n <= 6 and s[n:n + 1] in ("", " ", "\t")


def _paragraphs(doc: str, version: str) -> list[dict]:
    """The paragraphs of the version the reviewer reads (`version`, the document's `main`): Fix a typo's list."""
    from dockitchen.engine import heads, store
    try:
        d = store.latest_document(doc, heads.shown_step(doc, version))
    except Exception:  # noqa: BLE001 - nothing to fix in a version that does not read
        return []
    return [{"id": e.id, "text": e.text} for e in (d.elements if d is not None else [])
            if e.kind == "paragraph" and e.id]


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


@route("POST", "/api/docs/{doc}/human-review/{comment}.fix")
def fix(req: Request) -> dict:
    """Fix a typo while reviewing (0.7.1): `{version, paragraph, text}` -> `{job, status, base, pinned}`. The one who
    may answer only; the paragraph checked against `version` as every per-paragraph edit is (409 with `conflict` when
    it changed since), then an edit step on the current draft (`base`), marked `review_fix`, run as a job. `pinned`:
    the edit goes straight on `version`, so the panel's version moves to it once it has run."""
    doc = _doc(req)
    requester = _who(req)
    cid = bridge.check("comment", req.params["comment"])
    body = req.body or {}
    version = bridge.check("version", body.get("version"))
    para = body.get("paragraph")
    if not isinstance(para, str) or not PARAGRAPH.match(para):
        raise ApiError(400, "paragraph is not valid: pick a paragraph of the post")
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ApiError(400, "the paragraph is empty: to take it out, ask for changes")
    if len(text) > TEXT_MAX:
        raise ApiError(400, f"the paragraph is over {TEXT_MAX} characters")
    text = text.replace("\x00", "").strip() + "\n"
    if not _one_paragraph(text):
        raise ApiError(400, "a typo fix is one paragraph of plain text: no blank line, heading or image. To change "
                            "more, ask for changes")
    from dockitchen import comments
    with bridge.reads():
        try:
            c = comments.get(doc, cid).to_dict()
        except Exception:  # noqa: BLE001
            raise ApiError(404, f"no review request {cid} on {doc}") from None
    with req.server.sessionmaker() as session:
        _call(srv.fixer, req.server.cfg, session, requester, req.account, doc, cid, c)
    from dockitchen.engine import heads
    with bridge.reads():
        try:
            conflict, target = mcp_tools._check_paragraph(bridge.root(), doc, version, para)
        except mcp_tools.ArgError as e:
            raise ApiError(409, re.sub(r"^arguments\.\w+: ", "", str(e))) from None
        head = heads.main(doc)
        now = {p["id"]: p["text"] for p in _paragraphs(doc, head)}
    if conflict is not None:
        raise ApiError(409, f"{para} changed since you read it: read it again, then fix it", conflict=conflict)
    if target not in now:
        raise ApiError(400, "only a paragraph's text can be fixed here")
    if " ".join(now[target].split()) == " ".join(text.split()):
        raise ApiError(400, "nothing changed in the paragraph")
    calls = [["add", doc, "edit", "--scope=paragraph", f"--target={target}", f"--after={head}",
              "--set", f"review_fix={cid}", "--body-file={file:body.md}"], ["run", doc, "{step}"]]
    job = bridge.start_job("edit", doc, calls, {"body.md": text}, None, stop_on=1)
    with req.server.sessionmaker() as session:
        from dockitchen.server import audit
        audit.record(session, "review_fixed", req.account, via="app", doc=doc, request=cid, paragraph=target,
                     base=head, job=job.get("job"))
        session.commit()
    events.publish("jobs")
    return {"job": job["job"], "status": job["status"], "doc": doc, "base": head, "pinned": head == version}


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
        return {"for_you": [], "asked_by_you": [], "count": 0, "team": False}
    out = srv.waiting(requester.user_id)
    return {**out, "count": len(out["for_you"]), "team": True}


@route("GET", "/api/reviewers")
def reviewers(req: Request) -> dict:
    if req.account is None or not srv.team(req.server.cfg):
        return {"people": []}
    with req.server.sessionmaker() as session:
        return {"people": [{"id": p.id, "name": p.name} for p in srv.people(session, req.account.user_id)]}
