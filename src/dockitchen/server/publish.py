"""Publishing inside `serve` (Step 2.6 M1, Task 24): a publish is a job, run at once by the executor, asked by the
signed-in account. The web app (`publish_now`) and MCP (`submit`, the executor's door for `request_publish`) both end
in one `jobs.JobRequest(tool="publish")` and one `publish` audit row (C23).

- The job runs `dockitchen publish <doc> <step> --to=<target> --set-file=<key>={file:note-<key>}... --doc-sha=<hash>`
  (`publish_queue.publish_to`): the destination's own rules and the trust gate apply, free text travels in the job's
  files, and the request is pinned to a step and to the document's hash taken now. A document that changed before the
  job runs is refused ("changed since this request was made").
- It makes no model call, so its backend is "" (the executor then counts it against no backend's cap, pause or
  budget). Only a publish job's worker gets a destination's secret (`executor._worker_env`).
- By default it pushes nothing: a website destination writes files into the site clone and runs no git. With the
  config's `publish.push` set (0.5.2), a website publish commits what it wrote into the server's site clone and
  pushes it to that branch, which deploys the live site with no review (sitepush.py).
- Who may publish: any signed-in account (a document's publish is not an admin act; the audit row says who did it).
- Agents can publish live (0.6.5, live_gate.py): an MCP publish goes up as its settings say and an MCP unpublish may
  take a live post down. The executor gives an MCP job the agent marker, so the publish record names the agent (`mcp`)
  and the signed-in person; a live one's audit row is `publish_live_by_agent` / `unpublish_live_by_agent` (with
  `agent` and `for`), a draft's the usual `publish` row with `draft: true`.
- With `publish: agents_live: false` (the config or the workspace file), 0.6.2's gate: the app's jobs carry the person
  marker (the executor gives it to a publish or unpublish job asked `via="app"`); MCP's do not, so they make drafts.
  `submit` refuses, before any job, an MCP publish that asks for a live one, goes to a destination that cannot hold a
  draft or would change a live post, and an MCP unpublish of a live post: an `MCPUserError` saying a person must do
  it from the app, and a `publish_refused` / `unpublish_refused` audit row. An MCP publish's `publish` row says
  `draft: true`.
- Unpublish (0.5.2) is a job the same way: `unpublish_now` (the web app) and `submit` for MCP's `unpublish` both end
  in one `jobs.JobRequest(tool="unpublish")` running `dockitchen unpublish <doc> --from=<target>` and one `unpublish`
  audit row. Anyone who may publish may unpublish.
"""
from __future__ import annotations

import dataclasses
import logging

from sqlalchemy import select

from dockitchen import jobs
from dockitchen.app.routes import ApiError
from dockitchen.identity import Requester
from dockitchen.server import audit
from dockitchen.server.busy import BudgetExceeded, Busy
from dockitchen.server.mcp_errors import MCPUserError
from dockitchen.server.models import Account

LOG = logging.getLogger("dockitchen.server.publish")

MCP_TOOL = "request_publish"        # the MCP tool whose job runs as `publish`
UNPUBLISH = "unpublish"             # the MCP tool and the job's tool (unpublish.py)


def calls_for(doc: str, step: str, target: str, settings: dict, doc_sha: str) -> tuple[list[list[str]], dict[str, str]]:
    """The job's one call and its files: the settings' values (free text) go in files, never in the call."""
    keys = sorted(settings)
    call = ["publish", doc, step, f"--to={target}", *[f"--set-file={k}={{file:note-{k}}}" for k in keys],
            f"--doc-sha={doc_sha}"]
    return [call], {f"note-{k}": str(settings[k]) for k in keys}


def pinned(doc: str, step: str | None) -> tuple[str, str]:
    """(step, document hash): `step`, or `main`'s shown step, and the hash of its document now."""
    from dockitchen import publish_queue
    step = step or publish_queue._main_step(doc)
    return step, publish_queue._doc_hash(doc, step)


def default_target(doc: str) -> str | None:
    """The destination the document's template names first, or None."""
    from dockitchen.engine import templates_lib as tl
    snap = tl.read_snapshot(doc)
    names = tl.list_destinations()
    return next((d["name"] for d in (snap.destinations if snap is not None else []) if d["name"] in names), None)


def _account(session, requester: Requester):
    try:
        return session.scalar(select(Account).where(Account.user_id == requester.key))
    except Exception:       # noqa: BLE001 - the audit row names the account when it can; the publish does not depend on it
        LOG.exception("could not look up the account of a publish")
        return None


def _submit(session, executor, req: jobs.JobRequest, record: dict, action: str = "publish") -> dict:
    """Hand `req` to the executor and write the audit row. Busy and BudgetExceeded go to the caller as they are."""
    out = executor.submit(req)
    audit.record(session, action, _account(session, req.requester), job=out["job"], via=req.requester.via,
                 requester=req.requester.key, **record)
    return out


def unpublish_call(doc: str, target: str, head: str | None = None) -> list[str]:
    return ["unpublish", doc, f"--from={target}", *([f"--head={head}"] if head else [])]


def unpublish_now(session, executor, doc: str, target: str, requester: Requester, *, head: str | None = None,
                  person: bool = False) -> dict:
    """Unpublish `doc` from `target` at once, as a job asked by `requester`, with its `unpublish` audit row:
    `{job, status, doc, position, target, head}`. A busy document is 409, a budget 429."""
    req = jobs.JobRequest(tool=UNPUBLISH, doc=doc, calls=[unpublish_call(doc, target, head)], files={},
                          requester=requester, backend="", estimate_calls=0, person=person)
    try:
        out = _submit(session, executor, req, {"doc": doc, "target": target, **({"head": head} if head else {})},
                      action="unpublish")
    except Busy as e:
        raise ApiError(409, e.result["line"], **{k: v for k, v in e.result.items() if k != "line"}) from None
    except BudgetExceeded as e:
        raise ApiError(429, e.result.get("line", "over budget"),
                       **{k: v for k, v in e.result.items() if k != "line"}) from None
    return {**out, "target": target, "head": head}


def _record(req: jobs.JobRequest, target: str, step: str) -> dict:
    return {"doc": req.doc, "target": target, "step": step}


def check_version(doc: str, version: str) -> None:
    """ApiError 409 when `version` is not the document's current `main` step: it changed since the caller read it."""
    from dockitchen.engine import heads
    if heads.main(doc) != version:
        raise ApiError(409, "this document changed since your last read; read it again")


def publish_now(session, executor, doc: str, version: str | None, target: str, requester: Requester, *,
                step: str | None = None, head: str | None = None, settings: dict | None = None,
                person: bool = False) -> dict:
    """Publish `doc` to `target` at once, as a job asked by `requester`: `{queued: False, job, status, doc, position,
    target, step, head}`. `version` is the document version the caller read (`main`'s step): stale is a 409 that
    changes nothing. `step` is what the caller was shown (default `main`'s); a busy document is 409, a budget 429."""
    if version is not None:
        check_version(doc, version)
    step, sha = pinned(doc, step)
    calls, files = calls_for(doc, step, target, settings or {}, sha)
    req = jobs.JobRequest(tool="publish", doc=doc, calls=calls, files=files, requester=requester, backend="",
                          estimate_calls=0, person=person)
    try:
        out = _submit(session, executor, req, {**_record(req, target, step), **({"head": head} if head else {})})
    except Busy as e:
        raise ApiError(409, e.result["line"], **{k: v for k, v in e.result.items() if k != "line"}) from None
    except BudgetExceeded as e:
        raise ApiError(429, e.result.get("line", "over budget"),
                       **{k: v for k, v in e.result.items() if k != "line"}) from None
    return {**out, "queued": False, "target": target, "step": step, "head": head}


def submit(executor, req: jobs.JobRequest) -> dict:
    """The executor's door for MCP: every job goes to `executor.submit`; `request_publish`'s becomes a `publish` job,
    pinned to its step and the document's hash now, for the destination named (default: the template's), and is
    audited like the app's."""
    if req.tool == UNPUBLISH:           # no model call; audited like the app's
        call = list(req.calls[0])
        target = next((a[7:] for a in call if a.startswith("--from=")), "")
        head = next((a[7:] for a in call if a.startswith("--head=")), None)
        new = dataclasses.replace(req, backend="", estimate_calls=0)
        from sqlalchemy.orm import Session
        with Session(executor.engine) as session:
            live = _refuse_live_unpublish(session, req, target, head)
            out = _submit(session, executor, new, {"doc": req.doc, "target": target, **_agent(req)},
                          action="unpublish_live_by_agent" if live else "unpublish")
        return {**out, "target": target}
    if req.tool != MCP_TOOL:
        return executor.submit(req)
    call = list(req.calls[0])
    doc = req.doc
    step = call[2] if len(call) > 2 and not call[2].startswith("--") else None
    rest = [a for a in call[3 if step else 2:] if not a.startswith(("--to=", "--doc-sha="))]
    target = next((a[5:] for a in call if a.startswith("--to=")), None) or default_target(doc)
    if not target:
        raise MCPUserError("name a target: this document's template names no destination")
    step, sha = pinned(doc, step)
    new = dataclasses.replace(req, tool="publish", calls=[["publish", doc, step, f"--to={target}", *rest,
                                                           f"--doc-sha={sha}"]], backend="", estimate_calls=0)
    from sqlalchemy.orm import Session
    with Session(executor.engine) as session:
        _refuse_held(session, req, target, step)
        draft = _refuse_live_publish(session, req, target, step)
        if draft:
            out = _submit(session, executor, new, {**_record(new, target, step), "draft": True, **_agent(req)})
        else:
            out = _submit(session, executor, new, {**_record(new, target, step), "draft": False, **_agent(req)},
                          action="publish_live_by_agent")
    return {**out, "target": target, "step": step, "draft": draft}


def _agent(req: jobs.JobRequest) -> dict:
    """The audit fields of an agent's publish or unpublish (live or a draft): the agent and the person it acted
    for."""
    return {"agent": "mcp", "for": req.requester.name}


def _refused(session, req: jobs.JobRequest, action: str, reason: str, **fields) -> MCPUserError:
    """The `publish_refused` / `unpublish_refused` audit row of an agent's request, and the error it gets."""
    audit.record(session, action, _account(session, req.requester), via=req.requester.via,
                 requester=req.requester.key, doc=req.doc, reason=reason, **fields)
    return MCPUserError(reason)


def _refuse_held(session, req: jobs.JobRequest, target: str, step: str) -> None:
    """A live MCP publish a human review holds (0.7, human_review.problem): MCPUserError naming who it waits for,
    with its `publish_refused` audit row, before a job is queued. A draft goes on (the job checks again)."""
    from dockitchen import human_review, publish_queue
    asked = {k[5:]: v for k, v in req.files.items() if k.startswith("note-")}
    try:
        head, _ = publish_queue._infer_head(req.doc, step)
        r = publish_queue.resolve(req.doc, target, asked, head=head, step=step if head else None, direct=True)
    except SystemExit:
        return
    held = human_review.problem(req.doc, step, target, r["publisher"], r["settings"])
    if held:
        waiting = human_review.open_request(req.doc)
        raise _refused(session, req, "publish_refused", held, target=target, step=step,
                       **({"waits_for": waiting.assignees[0]} if waiting is not None and waiting.assignees else {}))


def _refuse_live_publish(session, req: jobs.JobRequest, target: str, step: str) -> bool:
    """Will this MCP publish be a draft? With `agents_live` (the default) it goes as its settings say: a draft only
    when they (the request's, the destination's or the template's) say `draft: true`, and a draft over a live post is
    refused, with its audit row (an agent takes a live post down with unpublish, audited as a takedown). With the
    switch off, MCP never publishes live (live_gate.py): MCPUserError, with its audit row, for a request that asks
    for a live publish, names a destination that cannot hold a draft, or would change a post that is live; otherwise
    True. A destination that does not resolve is left to the job, which says why."""
    from dockitchen import live_gate, publish_queue
    asked = {k[5:]: v for k, v in req.files.items() if k.startswith("note-")}
    try:
        head, _ = publish_queue._infer_head(req.doc, step)        # as the publish will (publish_queue.publish_to)
        r = publish_queue.resolve(req.doc, target, asked, head=head, step=step if head else None, direct=True)
    except SystemExit:
        r = None
    if live_gate.agents_live():
        # the destination's default counts (Ghost and WordPress make a draft unless told draft: false)
        draft = (live_gate.is_draft(live_gate.with_default(r["publisher"], r["settings"])) if r is not None
                 else live_gate.is_draft(asked))
        if draft and r is not None and live_gate._over_live(req.doc, target, r["publisher"], r["settings"]):
            # a draft over a live post takes it down: an agent does that with unpublish (unpublish_live_by_agent)
            raise _refused(session, req, "publish_refused", live_gate.draft_over_live(publish_queue._label(target)),
                           target=target, step=step)
        return draft
    if r is None and not live_gate.asks_live(asked):
        return True
    problem = (live_gate.LIVE_REFUSED if r is None else
               live_gate.agent_problem(req.doc, target, publish_queue._label(target), r["publisher"], asked,
                                       r["settings"]))
    if problem:
        raise _refused(session, req, "publish_refused", problem, target=target, step=step)
    return True


def _refuse_live_unpublish(session, req: jobs.JobRequest, target: str, head: str | None) -> bool:
    """Would this MCP unpublish take a live post down (not only a draft)? With `agents_live` (the default) it may:
    True. With the switch off MCP never takes a live post down: MCPUserError, with its audit row. Anything the
    unpublish itself refuses (not published there, cannot unpublish) is left to the job (False)."""
    from dockitchen import live_gate, unpublish
    try:
        _, publisher, settings = unpublish.destination(req.doc, target)
        found = unpublish.entries(req.doc, target, publisher, settings)
    except Exception:  # noqa: BLE001 - a destination that does not read: the job says why
        return False
    if head:
        found = [(k, r) for k, r in found if (r.get("head") or None) == head]
    live = bool(found) and not all(r.get("draft") is True for _, r in found)
    if live and not live_gate.agents_live():
        raise _refused(session, req, "unpublish_refused", live_gate.UNPUBLISH_REFUSED, target=target,
                       **({"head": head} if head else {}))
    return live
