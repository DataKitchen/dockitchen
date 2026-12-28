"""Human review on a team server (0.7): the server's side of human_review.py, for the web app (app/api/review.py)
and MCP (mcp_http: `request_review`, `reviews_waiting`, `review_cancel`, `review_move`).

- **Who.** The reviewer is a person with an active account on this server (the picker lists them), never the one who
  asks. Anyone signed in may answer (accept, accept and publish, ask for changes) except the one who asked, and only
  in the web app: MCP can ask, list and cancel or move its own request, never say yes (rule 3). A laptop server has
  one person and no sign-in: every call here is refused there (`NOT_HERE`).
- **How.** Each write is the CLI in a child process as the signed-in person (`mcp_tools.run_sync`): `comment add
  --request --review` to ask, `human-review <doc> <id> accept|changes|cancel|move` to answer. The child sends no
  notification (`DOCKITCHEN_NOTIFY=off`): this process does, since only it has the Slack address and the people's
  Slack member IDs.
- **Slack.** A request tags the reviewer, an answer tags the one who asked (`<@U...>`, their account's `slack_id`);
  without an ID the message names them. Every workspace `notify:` rule that hears `request` (or the review events)
  and every server rule that lists a review event gets it, with a link to the post.
- **Audit.** `review_requested`, `review_accepted` (with the step), `review_changes_asked`, `review_cancelled`,
  `review_moved`, `review_fixed` (0.7.1: a typo fix in the review box, app/api/review.py; `fixer` says who may);
  the publish an Accept and publish starts has its own `publish` row.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select

from dockitchen import identity, mcp_tools
from dockitchen.server import audit
from dockitchen.server.models import Account

LOG = logging.getLogger("dockitchen.server.human_review")

NOT_HERE = "Human review needs a team server: this one is for a single person, so there is nobody to ask."
NOTE_MAX = 4000
QUIET = {"DOCKITCHEN_NOTIFY": "off"}


class ReviewError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


@dataclass
class Person:
    id: str         # the short user id the documents record (identity.normalize of the account's user id)
    name: str
    account: str    # the account's own user id


def team(cfg) -> bool:
    """A team server: neither laptop mode nor single-user (one person there has nobody to ask)."""
    return not (getattr(cfg, "laptop", False) or getattr(cfg, "single_user", False))


def _require_team(cfg) -> None:
    if not team(cfg):
        raise ReviewError(409, NOT_HERE)


def people(session, me: str | None = None) -> list[Person]:
    """Every active account but `me` (an account's user id): who can be asked for a review."""
    rows = session.scalars(select(Account).where(Account.state == "active").order_by(Account.name, Account.user_id))
    out = []
    for a in rows:
        short = identity.normalize(a.user_id)
        if short and a.user_id != me:
            out.append(Person(id=short, name=a.name or a.user_id, account=a.user_id))
    return out


def _account_of(session, short: str) -> Account | None:
    """The active account whose short user id is `short` (the first, when two share it)."""
    for a in session.scalars(select(Account).where(Account.state == "active")):
        if identity.normalize(a.user_id) == short:
            return a
    return None


def _run(root, argv: list[str], requester, files: dict | None = None) -> dict:
    obj = mcp_tools.run_sync(argv, root, files or {}, requester, extra_env=QUIET)
    if "error" in obj:
        raise ReviewError(400 if obj.get("code") == 2 else 409, str(obj["error"]))
    return obj


def _url(cfg, doc: str) -> str | None:
    base = (getattr(cfg, "public_url", "") or "").rstrip("/")
    return f"{base}/docs/{doc}" if base else None


def _send(cfg, root, event: str, doc: str, comment: dict, *, tag: Account | None, by_name: str | None = None) -> None:
    """The review event to the workspace's and the server's rules, the person tagged. Never raises."""
    try:
        from dockitchen import comments, human_review, notify, workspace
        c = comments.Comment.from_dict(comment)
        name = (tag.name or tag.user_id) if tag is not None else None
        url = _url(cfg, doc)
        from dockitchen.app import bridge
        with bridge.reads():
            title = _title(doc)
        text = human_review.event_text(event, doc, c, url=url, tag=name, by=by_name, title=title)
        tagged = human_review.event_text(event, doc, c, url=url, tag=notify.TAG, by=by_name, title=title)
        payload = notify.review_payload(event, doc, c, text, tagged=tagged,
                                        slack_id=getattr(tag, "slack_id", None) if tag is not None else None, url=url)
        rules = list(workspace.settings(root).notify)
        try:
            rules += list(notify.rules_from(list(getattr(cfg, "notify", ()) or ()), src="the server config"))
        except Exception:  # noqa: BLE001 - a server rule that does not read was refused at start
            pass
        notify.send_to(rules, event, payload)
    except Exception:  # noqa: BLE001 - a notification never costs the caller their answer
        LOG.exception("could not send the %s notification", event)


# ---- asking

def ask(cfg, root, session, requester, account, doc: str, reviewer: str, to: str, *, due: str | None = None,
        note: str | None = None, settings: dict | None = None, via: str = "app") -> dict:
    """Ask `reviewer` (a short user id from `people`) to review `doc` for `to`. The request comment's object."""
    _require_team(cfg)
    if not isinstance(reviewer, str) or not identity.normalize(reviewer):
        raise ReviewError(400, "pick who reviews it")
    target = _account_of(session, identity.normalize(reviewer))
    if target is None:
        raise ReviewError(400, f"{reviewer} has no account on this server: pick someone who does")
    if (account is not None and target.user_id == account.user_id) or \
            identity.normalize(target.user_id) == requester.user_id:
        raise ReviewError(400, "ask someone else for a review: the person who asks cannot accept it")
    from dockitchen import human_review
    body = (note or "").strip() or f"Please review this post before it is published to {human_review.label(to)}."
    if len(body) > NOTE_MAX:
        raise ReviewError(400, f"the note has {len(body)} characters; at most {NOTE_MAX}")
    argv = ["comment", "add", doc, "--request", f"--assign={identity.normalize(target.user_id)}", "--review",
            f"--to={to}", f"--reviewer-name={(target.name or target.user_id)[:120]}", "--body-file={file:body.md}"]
    if due:
        argv.append(f"--due={due}")
    for k, v in sorted((settings or {}).items()):
        argv.append(f"--set={k}={v}")
    out = _run(root, argv, requester, {"body.md": body})
    c = out.get("comment") or {}
    audit.record(session, "review_requested", account, via=via, doc=doc, request=c.get("id"), to=to,
                 reviewer=target.user_id, due=due)
    _send(cfg, root, "review_requested", doc, c, tag=target)
    return c


# ---- answering

def _asker(session, comment: dict) -> Account | None:
    return _account_of(session, str(comment.get("author") or ""))


def _load(root, doc: str, cid: str) -> dict:
    from dockitchen import comments
    try:
        c = comments.get(doc, cid)
    except Exception as e:  # noqa: BLE001
        raise ReviewError(404, str(e)) from None
    if not c.review:
        raise ReviewError(400, f"{cid} on {doc} is not a review request")
    return c.to_dict()


def answer(cfg, root, session, requester, account, doc: str, cid: str, what: str, version: str,
           note: str | None = None, *, request: dict | None = None) -> dict:
    """Accept (`accept`) or ask for changes (`changes`) on `version` (the document's `main` the reviewer read). Only in
    the web app (`requester.via == "app"`), never by the one who asked: 403."""
    _require_team(cfg)
    if requester.via != "app":
        raise _refused(session, account, requester, doc, cid, what,
                       ReviewError(403, "only a person signed in to the web app can accept a post or ask for changes"))
    if request is not None and (request.get("author") == requester.user_id):
        raise _refused(session, account, requester, doc, cid, what,
                       ReviewError(403, "you asked for this review: someone else accepts it or asks for changes"))
    argv = ["human-review", doc, cid, what, f"--version={version}"]
    files = {}
    if what == "changes":
        text = (note or "").strip()
        if not text:
            raise ReviewError(400, "say what to change: the note is empty")
        if len(text) > NOTE_MAX:
            raise ReviewError(400, f"the note has {len(text)} characters; at most {NOTE_MAX}")
        argv.append("--note-file={file:note.md}")
        files["note.md"] = text
    try:
        out = _run(root, argv, requester, files)
    except ReviewError as e:
        if e.status == 403 or "person who asked" in e.message:
            raise _refused(session, account, requester, doc, cid, what, e) from None
        raise
    c = out.get("comment") or {}
    if what == "accept":
        audit.record(session, "review_accepted", account, via="app", doc=doc, request=cid, step=out.get("step"),
                     to=(c.get("review") or {}).get("to"), asked_by=c.get("author"))
        _send(cfg, root, "review_accepted", doc, c, tag=_asker(session, c), by_name=requester.name)
    else:
        audit.record(session, "review_changes_asked", account, via="app", doc=doc, request=cid, step=out.get("step"),
                     to=(c.get("review") or {}).get("to"), asked_by=c.get("author"))
        _send(cfg, root, "review_changes", doc, c, tag=_asker(session, c), by_name=requester.name)
    return out


def fixer(cfg, session, requester, account, doc: str, cid: str, request: dict) -> None:
    """May this person fix a typo while reviewing `cid` (0.7.1, the review panel's Fix a typo)? The one who may answer
    it: on a team server, in the web app, signed in, not the one who asked, while it waits. Otherwise a `ReviewError`
    (403, or 409 for a request no longer waiting) and a `review_refused` row: the asker's edit goes through Rebuild
    like any other and is never marked as the reviewer's."""
    _require_team(cfg)
    if requester.via != "app" or account is None:
        raise _refused(session, account, requester, doc, cid, "fix",
                       ReviewError(403, "only a person signed in to the web app can fix a post while reviewing it"))
    if not request.get("review"):
        raise ReviewError(400, f"{cid} on {doc} is not a review request")
    if request.get("author") == requester.user_id:
        raise _refused(session, account, requester, doc, cid, "fix",
                       ReviewError(403, "you asked for this review: edit the post on the canvas and Rebuild; the "
                                        "reviewer reads the new version"))
    if request.get("status") != "open":
        raise _refused(session, account, requester, doc, cid, "fix",
                       ReviewError(409, f"{cid} on {doc} is no longer waiting for a review"))


def _refused(session, account, requester, doc: str, cid: str, what: str, e: ReviewError) -> ReviewError:
    """The `review_refused` audit row of an answer refused (the asker's own, or not from the app), and the error."""
    audit.record(session, "review_refused", account, via=getattr(requester, "via", None), doc=doc, request=cid,
                 answer=what, status=e.status, reason=e.message)
    return e


def cancel(cfg, root, session, requester, account, doc: str, cid: str, via: str = "app") -> dict:
    _require_team(cfg)
    out = _run(root, ["human-review", doc, cid, "cancel"], requester)
    audit.record(session, "review_cancelled", account, via=via, doc=doc, request=cid)
    return out


def move(cfg, root, session, requester, account, doc: str, cid: str, reviewer: str, via: str = "app") -> dict:
    _require_team(cfg)
    target = _account_of(session, identity.normalize(reviewer or ""))
    if target is None:
        raise ReviewError(400, f"{reviewer} has no account on this server: pick someone who does")
    if (account is not None and target.user_id == account.user_id) or \
            identity.normalize(target.user_id) == requester.user_id:
        raise ReviewError(400, "ask someone else for a review: the person who asks cannot accept it")
    out = _run(root, ["human-review", doc, cid, "move", f"--reviewer={identity.normalize(target.user_id)}",
                      f"--reviewer-name={(target.name or target.user_id)[:120]}"], requester)
    audit.record(session, "review_moved", account, via=via, doc=doc, request=cid, reviewer=target.user_id)
    _send(cfg, root, "review_requested", doc, out.get("comment") or {}, tag=target)
    return out


# ---- what is waiting

def waiting(me: str, root=None) -> dict:
    """{for_you: [...], asked_by_you: [...]}: the open review requests assigned to `me` (a short user id), and those
    `me` asked, each {doc, id, title, to, to_label, asked_by, reviewer, due, created_at, note}. Read in this process,
    under the app's read lock (the caller must not hold it)."""
    from dockitchen.app import bridge
    with bridge.reads():
        return _waiting(me)


def _waiting(me: str) -> dict:
    from dockitchen import comments, human_review
    rows_for, rows_mine = [], []
    for c in comments.list_comments(None, status="open", kind="request"):
        if not c.review:
            continue
        doc = comments.doc_of(c) or "?"
        row = {"doc": doc, "id": c.id, "title": _title(doc), "to": c.review.get("to"),
               "to_label": human_review.label(str(c.review.get("to") or "")), "asked_by": human_review.asker_name(c),
               "reviewer": human_review.reviewer_name(c), "due": c.due, "created_at": c.created_at, "note": c.body}
        if me and me in c.assignees:
            rows_for.append(row)
        if me and c.author == me:
            rows_mine.append(row)
    key = lambda r: (r["due"] or "9999", r["created_at"])   # noqa: E731 - soonest due first
    return {"for_you": sorted(rows_for, key=key), "asked_by_you": sorted(rows_mine, key=key)}


def _title(doc: str) -> str:
    try:
        from dockitchen.app import docstate
        return docstate.state(doc).title or doc
    except Exception:  # noqa: BLE001
        return doc
