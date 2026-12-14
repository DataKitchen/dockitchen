"""What the document view does (Step 2.5, Task 10): every host action but `publish` and `rule`, as CLI commands.

    POST /api/docs/{doc}/draft            job  add draft (the body DRAFT_BODY), run              estimate 1
    POST /api/docs/{doc}/rebuild          job  per hand edit: add edit + run; the comments: add revise + run; the
                                               picks: add apply-review + run; then resolve the comments it used
                                                                                                  1 per model step
    POST /api/docs/{doc}/review           job  add review --after <step>, run                       reviewers + 1
    POST /api/docs/{doc}/branch           job  branch … --versions-file (the plan first, without --yes)  its ceiling
    POST /api/docs/{doc}/loop             job  loop … --until (the plan first, without --yes)            its ceiling
    POST /api/docs/{doc}/prune                 prune <step> (the preview), then prune <step> --yes
    POST /api/docs/{doc}/pick                  checkout <version>
    POST /api/docs/{doc}/comment.add           comment add --body-file [--step] [--target] [--quote]
    POST /api/docs/{doc}/comment.reply         comment reply <id> --body-file
    POST /api/docs/{doc}/comment.resolve       comment resolve <id>
    POST /api/docs/{doc}/comment.list          comment list <doc> --all                -> {comments}
    POST /api/docs/{doc}/claim                 claim [--hours]
    POST /api/docs/{doc}/unclaim               unclaim
    POST /api/docs/{doc}/claims                claims (this document's)                 -> {claims}

Every identifier in a request is checked against its pattern before anything runs (none can start with `-`). Free
text (a comment, a reply, a hand edit, the points, the versions' instructions) goes to the command in a file; the one
text passed as an option value is a comment's quote (at most 500 characters), on a synchronous call whose argv travels
on stdin (`bridge.run_cli`). A job's `tool` names the action, so `docstate` words it. A document saved with a newer
dockitchen takes no change (409); its comments and claims still list.
"""
from __future__ import annotations

import re

import yaml

from dockitchen import mcp_tools
from dockitchen.app import bridge, docstate
from dockitchen.app.routes import ApiError, Request, route

ELEMENT = re.compile(mcp_tools.ELEMENT)
NAME = re.compile(mcp_tools.NAME)
UNTIL = re.compile(mcp_tools.UNTIL)
THEN = re.compile(mcp_tools.THEN)
POINT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]{0,63}) ([0-9]{1,4})$")        # "editor 2", as the canvas names it
PERSONA = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(?:/[A-Za-z0-9][A-Za-z0-9_.-]{0,63}){0,3}$")
_PLACEHOLDER = re.compile(r"\{step\}|\{file:[^{}]*\}")
_CEILING = re.compile(r"^ceiling: (\d+) model calls?$")
TEXT_MAX = 100_000          # characters in a comment, a reply or a hand edit
INSTRUCTION_MAX = 4000      # characters in a version's instruction
QUOTE_MAX = 500
MAX_EDITS = 200
MAX_VERSIONS = 8


# ---- checks ----

def _body(req: Request) -> dict:
    return req.body if isinstance(req.body, dict) else {}


def _ident(kind: str, value, pattern: re.Pattern | None = None) -> str:
    """`value` when it is a string matching `pattern` (else the `routes.PARAMS` pattern of `kind`); else 400."""
    if pattern is None:
        return bridge.check(kind, value)
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ApiError(400, f"{kind} is not valid")
    return value


def _text(name: str, value, limit: int = TEXT_MAX) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ApiError(400, f"{name} is empty")
    if len(value) > limit:
        raise ApiError(400, f"{name} is over {limit} characters")
    return value.replace("\x00", "")


def _lock_read_only(doc: str) -> str | None:
    """The `saved_with` of a document saved by a newer dockitchen, else None. 404 when there is no such document."""
    from dockitchen.engine.config import doc_paths
    root = doc_paths(doc).root
    if not (root / "recipe" / "seed.md").is_file():
        raise ApiError(404, f"no document {doc}")
    try:
        lock = yaml.safe_load((root / "recipe" / "lock.yaml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    saved = str(lock.get("saved_with")) if isinstance(lock, dict) and lock.get("saved_with") else None
    return saved if docstate.newer_than_this(saved) else None


def _doc(req: Request, write: bool = True) -> str:
    """The request's document: it exists; a change to one saved with a newer dockitchen is refused (409)."""
    doc = req.params["doc"]
    with bridge.reads():
        saved = _lock_read_only(doc)
    if write and saved:
        raise ApiError(409, docstate.READ_ONLY.format(version=saved.split(" ", 1)[1]))
    return doc


def _flat(text: str) -> str:
    return " ".join(str(text).split())


def _job(tool: str, doc: str, calls: list[list[str]], files: dict[str, str] | None, estimate: int | None) -> dict:
    """Start the job; a call that stops (exit 1) ends it, so nothing runs on top of a stop and its code shows it."""
    job = bridge.start_job(tool, doc, calls, files or {}, estimate if estimate else None, stop_on=1)
    return {"job": job["job"], "status": job["status"], "doc": doc, "estimate_calls": job["estimate_calls"]}


def _no_live_job(doc: str) -> None:
    """409 while a job runs on `doc` (as starting a second job is refused): a prune or a pick would change the steps
    under it."""
    from dockitchen import jobs
    folder = bridge.root() / jobs.DIR
    live = jobs._live_on(folder, doc) if folder.is_dir() else None
    if live:
        raise ApiError(409, f"job {live} is still running on {doc}", job=live)


def _applied(doc: str, review: str) -> bool:
    """Has an apply-review step already applied `review`'s points (the meta-reviewer's, or a person's picks)?"""
    from dockitchen.engine.steps import list_steps
    with bridge.reads():
        return any(s.action == "apply-review" and (s.from_review == review or (s.extra or {}).get("meta_review") == review)
                   for s in list_steps(doc))


APPLIED = "This review's picks are already applied; ask Claude to change them."


def _ceiling(obj: dict) -> int | None:
    for line in reversed(obj.get("lines") or []):
        m = _CEILING.match(str(line).strip())
        if m:
            return int(m.group(1))
    calls = obj.get("calls")
    return calls if isinstance(calls, int) else None


# ---- jobs ----

@route("POST", "/api/docs/{doc}/draft")
def draft(req: Request) -> dict:
    doc = _doc(req)
    from dockitchen.engine.batch import DRAFT_BODY
    return _job("draft", doc, [["add", doc, "draft", "--scope=document", "--body-file={file:body.md}"],
                               ["run", doc, "{step}"]], {"body.md": DRAFT_BODY}, 1)


def _comments_text(doc: str, ids: list[str]) -> str:
    """The open comments `ids` of `doc`, each with the part it is about, as a revise step's instruction."""
    from dockitchen import comments
    out = ["Make the changes these comments ask for. Each names the part of the text it is about.", ""]
    with bridge.reads():
        for n, cid in enumerate(ids, 1):
            try:
                c = comments.get(doc, cid)
            except Exception:  # noqa: BLE001 - a missing or unreadable comment is the request's mistake
                raise ApiError(400, f"no comment {cid} on {doc}") from None
            if c.status != "open":
                raise ApiError(409, f"comment {cid} is already resolved")
            where = f"On {c.target}" if c.target else "On the whole text"
            if c.anchor_quote:
                where += f' ("{_flat(c.anchor_quote)}")'
            body = c.body.strip().replace("\n", "\n   ")
            out.append(f"{n}. {where}: {body}")
    return "\n".join(out) + "\n"


def _points_text(doc: str, review: str, chosen: list[str]) -> str:
    """The chosen points' text, one per line: `chosen` names them as the canvas does ("editor 2")."""
    from dockitchen import review_points
    from dockitchen.engine.cli import BadInput
    from dockitchen.library import reviewer_label
    with bridge.reads():
        try:
            points, _ = review_points.read(doc, review)
        except BadInput as e:
            raise ApiError(400, str(e)) from None
        by = {}
        for p in points:
            for name in {p["reviewer"].lower(), str(reviewer_label(p["reviewer"])).lower()}:
                by.setdefault((name, int(p["number"])), p["text"])
    lines = []
    for raw in chosen:
        m = POINT.fullmatch(raw)
        text = by.get((m.group(1).lower(), int(m.group(2)))) if m else None
        if text is None:
            raise ApiError(400, f"{review} has no point {raw}")
        lines.append(_flat(text))
    return "\n".join(lines) + "\n"


@route("POST", "/api/docs/{doc}/rebuild")
def rebuild(req: Request) -> dict:
    """The canvas's unsent changes: `{edits: [{step, target, text}], comments: [id], picks?: {review, points}}`."""
    doc, b = _doc(req), _body(req)
    edits, ids, picks = b.get("edits") or [], b.get("comments") or [], b.get("picks")
    if not isinstance(edits, list) or len(edits) > MAX_EDITS or not all(isinstance(e, dict) for e in edits):
        raise ApiError(400, f"edits must be a list of at most {MAX_EDITS} edits")
    if not isinstance(ids, list):
        raise ApiError(400, "comments must be a list of comment ids")
    ids = list(dict.fromkeys(_ident("comment", c) for c in ids))
    if picks is not None:
        if not isinstance(picks, dict) or not isinstance(picks.get("points"), list):
            raise ApiError(400, "picks must be {review, points}")
        review = _ident("step", picks.get("review"))
        chosen = [_ident("point", p, POINT) for p in picks["points"]]
        if not chosen:
            raise ApiError(400, "Switch on at least one point first.")
        if _applied(doc, review):       # no CLI command rewrites an apply step's list: never a second apply on top
            raise ApiError(409, APPLIED)
    if not edits and not ids and picks is None:
        raise ApiError(400, "Nothing to rebuild: edit the text, comment or switch a point first.")

    calls: list[list[str]] = []
    files: dict[str, str] = {}
    model_steps = 0
    checked = [(_ident("step", e.get("step")), _ident("target", e.get("target"), ELEMENT), _text("an edit", e.get("text")))
               for e in edits]
    # the edits grouped by draft (first-seen order, each draft's own order kept): `{step}` only knows the call before,
    # so each draft's edits must run together for every edit to chain onto the last edit on its own draft (A, B, A ->
    # A, A, B)
    first = {}
    for step, _t, _x in checked:
        first.setdefault(step, len(first))
    checked.sort(key=lambda e: first[e[0]])
    previous = None
    for n, (step, target, text) in enumerate(checked, 1):
        files[f"edit-{n}.md"] = text
        # the second and later edits on a draft follow the step the one before made; the first goes on the draft
        after = "--after={step}" if step == previous else f"--after={step}"
        previous = step
        calls += [["add", doc, "edit", "--scope=paragraph", f"--target={target}", after,
                   f"--body-file={{file:edit-{n}.md}}"], ["run", doc, "{step}"]]
    if ids:
        files["comments.md"] = _comments_text(doc, ids)
        calls += [["add", doc, "revise", "--scope=document", *(["--after={step}"] if calls else []),
                   "--body-file={file:comments.md}"], ["run", doc, "{step}"]]
        calls += [["comment", "resolve", doc, cid] for cid in ids]      # done once the revise has run
        model_steps += 1
    if picks is not None:
        files["points.md"] = _points_text(doc, review, chosen)
        # after a revise, {step} is still its step: `comment resolve` puts no step in its object
        calls += [["add", doc, "apply-review", f"--from-review={review}", *(["--after={step}"] if calls else []),
                   "--body-file={file:points.md}"], ["run", doc, "{step}"]]
        model_steps += 1
    return _job("rebuild", doc, calls, files, model_steps)


@route("POST", "/api/docs/{doc}/review")
def review(req: Request) -> dict:
    doc, b = _doc(req), _body(req)
    step = _ident("step", b.get("step"))
    with bridge.reads():
        from dockitchen.engine.cli import auto_meta, review_panel
        try:
            reviewers = len(review_panel(doc))
        except Exception:  # noqa: BLE001 - the estimate only; the command says what is wrong
            reviewers = 0
        try:
            auto = auto_meta(doc)
        except Exception:  # noqa: BLE001 - as the run decides it; the run says what is wrong
            auto = True
    calls = [["add", doc, "review", "--scope=document", f"--after={step}"], ["run", doc, "{step}"]]
    if auto:        # the reviewers, the meta-reviewer, then its picks applied as a new version
        return _job("review", doc, calls, None, reviewers + 2)
    # the template's meta-reviewer does not apply on its own (review.meta.auto: false): the run stops with the points
    # open, and the meta-reviewer picks them (`dockitchen meta-review`), so the person has switches to change before
    # Rebuild applies them (Task 16)
    return _job("review", doc, [*calls, ["meta-review", doc, "{step}"]], None, reviewers + 1)


def _planned(doc: str, tool: str, call: list[str], files: dict[str, str], yes) -> dict:
    """Run `call` without --yes (the plan: what would run and its ceiling); with `yes`, then start it as a job."""
    if not isinstance(yes, bool):
        raise ApiError(400, "yes must be true or false")
    plan = bridge.run_cli(call, files)
    ceiling = _ceiling(plan)
    out = {"ceiling": ceiling, "lines": plan.get("lines") or []}
    if plan.get("code") == 1 or not yes:
        return {**out, "stopped": plan.get("code") == 1}
    return {**out, **_job(tool, doc, [[*call, "--yes"]], files, ceiling)}


@route("POST", "/api/docs/{doc}/branch")
def branch(req: Request) -> dict:
    """`{step, versions: [{name, instruction, label?, voice?, destination?}], then?, pick?, yes}`. The instructions
    and labels go in `--versions-file` (`name: {instruction, label}`)."""
    doc, b = _doc(req), _body(req)
    step = _ident("step", b.get("step"))
    versions = b.get("versions")
    if not isinstance(versions, list) or not 1 <= len(versions) <= MAX_VERSIONS \
            or not all(isinstance(v, dict) for v in versions):
        raise ApiError(400, f"versions must be a list of 1 to {MAX_VERSIONS} versions")
    names, texts, sets = [], {}, []
    for v in versions:
        name = _ident("version", v.get("name"))
        if name in texts:
            raise ApiError(400, f"two versions are named {name}")
        names.append(name)
        text = _text(f"the instruction of {name}", v.get("instruction"), INSTRUCTION_MAX)
        label = _flat(v.get("label") or "") if isinstance(v.get("label"), str) else ""
        texts[name] = {"instruction": text, "label": label[:120]} if label else text
        for key in ("voice", "destination"):
            if v.get(key):
                sets.append(f"--version-set={name}.{key}={_ident(key, v[key], PERSONA)}")
    opts = []
    then = b.get("then")
    if then:
        opts.append(f"--then={_ident('then', re.sub(r'[ ]+', '', str(then)), THEN)}")
    if b.get("pick"):
        opts.append(f"--pick={_ident('pick', b['pick'], re.compile(r'human|judge'))}")
    files = {"versions.yaml": yaml.safe_dump(texts, allow_unicode=True, sort_keys=False)}
    return _planned(doc, "branch", ["branch", doc, step, "--versions-file={file:versions.yaml}", *sets, *opts], files,
                    b.get("yes", False))


@route("POST", "/api/docs/{doc}/loop")
def loop(req: Request) -> dict:
    """`{step, until, max_rounds?, panel?, yes}`."""
    doc, b = _doc(req), _body(req)
    step = _ident("step", b.get("step"))
    until = _ident("until", re.sub(r"[ ]+", "", str(b.get("until") or "")), UNTIL)
    opts = []
    rounds = b.get("max_rounds")
    if rounds is not None:
        if not isinstance(rounds, int) or isinstance(rounds, bool) or not 1 <= rounds <= 20:
            raise ApiError(400, "max_rounds must be a whole number from 1 to 20")
        opts.append(f"--max-rounds={rounds}")
    panel = b.get("panel")
    if panel:
        if not isinstance(panel, list):
            raise ApiError(400, "panel must be a list of reviewer names")
        opts.append("--panel=" + ",".join(_ident("reviewer", p, NAME) for p in panel))
    return _planned(doc, "loop", ["loop", doc, step, f"--until={until}", *opts], {}, b.get("yes", False))


# ---- synchronous ----

@route("POST", "/api/docs/{doc}/prune")
def prune(req: Request) -> dict:
    """`{step, yes}`: the preview (what would be deleted); with `yes: true`, then the delete."""
    doc, b = _doc(req), _body(req)
    step = _ident("step", b.get("step"))
    if not isinstance(b.get("yes", False), bool):
        raise ApiError(400, "yes must be true or false")
    _no_live_job(doc)
    preview = bridge.run_cli(["prune", doc, step])
    if b.get("yes") is not True:
        return {"preview": preview.get("lines") or [], "deleted": False}
    done = bridge.run_cli(["prune", doc, step, "--yes"])
    return {"preview": preview.get("lines") or [], "deleted": True, "lines": done.get("lines") or [],
            "step": done.get("step")}


@route("POST", "/api/docs/{doc}/pick")
def pick(req: Request) -> dict:
    doc, b = _doc(req), _body(req)
    version = _ident("version", b.get("version"))
    _no_live_job(doc)
    out = bridge.run_cli(["checkout", doc, version])
    return {"version": version, "step": out.get("step"), "lines": out.get("lines") or []}


def _quote(value) -> str | None:
    """A comment's quote on one line, at most 500 characters; None when there is none (or it holds a job
    placeholder, which an option value may not)."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ApiError(400, "quote must be text")
    q = _flat(value.replace("\x00", ""))[:QUOTE_MAX].strip()
    return q if q and not q.startswith("-") and not _PLACEHOLDER.search(q) else None


@route("POST", "/api/docs/{doc}/comment.add")
def comment_add(req: Request) -> dict:
    """`{body, step?, target?, quote?}`."""
    doc, b = _doc(req), _body(req)
    body = _text("the comment", b.get("body"))
    argv = ["comment", "add", doc, "--body-file={file:body.md}"]
    if b.get("step"):
        argv.append(f"--step={_ident('step', b['step'])}")
    if b.get("target"):
        argv.append(f"--target={_ident('target', b['target'], ELEMENT)}")
    q = _quote(b.get("quote"))
    if q:
        argv.append(f"--quote={q}")
    out = bridge.run_cli(argv, {"body.md": body})
    return {"comment": out.get("comment")}


@route("POST", "/api/docs/{doc}/comment.reply")
def comment_reply(req: Request) -> dict:
    """`{id, body}`."""
    doc, b = _doc(req), _body(req)
    cid = _ident("comment", b.get("id"))
    out = bridge.run_cli(["comment", "reply", doc, cid, "--body-file={file:body.md}"],
                         {"body.md": _text("the reply", b.get("body"))})
    return {"comment": out.get("comment")}


@route("POST", "/api/docs/{doc}/comment.resolve")
def comment_resolve(req: Request) -> dict:
    """`{id}`."""
    doc, b = _doc(req), _body(req)
    out = bridge.run_cli(["comment", "resolve", doc, _ident("comment", b.get("id"))])
    return {"comment": out.get("comment")}


@route("POST", "/api/docs/{doc}/comment.list")
def comment_list(req: Request) -> dict:
    doc = _doc(req, write=False)
    out = bridge.run_cli(["comment", "list", doc, "--all"])
    return {"comments": [c for c in out.get("comments") or [] if isinstance(c, dict)]}


@route("POST", "/api/docs/{doc}/claim")
def claim(req: Request) -> dict:
    """`{hours?}`: 24 by default."""
    doc, b = _doc(req), _body(req)
    hours = b.get("hours")
    argv = ["claim", doc]
    if hours is not None:
        if not isinstance(hours, int) or isinstance(hours, bool) or not 1 <= hours <= 720:
            raise ApiError(400, "hours must be a whole number from 1 to 720")
        argv.append(f"--hours={hours}")
    out = bridge.run_cli(argv)
    return {"claim": out.get("claim")}


@route("POST", "/api/docs/{doc}/unclaim")
def unclaim(req: Request) -> dict:
    doc = _doc(req)
    bridge.run_cli(["unclaim", doc])
    return {"claim": None}


@route("POST", "/api/docs/{doc}/claims")
def claims(req: Request) -> dict:
    doc = _doc(req, write=False)
    out = bridge.run_cli(["claims"])
    return {"claims": [c for c in out.get("claims") or [] if isinstance(c, dict) and c.get("doc") == doc]}
