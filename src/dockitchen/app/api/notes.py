"""A document's notes and Redraft (Step 2.6, plan B17, Task 48c): the way back from the canvas to what the draft was
written from.

    GET  /api/docs/{doc}/notes      doc_notes.summary: {title, notes, template, template_label, template_detail,
                                    drafted, drafted_at, reviewers, version, changed, stale_steps}
    PUT  /api/docs/{doc}/notes      {title, notes}: `--respect-claims set-inputs <doc> --inputs-file` (the two inputs
                                    `notes_inputs.title_and_notes_keys` names, in a file, never in argv); reruns
                                    nothing; answers as GET. Someone else's claim on the document is 409.
    POST /api/docs/{doc}/redraft    {yes}: without it the plan, `replay <doc> seed`'s JSON `steps` and `calls` ->
                                    {steps, calls, lines}; with `yes: true` the replay as a job ->
                                    {job, status, doc, estimate_calls}

Saving is a step-making command, so under `git.sync: auto` every save that changes something is a pull, a commit and
a push. Two things keep that from becoming one commit per keystroke pause: a PUT whose title and notes equal what is
saved (as `check_inputs` stores them, trimmed) runs no command and makes no commit; and the Notes view (part 2) saves
when a field loses focus and before the page is left, with only a long idle debounce (10 s) as a backstop, never a
short typing debounce.

`changed` is the canvas's own test (the seed's sha against the one the first draft recorded), so putting the notes
the draft was made from back clears it. Old versions stay on Redraft: a replay adds runs, it deletes nothing.
"""
from __future__ import annotations

import re

import yaml

from dockitchen import doc_notes
from dockitchen.app import bridge, events
from dockitchen.app.api.actions import _doc, _job, _no_live_job
from dockitchen.app.routes import ApiError, Request, route

TITLE_MAX = 300
NOTES_MAX = 100_000
_CLAIMED = re.compile(r" is claimed by ")


def _summary(doc: str) -> dict:
    with bridge.reads():
        return doc_notes.summary(doc)


@route("GET", "/api/docs/{doc}/notes")
def notes(req: Request) -> dict:
    doc = _doc(req, write=False)
    return _summary(doc)


def _field(name: str, value, limit: int, required: bool) -> str:
    if not isinstance(value, str):
        raise ApiError(400, f"the {name} must be text")
    value = value.replace("\x00", "")
    if required and not value.strip():
        raise ApiError(400, f"the {name} is empty")
    if len(value) > limit:
        raise ApiError(400, f"the {name} is over {limit} characters")
    return value


@route("PUT", "/api/docs/{doc}/notes")
def save_notes(req: Request) -> dict:
    doc = _doc(req)
    b = req.body if isinstance(req.body, dict) else {}
    title = _field("title", b.get("title"), TITLE_MAX, True)
    if "\n" in title or "\r" in title:
        raise ApiError(400, "the title is one line")
    text = _field("notes", b.get("notes", ""), NOTES_MAX, False)
    with bridge.reads():
        f = doc_notes.fields(doc)
    if f["title_key"] is None:
        raise ApiError(409, f"{doc} was not made from a template, so it has no notes to change")
    given = {f["title_key"]: title}
    if f["notes_key"] is not None:
        given[f["notes_key"]] = text
    elif text.strip():
        raise ApiError(409, f"the {f['template_label'] or f['template']} template has no input for notes")
    if f["title"] == title.strip() and (f["notes_key"] is None or f["notes"] == text.strip()):
        return _summary(doc)            # nothing changed: no command, no commit
    _no_live_job(doc)
    out = bridge.run_cli(["--respect-claims", "set-inputs", doc, "--inputs-file={file:inputs.yaml}"],
                         {"inputs.yaml": yaml.safe_dump(given, allow_unicode=True, sort_keys=False)},
                         raise_on_error=False)
    if "error" in out:
        msg = str(out["error"])
        raise ApiError(409 if _CLAIMED.search(msg) or out.get("code") != 2 else 400, msg)
    events.publish("doc", doc=doc)
    return _summary(doc)


@route("POST", "/api/docs/{doc}/redraft")
def redraft(req: Request) -> dict:
    doc = _doc(req)
    b = req.body if isinstance(req.body, dict) else {}
    yes = b.get("yes", False)
    if not isinstance(yes, bool):
        raise ApiError(400, "yes must be true or false")
    plan = bridge.run_cli(["replay", doc, "seed"])        # the plan, structured (`replay --json`: steps, calls)
    lines = plan.get("lines") or []
    steps = len(plan["steps"]) if isinstance(plan.get("steps"), list) else 0
    calls = plan["calls"] if isinstance(plan.get("calls"), int) else 0
    if not yes:
        return {"steps": steps, "calls": calls, "lines": lines}
    if not steps:
        raise ApiError(409, "nothing to redraft: no step reads the notes yet")
    return _job("replay", doc, [["replay", doc, "seed", "--yes"]], {}, calls)
