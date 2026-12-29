"""Human review before publishing (0.7): a person asks a colleague to read the post, and it is not published live
until that colleague says yes.

**The request** is a request comment (comments.py) with a `review` mapping, so the request that exists since 0.4
(`comment add --request --assign NAME --due DATE`) is the same record, extended: `comment add <doc> --request --assign
<reviewer> --review --to <destination> [--due] [--set key=value ...]`, the app's Ask for a review and MCP's
`request_review` all write one. Its keys: `to` (the destination), `settings` (the publish settings the author means to
publish with: slug, title, description, tags, ...), `reviewer_name` and `asked_by_name` (the names to show), then
`answer` (accepted, changes or cancelled) and `step` (the answer's step) once it is answered, and `moved_from` when the
author gave it to someone else. It is open while it waits. A document has at most one open review request; it reviews
the document's current version (`main`), whatever that is when the reviewer reads it.

**The answer** is a step in the document's history, action `human-review` (`dockitchen human-review <doc> <request>
accept|changes`), recorded like a publish step: no model call, its run's document.md the text it covers, made after
`main` and moving it, so the canvas draws it in line. Replay, Rebuild and Redraft never run it again (steps.NO_REPLAY).
Its front matter: `answer`, `request`, `to`, `reviewer`, `reviewer_name`, `asked_by`, `note` (changes), and the
fingerprint of what the reviewer read: `reviewed` (the step whose text it is), `reviewed_run` (that step's run),
`doc_sha` (the rendered text, title included), `images_sha` (every image file the text shows) and `settings_sha`
(the publish settings, resolved for the destination as the publish will resolve them). `fixes` (0.7.1) lists the
reviewer's typo fixes made while it waited (edit steps marked `review_fix: <request>`), for the canvas to name.

**A yes covers** a live publish of one step to one destination when the publish's text step (the pinned step, looking
through publish and human-review steps, which hold no text of their own) is the reviewed step at the same run, and
the text, images and settings hash the same. A new draft, an edit, a replayed run, another image file or another slug
is a new version: it needs a new yes.

**The gate** (`problem`, on a team server only: `DOCKITCHEN_SERVER=1` without `DOCKITCHEN_LAPTOP=1` or
`DOCKITCHEN_SINGLE_USER=1`): a live publish is refused while a review request is open on the document (any
destination: D10), and, for a destination whose file says `requires_acceptance: true` or that a review was asked for
before, until a yes covers it. Only the latest answer for a destination and text counts: a later "Ask for changes"
takes back an earlier yes. A real draft (a destination that holds drafts, told so by the settings or its default, as
WordPress and Ghost are) needs no yes; a `draft: true` that the destination never reads (a webhook, a `publishers:`
function without `DRAFTS = True`) is held. A comment file that may be a review request and does not read holds it
too (fail closed). After a yes, a publish goes out with the yes's settings underneath its own (`with_accepted`, D4).
publish_queue.publish_to checks it (its dry run too, so the Publish box says it), process_one too, the publish step
checks it again (engine/cli._publish_step), and the server refuses an MCP or app publish before any job, with a
`publish_refused` audit row (server/publish.py, app/api/publish.py). On a laptop, a single-user server, or a CLI with
no server, nothing is held and nobody can answer: one person (`doctor` says so). The GitHub Action's queue
(`publish --pending` off a server) is not held either: it runs where anyone with push access acts as anyone.

Who may answer is the server's to check (server/human_review.py: a signed-in person in the web app, never the one who
asked); this module refuses the asker too, by user id, any answer off a team server, and one outside the app on it.
Someone with push access to the workspace repo can still hand-write steps or turn `requires_acceptance` off; git
history shows who did (SECURITY.md).
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Optional

ACTION = "human-review"
SIDE = ("publish", ACTION)          # steps that hold no text of their own: a yes looks through them
ANSWERS = ("accepted", "changes")
CANCELLED = "cancelled"
COVERED = ("slug", "title", "description", "tags", "date", "author", "topic")     # the publish settings a yes covers
FINGERPRINT = ("reviewed", "reviewed_run", "doc_sha", "images_sha", "settings_sha", "to")
NOTE_MAX = 4000
NAME_MAX = 120
_IMAGE = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _bad(text: str) -> Exception:
    from dockitchen.engine.cli import BadInput
    return BadInput(text)


SINGLE_USER_ENV = "DOCKITCHEN_SINGLE_USER"     # "1" in a single-user server and what it runs (server.prepare)


def on_team_server() -> bool:
    """A team server and the commands it runs: `DOCKITCHEN_SERVER=1`, and neither a laptop's (`DOCKITCHEN_LAPTOP=1`)
    nor a single-user server's (`DOCKITCHEN_SINGLE_USER=1`): one person has nobody to ask."""
    return (os.environ.get("DOCKITCHEN_SERVER") == "1" and os.environ.get("DOCKITCHEN_LAPTOP") != "1"
            and os.environ.get(SINGLE_USER_ENV) != "1")


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _name(value, fallback: str) -> str:
    text = " ".join(str(value or "").split())
    return text[:NAME_MAX] if text and not _CONTROL.search(text) else fallback


def my_name() -> str:
    """The person running this command, to show: the git author name a server gives its children, else the user id."""
    from dockitchen import identity
    return _name(os.environ.get("GIT_AUTHOR_NAME"), identity.user())


# ---- destinations

def requires_acceptance(target: str) -> bool:
    """Does the destination's file say `requires_acceptance: true`? A destination that does not load says no here:
    its publish fails for that reason anyway."""
    from dockitchen import publish_queue
    try:
        return publish_queue._destination(target).get("requires_acceptance") is True
    except Exception:  # noqa: BLE001
        return False


def label(target: str) -> str:
    from dockitchen import publish_queue
    try:
        return publish_queue._label(target)
    except Exception:  # noqa: BLE001
        return target


# ---- what a yes covers

def _steps(doc: str) -> dict:
    from dockitchen.engine.steps import list_steps
    return {s.id: s for s in list_steps(doc)}


def text_step(doc: str, step: str, by: Optional[dict] = None) -> str:
    """The step whose text `step` shows: `step`, looking up through publish and human-review steps."""
    by = by if by is not None else _steps(doc)
    seen = set()
    while step in by and by[step].action in SIDE and step not in seen:
        seen.add(step)
        step = by[step].after
    return step


def images_sha(doc: str, text: str) -> str:
    """One hash of every image file the text shows (relative paths in the document's folder; a link elsewhere by its
    address): another image under the same name is another version."""
    from dockitchen.engine import store
    from dockitchen.engine.config import doc_paths
    root = doc_paths(doc).root.resolve()
    parts = []
    for ref in sorted(set(_IMAGE.findall(text or ""))):
        if "://" in ref or ref.startswith("data:"):
            parts.append(f"{ref}=url")
            continue
        p = (root / ref).resolve()
        try:
            p.relative_to(root)
            parts.append(f"{ref}={store.sha(p.read_bytes())}")
        except (ValueError, OSError):
            parts.append(f"{ref}=missing")
    return store.sha("\n".join(parts))


def settings_sha(settings: dict) -> str:
    from dockitchen.engine import store
    out = {}
    for k in COVERED:
        v = (settings or {}).get(k)
        if v is None or v == "":
            continue
        if isinstance(v, (list, tuple)):
            v = ",".join(str(x).strip() for x in v)
        elif k == "tags":
            v = ",".join(x.strip() for x in str(v).split(","))
        out[k] = str(v)
    return store.sha(json.dumps(out, sort_keys=True))


def resolved(doc: str, target: str, asked: Optional[dict], step: str) -> tuple[str, dict]:
    """(publisher, settings) of a publish of `step` to `target` with the settings `asked`, as publish_to resolves
    them. SystemExit when the destination does not resolve."""
    from dockitchen import publish_queue
    head, _ = publish_queue._infer_head(doc, step)
    r = publish_queue.resolve(doc, target, dict(asked or {}), head=head, step=step if head else None, direct=True)
    return r["publisher"], r["settings"]


def fingerprint(doc: str, step: str, target: str, settings: dict, by: Optional[dict] = None) -> dict:
    """What a yes on `step` for `target` with these (resolved) settings records, and what a publish must match."""
    from dockitchen.engine import store
    t = text_step(doc, step, by)
    d = store.latest_document(doc, t)
    run = store.latest_run(doc, t)
    text = d.render() if d is not None else ""
    return {"reviewed": t, "reviewed_run": run.name if run is not None else "", "doc_sha": store.sha(text),
            "images_sha": images_sha(doc, text), "settings_sha": settings_sha(settings), "to": target}


def answers(doc: str, by: Optional[dict] = None) -> list:
    """The document's human-review steps, oldest first."""
    from dockitchen.engine import ids
    by = by if by is not None else _steps(doc)
    return sorted((s for s in by.values() if s.action == ACTION), key=lambda s: ids.order_key(s.id))


def covering(doc: str, step: str, target: str, settings: dict, by: Optional[dict] = None):
    """The yes (a human-review step that accepted) covering a publish of `step` to `target` with these resolved
    settings, or None."""
    by = by if by is not None else _steps(doc)
    found = answers(doc, by)
    if not found:
        return None
    fp = fingerprint(doc, step, target, settings, by)
    # only the latest answer for this destination and text counts: a later "Ask for changes" takes back an earlier yes
    last = next((st for st in reversed(found)
                 if st.extra.get("to") == target and st.extra.get("reviewed") == fp["reviewed"]), None)
    if last is not None and last.extra.get("answer") == "accepted" \
            and all(str(last.extra.get(k) or "") == str(fp[k]) for k in FINGERPRINT):
        return last
    return None


def laptop_note(target: Optional[str] = None) -> Optional[str]:
    """Off a team server, the line saying `requires_acceptance` does nothing here (for `doctor`, and for a publish to
    such a destination: a warning), or None. One person on their own computer is never locked out."""
    if on_team_server():
        return None
    from dockitchen.engine import templates_lib as tl
    try:
        names = [target] if target else list(tl.list_destinations())
        needing = [n for n in names if requires_acceptance(n)]
    except Exception:  # noqa: BLE001
        return None
    if not needing:
        return None
    return (f"{', '.join(sorted(needing))}: requires_acceptance applies only on a team server; here it publishes "
            "without a human review")


def accepted_settings(doc: str, step: str, target: str) -> dict:
    """The publish settings of the latest yes for `target` on the text `step` publishes (the settings the request
    held), or {}: a publish goes out with them underneath its own (`with_accepted`), so after a plain Accept anyone
    presses Publish without typing the notes again (D4). Never raises; {} off a team server."""
    if not on_team_server() or not step or step == "seed":
        return {}
    try:
        by = _steps(doc)
        found = answers(doc, by)
        if not found:
            return {}
        text = text_step(doc, step, by)
        for st in reversed(found):
            if st.extra.get("to") == target and st.extra.get("reviewed") == text:
                if st.extra.get("answer") != "accepted":
                    return {}
                return {str(k): str(v) for k, v in (st.extra.get("settings") or {}).items()}
    except Exception:  # noqa: BLE001 - the gate itself still decides
        return {}
    return {}


def with_accepted(doc: str, step: str, target: str, settings: Optional[dict]) -> dict:
    """`settings` with the latest yes's settings underneath (D4): what the publish names wins, and the merged result
    must still match what the yes covered (the gate checks). A yes never holds `draft`."""
    under = {k: v for k, v in accepted_settings(doc, step, target).items() if k != "draft"}
    return {**under, **dict(settings or {})}


def held(doc: str, step: str, target: str, asked: Optional[dict]) -> tuple[Optional[str], Optional[str]]:
    """(why a publish of `step` to `target` with the settings `asked` is held, the reviewer it waits for) or (None,
    None): `with_accepted`, resolved as publish_to resolves, then `problem`. A destination that does not resolve is
    left to the publish, which says why."""
    if not on_team_server() or not step or step == "seed":
        return None, None
    try:
        publisher, settings = resolved(doc, target, with_accepted(doc, step, target, asked), step)
    except SystemExit:
        return None, None
    why = problem(doc, step, target, publisher, settings)
    if not why:
        return None, None
    try:
        waiting = open_request(doc)
    except Exception:  # noqa: BLE001
        waiting = None
    return why, (waiting.assignees[0] if waiting is not None and waiting.assignees else None)


# ---- requests

def requests(doc: str, status: str = "all") -> list:
    """The document's review requests (request comments with `review`), oldest first."""
    from dockitchen import comments
    return [c for c in comments.list_comments(doc, status=status, kind="request") if c.review]


def open_request(doc: str):
    return next(iter(requests(doc, "open")), None)


_REQUEST_LIKE = re.compile(r"(?m)^\s*(review\s*:|kind\s*:\s*['\"]?request)")


def unreadable_requests(doc: str) -> list[str]:
    """The comment files of `doc` that do not read and may be review requests (they say `review:` or `kind:
    request`, or cannot be read as text at all): a publish fails closed on them, never skipping a request."""
    from dockitchen import comments
    folder = comments._doc_root(doc) / comments.DIR
    out = []
    for p in sorted(folder.glob("c*.yaml")) if folder.is_dir() else []:
        try:
            comments._load(p)
            continue
        except Exception:  # noqa: BLE001
            pass
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            out.append(p.name)
            continue
        if _REQUEST_LIKE.search(text):
            out.append(p.name)
    return out


def reviewer_name(c) -> str:
    return _name((c.review or {}).get("reviewer_name"), (c.assignees or ["someone"])[0])


def asker_name(c) -> str:
    return _name((c.review or {}).get("asked_by_name"), c.author)


def _asked_before(doc: str, target: str) -> bool:
    """Was a review of this post for `target` answered before (accepted, or changes asked for)? Then the destination
    needs a yes for this post from now on: a change after the yes, or after changes were asked for, needs a new one."""
    return any(c.status == "resolved" and (c.review or {}).get("to") == target
               and (c.review or {}).get("answer") in ANSWERS for c in requests(doc, "resolved"))


def needs_yes(doc: str, target: str) -> bool:
    """Does a live publish of this post to `target` need a yes (ignoring an open request, which holds every one)?"""
    return requires_acceptance(target) or _asked_before(doc, target)


def problem(doc: str, step: str, target: str, publisher: str, settings: dict, dest=None) -> Optional[str]:
    """Why a publish of `step` to `target` with these resolved settings may not go up now, or None. Only on a team
    server; a real draft (a destination that can hold one, told so by the settings or its default) never needs a yes.
    `dest`: the loaded destination object, when the caller has it. A comment file that may be a review request and
    does not read holds the publish (fail closed)."""
    if not on_team_server() or not step or step == "seed":
        return None
    from dockitchen import live_gate
    broken = unreadable_requests(doc)
    if broken:
        return (f"{doc} has comment files that do not read ({', '.join('comments/' + b for b in broken)}); one may "
                f"be a review request, so it is not published live until they are fixed or removed.")
    waiting = open_request(doc)
    if waiting is None and not needs_yes(doc, target):
        return None
    # a draft only where the destination really holds one: a webhook's or a `publishers:` function's "draft" that it
    # never reads goes out live, so it is held
    if live_gate.can_draft(publisher) and live_gate.effective_draft(publisher, settings, dest):
        return None
    if waiting is not None:
        return (f"Waiting for {reviewer_name(waiting)}'s review (asked by {asker_name(waiting)}): this post is not "
                f"published live until {reviewer_name(waiting)} accepts it or {asker_name(waiting)} cancels the "
                f"request.")
    by = _steps(doc)
    if covering(doc, step, target, settings, by) is not None:
        return None
    last = next((s for s in reversed(answers(doc, by)) if s.extra.get("to") == target), None)
    where = label(target)
    if last is not None and last.extra.get("answer") == "changes":
        return (f"Changes asked for by {_name(last.extra.get('reviewer_name'), 'the reviewer')}: make them, then ask "
                f"for a review again before publishing live to {where}.")
    if last is not None:
        return (f"The post changed after {_name(last.extra.get('reviewer_name'), 'the reviewer')} accepted it: ask "
                f"for a review again before publishing live to {where}.")
    return f"{where} needs a human review before a post goes live there: ask for a review first."


# ---- what the canvas and the Documents page show

def default_target(doc: str) -> Optional[str]:
    """The destination the document's template names first (that the workspace has), or None."""
    from dockitchen.engine import templates_lib as tl
    snap = tl.read_snapshot(doc)
    names = tl.list_destinations()
    return next((d["name"] for d in (snap.destinations if snap is not None else []) if d["name"] in names), None)


def needed_target(doc: str) -> Optional[str]:
    """The destination a review is for when nobody asked or answered yet: the first that says `requires_acceptance`
    (the template's own destinations first, then the workspace's), else the template's first destination. The box
    before Publish shows "Human review needed" for it, and the ask form starts on it."""
    from dockitchen.engine import templates_lib as tl
    snap = tl.read_snapshot(doc)
    names = list(tl.list_destinations())
    mine = [d["name"] for d in (snap.destinations if snap is not None else []) if d["name"] in names]
    for n in [*mine, *[n for n in names if n not in mine]]:
        if requires_acceptance(n):
            return n
    return mine[0] if mine else None


def _day(at) -> str:
    return str(at or "")[:10]


def state(doc: str, step: Optional[str] = None, target: Optional[str] = None) -> Optional[dict]:
    """The review box before Publish for `step` (default: `main`'s shown step) and `target` (default: the open
    request's, else the template's first destination), or None when there is none to draw:
    `{kind: needed|waiting|accepted|changes, word, by, at, due?, note?, request?, step?, to}`. Never raises."""
    try:
        return _state(doc, step, target)
    except Exception:  # noqa: BLE001 - a canvas and a status still build
        return None


def _state(doc: str, step: Optional[str], target: Optional[str]) -> Optional[dict]:
    from dockitchen.engine import heads
    if not on_team_server():
        return None
    step = step or heads.shown_step(doc, heads.main(doc))
    if step == heads.SEED:
        return None
    waiting = open_request(doc)
    if waiting is not None:
        to = waiting.review.get("to")
        return {"kind": "waiting", "word": f"Waiting for {reviewer_name(waiting)}", "by": reviewer_name(waiting),
                "asked_by": asker_name(waiting), "at": _day(waiting.created_at), "due": waiting.due,
                "note": waiting.body, "request": waiting.id, "to": to, "reviewer": (waiting.assignees or [""])[0]}
    by = _steps(doc)
    if target is None:
        last = next(iter(reversed(answers(doc, by))), None)
        if last is not None:
            target = str(last.extra.get("to") or "")
        else:
            target = needed_target(doc)
    if not target or not needs_yes(doc, target):
        return None
    t = text_step(doc, step, by)
    on_text = [s for s in answers(doc, by) if s.extra.get("to") == target and s.extra.get("reviewed") == t]
    if on_text:
        last = on_text[-1]
        if last.extra.get("answer") == "changes":
            who = _name(last.extra.get("reviewer_name"), "the reviewer")
            return {"kind": "changes", "word": f"Changes asked for by {who}", "by": who, "at": _day(last.extra.get("at")),
                    "note": last.extra.get("note"), "step": last.id, "to": target}
        try:
            _, settings = resolved(doc, target, (last.extra.get("settings") or {}), step)
            ok = covering(doc, step, target, settings, by) is not None
        except SystemExit:
            ok = False
        if ok:
            who = _name(last.extra.get("reviewer_name"), "the reviewer")
            return {"kind": "accepted", "word": f"Accepted by {who}", "by": who, "at": _day(last.extra.get("at")),
                    "step": last.id, "to": target}
    return {"kind": "needed", "word": "Human review needed", "to": target}


# ---- asking (comments._build calls check_ask)

def check_ask(doc: str, author: str, assignees: list, review: dict) -> dict:
    """The `review` mapping of a new review request, checked: one reviewer who is not the author, a destination the
    workspace has, allowed settings, a draft to review, no other open request. BadInput otherwise."""
    from dockitchen import publish_queue
    from dockitchen.engine import heads
    from dockitchen.engine import templates_lib as tl
    if len(assignees) != 1:
        raise _bad("a review request names one reviewer (--assign NAME)")
    if assignees[0] == author:
        raise _bad("ask someone else for a review: the person who asks cannot accept it")
    to = review.get("to")
    if not to:
        raise _bad("a review request names the destination it is for (--to DESTINATION)")
    if to not in tl.list_destinations():
        raise _bad(f"no destination {to!r} (destinations: {', '.join(tl.list_destinations()) or 'none'})")
    settings = dict(review.get("settings") or {})
    bad = sorted(k for k in settings if k not in publish_queue.REQUEST_ALLOWED or k == "draft")
    if bad:
        raise _bad(f"a review request may not set {', '.join(bad)} (allowed: "
                   f"{', '.join(sorted(set(publish_queue.REQUEST_ALLOWED) - {'draft'}))})")
    for k, v in settings.items():
        if not isinstance(v, str) or _CONTROL.search(v) or "{step}" in v or "{file:" in v or len(v) > 4000:
            raise _bad(f"the setting {k} is not a plain one-line value")
    if heads.shown_step(doc, heads.main(doc)) == heads.SEED:
        raise _bad("there is no draft to review yet")
    waiting = open_request(doc)
    if waiting is not None:
        raise _bad(f"{doc} is already waiting for {reviewer_name(waiting)}'s review ({waiting.id}): move or cancel "
                   f"that request first")
    out = {"to": to}
    if settings:
        out["settings"] = settings
    out["reviewer_name"] = _name(review.get("reviewer_name"), assignees[0])
    out["asked_by_name"] = my_name()
    return out


# ---- answering

def _request(doc: str, cid: str):
    from dockitchen import comments
    c = comments.get(doc, cid)
    if not c.review or c.kind != "request":
        raise _bad(f"{cid} on {doc} is not a review request")
    return c


def _open(doc: str, cid: str):
    c = _request(doc, cid)
    if c.status != "open":
        what = (c.review or {}).get("answer") or "answered"
        raise _bad(f"{cid} on {doc} is no longer waiting ({what})")
    return c


def _not_asker(c) -> None:
    from dockitchen import identity
    if identity.user() == c.author:
        raise _bad("the person who asked for a review cannot accept it or ask for changes: someone else reviews it")


NEEDS_TEAM = ("human review needs a team server: on a laptop, a single-user server or a command line with no server "
              "nobody is signed in, so nobody can accept a post or ask for changes")


def _in_app() -> None:
    """Only a team server answers (off one there is no human review: anyone can set the user id), and on it only the
    web app (rule 3): never an agent over MCP."""
    if not on_team_server():
        raise _bad(NEEDS_TEAM)
    if not (os.environ.get("DOCKITCHEN_REQUESTED_BY") or "").rstrip().endswith("(app)"):
        raise _bad("only a person signed in to the web app can answer a review request")


def _record(doc: str, c, answer: str, version: str, note: Optional[str]) -> str:
    """Write the answer's human-review step after `main` (which must be `version` and have run) and move `main` to
    it. Its run's document.md is the text the reviewer read. Returns the step id."""
    from dockitchen import identity
    from dockitchen.engine import heads, store
    from dockitchen.engine.cli import _refresh, step_inputs
    from dockitchen.engine.steps import Step, new_step_path, next_step_id, save_step, set_current
    main = heads.main(doc)
    if version != main:
        raise _bad("this document changed since you read it; read it again (the new version is "
                   f"{main}) and answer on that")
    if heads.shown_step(doc, main) != main:
        raise _bad(f"the latest step {main} has not run yet: wait for it, then read it again")
    to = str(c.review.get("to"))
    asked = dict(c.review.get("settings") or {})
    try:
        _, settings = resolved(doc, to, asked, main)
    except SystemExit as e:
        raise _bad(f"the destination {to} does not resolve: {e}") from None
    by = _steps(doc)
    fp = fingerprint(doc, main, to, settings, by)
    sid = next_step_id(doc)
    who = my_name()
    extra = {"answer": answer, "request": c.id, **fp, "reviewer": identity.user(), "reviewer_name": who,
             "asked_by": c.author, "at": _now()}
    if asked:
        extra["settings"] = asked
    if note:
        extra["note"] = note
    chain, s = set(), main        # the accepted version and the steps it stands on
    while s in by and s not in chain:
        chain.add(s)
        s = by[s].after
    fixes = [s.id for s in by.values() if s.id in chain and s.action == "edit"
             and (s.extra or {}).get("review_fix") == c.id]
    if fixes:       # 0.7.1: the hand edits made in the review panel while it waited, in the version accepted (a fix on
        extra["fixes"] = sorted(fixes)      # a side branch is not in it); the canvas names each fix's own author
    body = (f"Accepted by {who} for {label(to)}.\n" if answer == "accepted"
            else f"Changes asked for by {who}:\n\n{note}\n")
    st = Step(id=sid, after=main, action=ACTION, model=None, body=body, extra=extra,
              path=new_step_path(doc, sid, "accepted" if answer == "accepted" else "changes-asked"))
    save_step(st)
    d = store.latest_document(doc, fp["reviewed"])
    run = store.new_run(doc, sid)
    (run / "document.md").write_text(d.render() if d is not None else "")
    import yaml
    meta = yaml.safe_dump({"human_review": answer, "request": c.id, "reviewer": who}, sort_keys=False).rstrip("\n")
    (run / "call.md").write_text(f"---\n{meta}\n---\n# {sid} run {run.name}: human review, {answer} by {who}\n")
    try:
        inputs = step_inputs(doc, sid)
    except Exception:  # noqa: BLE001 - a human review is never replayed: its inputs are a record only
        inputs = {"parent": store.sha(d.render() if d is not None else "")}
    store.commit_run(doc, sid, run, inputs)
    set_current(doc, sid)
    _refresh(doc)
    return sid


def _close(doc: str, c, answer: str, step: Optional[str], note: Optional[str]) -> None:
    from dockitchen import comments, identity
    c.status, c.resolved_by, c.resolved_at = "resolved", identity.user(), _now()
    c.note = note if note else None
    c.review = {**c.review, "answer": answer, **({"step": step} if step else {})}
    action = {"accepted": "Accept", "changes": "Changes asked on", CANCELLED: "Cancel"}[answer]
    comments.save(doc, c, f"{action} review request {c.id} on {doc}", pulled=True)


@contextlib.contextmanager
def _job_lock(doc: str):
    """The workspace's jobs lock (jobs._lock, held to start a job; the app's edits are jobs), with no job live on
    `doc`: from the version check to `set_current` no edit or job slips in."""
    from dockitchen import jobs
    from dockitchen.workspace import workspace_root
    root = workspace_root()
    with jobs._lock(root):
        live = jobs._live_on(root / jobs.DIR, doc)
        if live:
            raise _bad(f"job {live} is still running on {doc}: wait until it is done, read the new version, then "
                       f"answer on that")
        yield


def accept(doc: str, cid: str, version: str) -> dict:
    """The reviewer's yes: a human-review step on `version` (it must still be `main`) and the request closed."""
    c = _open(doc, cid)
    _in_app()
    _not_asker(c)
    with _job_lock(doc):
        sid = _record(doc, c, "accepted", version, None)
    _close(doc, c, "accepted", sid, None)
    return {"comment": c.to_dict(), "step": sid, "answer": "accepted"}


def ask_changes(doc: str, cid: str, version: str, note: str) -> dict:
    """The reviewer's Ask for changes: a human-review step with the note, the request closed, and the note as an open
    comment on the text it is about, so Rebuild makes the changes."""
    from dockitchen import comments
    note = (note or "").strip()
    if not note:
        raise _bad("say what to change: the note is empty")
    if len(note) > NOTE_MAX:
        raise _bad(f"the note has {len(note)} characters; at most {NOTE_MAX}")
    c = _open(doc, cid)
    _in_app()
    _not_asker(c)
    with _job_lock(doc):
        sid = _record(doc, c, "changes", version, note)
    _close(doc, c, "changes", sid, note)
    made = comments._build(doc, note, step=text_step(doc, sid))
    comments.save(doc, made, comments.message(doc, made, "add"), pulled=True)
    return {"comment": c.to_dict(), "step": sid, "answer": "changes", "change_comment": made.to_dict()}


def _asker_only(c, what: str) -> None:
    from dockitchen import identity
    if identity.user() != c.author:
        raise _bad(f"only {asker_name(c)}, who asked, can {what} this review request")


def cancel(doc: str, cid: str) -> dict:
    """The author takes the request back: nothing is held by it any more."""
    c = _open(doc, cid)
    _asker_only(c, "cancel")
    _close(doc, c, CANCELLED, None, None)
    return {"comment": c.to_dict(), "answer": CANCELLED}


def move(doc: str, cid: str, reviewer: str, name: Optional[str] = None) -> dict:
    """The author gives the request to someone else (rule 5)."""
    from dockitchen import comments, identity
    c = _open(doc, cid)
    _asker_only(c, "move")
    who = identity.normalize(reviewer)
    if not who:
        raise _bad(f"bad reviewer {reviewer!r}: a name needs letters or digits")
    if who == c.author:
        raise _bad("ask someone else for a review: the person who asks cannot accept it")
    old = (c.assignees or [""])[0]
    if who == old:
        raise _bad(f"{cid} is already waiting for {reviewer_name(c)}")
    c.assignees = [who]
    c.review = {**c.review, "reviewer_name": _name(name, who), "moved_from": [*(c.review.get("moved_from") or []), old]}
    comments.save(doc, c, f"Move review request {c.id} on {doc} to {who}", pulled=True)
    return {"comment": c.to_dict(), "answer": "moved"}


# ---- notifications (the server sends its own, with Slack tags: server/human_review.py)

def event_text(event: str, doc: str, c, *, step: Optional[str] = None, url: Optional[str] = None,
               tag: Optional[str] = None, by: Optional[str] = None, title: Optional[str] = None) -> str:
    """The one line a review event says. `tag` stands where the person told is named (notify.TAG for a Slack tag),
    else their name; `by` is who answered (default: who runs this); `title` names the post (default: its name)."""
    where = f" {url}" if url else ""
    doc = _name(title, doc) if title else doc
    by = by or my_name()
    to = label(str((c.review or {}).get("to") or ""))
    if event == "review_requested":
        due = f", due {c.due}" if c.due else ""
        return f"DocKitchen: {asker_name(c)} asked {tag or reviewer_name(c)} to review {doc} for {to}{due}.{where}"
    if event == "review_accepted":
        return f"DocKitchen: {tag or asker_name(c)}, {by} accepted {doc} for {to}.{where}"
    if event == "review_changes":
        from dockitchen.notify import MAX_QUOTE, _one_line
        return (f"DocKitchen: {tag or asker_name(c)}, {by} asked for changes to {doc}: "
                f"{_one_line(c.note, MAX_QUOTE)}{where}")
    raise ValueError(f"unknown review event {event!r}")


# ---- command line: `dockitchen human-review <doc> <request> accept|changes|cancel|move`

def _note(args) -> Optional[str]:
    if args.note_file:
        try:
            return Path(args.note_file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise _bad(f"cannot read --note-file {args.note_file}: {e}") from None
    return args.note


def cmd(args) -> int:
    from dockitchen import comments, jsonout
    comments._require_doc(args.doc)
    comments._check_id(args.id)
    with comments._locked(args.doc):
        if args.answer in ("accept", "changes") and not args.version:
            raise _bad(f"{args.answer} needs --version: the document version you read (its main step)")
        if args.answer == "accept":
            out = accept(args.doc, args.id, args.version)
        elif args.answer == "changes":
            out = ask_changes(args.doc, args.id, args.version, _note(args) or "")
        elif args.answer == "cancel":
            out = cancel(args.doc, args.id)
        else:
            if not args.reviewer:
                raise _bad("move needs --reviewer NAME: who reviews it instead")
            out = move(args.doc, args.id, args.reviewer, args.reviewer_name)
    print(f"{out['answer']}: {args.id} on {args.doc}" + (f" ({out['step']})" if out.get("step") else ""))
    if not on_team_server():
        _notify_here(args.doc, out)
    jsonout.put(**out)
    return 0


def _notify_here(doc: str, out: dict) -> None:
    """Outside a server, the workspace's notify rules hear an answer in plain words (a server sends its own)."""
    from dockitchen import comments, notify
    event = {"accepted": "review_accepted", "changes": "review_changes"}.get(out.get("answer"))
    if event is None:
        return
    c = comments.Comment.from_dict(out["comment"])
    notify.send(event, notify.review_payload(event, doc, c, event_text(event, doc, c, step=out.get("step"))))


def add_parser(sub) -> None:
    p = sub.add_parser(ACTION, help="answer a request for a human review before publishing: accept | changes, or, "
                                    "for the one who asked, cancel | move")
    p.add_argument("doc")
    p.add_argument("id", help="the review request (a request comment's id)")
    p.add_argument("answer", choices=("accept", "changes", "cancel", "move"))
    p.add_argument("--version", metavar="STEP", help="accept, changes: the document version you read (main)")
    p.add_argument("--note", help="changes: what to change")
    p.add_argument("--note-file", metavar="F", help="changes: read the note from this file")
    p.add_argument("--reviewer", metavar="NAME", help="move: who reviews it instead")
    p.add_argument("--reviewer-name", metavar="TEXT", help="move: their name, to show")
    p.set_defaults(fn=cmd, no_doc_check=False)
