"""What the document view does (Step 2.5, Task 10): every host action but `publish` and `rule`, as CLI commands.

    POST /api/docs/{doc}/draft            job  add draft (the body DRAFT_BODY), run; {reviews: false} runs it
                                               with --no-review (the Notes view's Draft it)  jobs.draft_calls
    POST /api/docs/{doc}/rebuild          job  per hand edit: add edit + run; the comments: add revise + run; the
                                               picks: add apply-review + run; then resolve the comments it used
                                                                                                  1 per model step
    POST /api/docs/{doc}/review           job  add review --after <step>, run                   jobs.review_calls
    POST /api/docs/{doc}/branch           job  branch … --versions-file (the plan first, without --yes)  its ceiling
    POST /api/docs/{doc}/loop             job  loop … --until (the plan first, without --yes)            its ceiling
    POST /api/docs/{doc}/prune                 prune <step> (the preview), then prune <step> --yes
    POST /api/docs/{doc}/pick                  checkout <version>
    POST /api/docs/{doc}/comment.add           comment add --body-file [--step] [--target] [--quote]
    POST /api/docs/{doc}/comment.reply         comment reply <id> --body-file
    POST /api/docs/{doc}/comment.resolve       comment resolve <id>
    POST /api/docs/{doc}/comment.reopen        comment reopen <id> --hint-file ("Try again…", 0.6.2)
    POST /api/docs/{doc}/comment.list          comment list <doc> --all                -> {comments}
    POST /api/docs/{doc}/claim                 claim [--hours]
    POST /api/docs/{doc}/unclaim               unclaim
    POST /api/docs/{doc}/claims                claims (this document's)                 -> {claims}
    POST /api/docs/{doc}/image.add             add-image --file|--url --alt-file [--caption-file] [--where] [--after]
                                                                                    -> {step, path, image}
    POST /api/docs/{doc}/image.remove          remove-image --target [--after]          -> {step, path, removed}
    POST /api/docs/{doc}/slot.remove           remove-slot --target [--after] | remove-image (a placeholder)
                                                                                    -> {step, path, removed, taken}
    POST /api/docs/{doc}/revert                revert <step> --all | --paragraph P ... [--expect P ...] [--after V] (0.6.1)
                                                                -> {step, reverted, settled, declined, ...}
    POST /api/docs/{doc}/attribution      job  attribute <doc> <step>, a job on no document (0.6.2)        1
    POST /api/docs/{doc}/image.make       job  make-image --target [--where] [--after] --body-file, run   the maker's max_calls

Every identifier in a request is checked against its pattern before anything runs (none can start with `-`). Free
text (a comment, a reply, a hint, a hand edit, the points, the versions' instructions) goes to the command in a file; the one
text passed as an option value is a comment's quote (at most 500 characters), on a synchronous call whose argv travels
on stdin (`bridge.run_cli`). A job's `tool` names the action, so `docstate` words it. A document saved with a newer
dockitchen takes no change (409); its comments and claims still list.

`image.add` (2026-12-14) is the one route whose body may reach 14 MB (`security.body_limit`): `{target, alt,
caption?, where?, file: {name, data_base64}} | {..., url}`. The upload is decoded and checked (at most 10 MB, a PNG,
JPEG, WebP or GIF by its first bytes) before anything is written; its bytes go to the command as a file in a private
folder that is removed when it ends, as do the description and caption. A target not in the current draft is 409, and
so is a `step` (the draft the canvas showed) that is no longer the current one.
`image.remove` (0.2.10) takes an image or a placeholder out with an empty edit step; a text paragraph is 400, a target
not in the current draft or a stale `step` 409.
`slot.remove` (0.6) is the Publish box's Remove the slot: `{target, step?}` takes a paragraph's open slots out, every
sentence holding one (`dockitchen remove-slot`, an edit step, no model call), or an image placeholder out
(`remove-image`); a target with no slot is 400, one not in the current draft or a stale `step` 409.
`image.make` runs the document's image maker (`runner.image_maker_for`: the template's, else the company-wide one);
400 when there is none.
"""
from __future__ import annotations

import base64
import binascii
import json
import re

import yaml

from dockitchen import mcp_tools
from dockitchen.app import bridge, docstate
from dockitchen.app.routes import ApiError, Request, route
from dockitchen.engine import edits as edit_batches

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
ALT_MAX = 1000              # characters in an image's description
CAPTION_MAX = 2000
URL_MAX = 2048
WHERE = re.compile(r"after|replace")
_URL = re.compile(r"https?://[^\s\x00-\x1f\x7f]+", re.I)
_NOT_IN_DRAFT = re.compile(r"^(target \S+ is not in the current draft$|the draft changed: )")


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


def _applied(doc: str, review: str) -> tuple[bool, bool]:
    """(has an apply-review step applied `review`'s points (the meta-reviewer's, or a person's picks), is the current
    version (`main`) such a step). While it is, a person's own list reruns the apply from the review (`rebuild`)."""
    from dockitchen.engine.steps import list_steps
    with bridge.reads():
        mine = [s for s in list_steps(doc) if s.action == "apply-review"
                and (s.from_review == review or (s.extra or {}).get("meta_review") == review)]
        if not mine:
            return False, False
        head = mcp_tools._main(mcp_tools._folder(bridge.root(), doc))
    return True, any(s.id == head for s in mine)


APPLIED = ("The draft has changed since this review's points were applied, so its switches no longer rebuild it. "
           "Ask Claude to change them.")
WITH_EDITS = ("Switched points rebuild the draft from the review, so they cannot go with hand edits in one Rebuild. "
              "Rebuild the points first, then make your hand edits.")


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
    reviews = _body(req).get("reviews", True)
    if not isinstance(reviews, bool):
        raise ApiError(400, "reviews must be true or false")
    from dockitchen import jobs
    from dockitchen.engine.batch import DRAFT_BODY
    with bridge.reads():        # the draft, the template's steps and (with reviews) its review round: as MCP `draft`
        estimate = jobs.draft_calls(doc, bridge.root(), review=reviews)
    return _job("draft", doc, [["add", doc, "draft", "--scope=document", "--body-file={file:body.md}"],
                               ["run", doc, "{step}"] + ([] if reviews else ["--no-review"])], {"body.md": DRAFT_BODY},
                estimate)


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
            body = comments.instruction(c.body, c.hint).replace("\n", "\n   ")     # with its hint (0.6.2)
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


CHOICES = ("keep", "take", "comment")


def _held_edits(doc: str, checked: list[tuple[str, str, str, str | None]]) -> tuple[list, list, list, list]:
    """Each edit checked against the current draft, per paragraph (`mcp_tools.paragraph_conflict`): (the edits that go
    on the current draft as (target, text), the conflicts no choice resolves yet, the targets taken, the comments to
    add as (paragraph, target, body)). A paragraph unchanged since the edit's step is no conflict, whatever else changed."""
    root = bridge.root()
    apply, held, taken, comments = [], [], [], []
    with bridge.reads():
        for step, target, text, choice in checked:
            try:
                conflict, current = mcp_tools._check_paragraph(root, doc, step, target)
            except mcp_tools.ArgError as e:      # the MCP's wording names its argument; the page's names no field
                msg = re.sub(r"^arguments\.\w+: ", "", str(e))
                raise ApiError(409 if "has run" in msg or "not in the document" in msg else 400, msg) from None
            if conflict is None:
                apply.append((current, text))
                continue
            gone = conflict["current_text"] is None
            if choice is None:
                held.append({"target": target, "step": step, "base_text": conflict["base_text"],
                             "current_text": conflict["current_text"], "offer": conflict.get("offer")})
            elif choice == "take":
                taken.append(target)
            elif choice == "comment":
                where = conflict["offer"]["comment_on"] if gone else target
                comments.append((target, where, mcp_tools.conflict_comment(target, text, gone, where)))
            elif gone:
                raise ApiError(409, f"{target} is gone from the current draft: take theirs, or make your edit a comment")
            else:
                apply.append((target, text))
    return apply, held, taken, comments


@route("POST", "/api/docs/{doc}/rebuild")
def rebuild(req: Request) -> dict:
    """The canvas's unsent changes: `{edits: [{step, target, text, on_conflict?}], comments: [id], picks?: {review,
    points}}`. Each edit is checked per paragraph against the current draft: one whose paragraph is unchanged since its
    step goes on the current draft (never on its old step, so nothing branches); one whose paragraph changed (or is
    gone) is held: 409 `{error, conflicts: [{target, step, base_text, current_text, offer}]}`, and nothing starts, until
    the request says for each what to do (`on_conflict`: keep, take or comment)."""
    doc, b = _doc(req), _body(req)
    edits, ids, picks = b.get("edits") or [], b.get("comments") or [], b.get("picks")
    reapply = False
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
        applied, current = _applied(doc, review)
        if applied and not current:     # steps were built on the applied draft: rerunning the apply would drop them
            raise ApiError(409, APPLIED)
        reapply = applied               # rerun from the review with exactly this list, never on top of the applied draft
        if reapply and edits:
            raise ApiError(409, WITH_EDITS)
    if not edits and not ids and picks is None:
        raise ApiError(400, "Nothing to rebuild: edit the text, comment or switch a point first.")
    checked = []
    for e in edits:
        choice = e.get("on_conflict")
        if choice is not None and choice not in CHOICES:
            raise ApiError(400, "on_conflict must be keep, take or comment")
        checked.append((_ident("step", e.get("step")), _ident("target", e.get("target"), ELEMENT),
                        _text("an edit", e.get("text")), choice))
    apply, held, taken, to_comment = _held_edits(doc, checked)
    if held:
        raise ApiError(409, "Someone changed " + ", ".join(h["target"] for h in held) + " while you were editing: "
                       "keep yours, take theirs, or make yours a comment.", conflicts=held)
    calls: list[list[str]] = []
    files: dict[str, str] = {}
    model_steps = 0
    if picks is not None:
        files["points.md"] = _points_text(doc, review, chosen)
        # the person's own list, kept on the step (`picks`) so the canvas shows it as theirs; after an apply that is
        # still the current version, the new apply goes after the review (beside the old one): the same input, exactly
        # this list, so nothing is applied twice and replay stays the same
        apply_call = ["add", doc, "apply-review", f"--from-review={review}", "--set", "picks=" + json.dumps(chosen),
                      "--body-file={file:points.md}"]
        if reapply:
            calls += [apply_call[:4] + [f"--after={review}"] + apply_call[4:], ["run", doc, "{step}"]]
            model_steps += 1
    with bridge.reads():
        head = mcp_tools._main(mcp_tools._folder(bridge.root(), doc))
    for n, group in enumerate(_edit_groups(apply), 1):
        # every edit goes on the current draft: the first step on its head, each later one on the step before it.
        # Two or more paragraphs are one batch edit step (0.7.1, engine/edits.py); one is the plain single edit
        after = "--after={step}" if calls else f"--after={head}"
        if len(group) == 1:
            (target, text), = group
            files[f"edit-{n}.md"] = text
            calls.append(["add", doc, "edit", "--scope=paragraph", f"--target={target}", after,
                          f"--body-file={{file:edit-{n}.md}}"])
        else:
            files[f"edits-{n}.yaml"] = edit_batches.dump([{"target": t, "text": x} for t, x in group])
            calls.append(["add", doc, "edit", f"--scope={edit_batches.SCOPE}", after,
                          f"--body-file={{file:edits-{n}.yaml}}"])
        calls.append(["run", doc, "{step}"])
    stepped = bool(calls)       # a call before made a step: a later step goes after it ({step})
    if to_comment and (calls or ids or picks is not None):
        # the edits made comments are filed by the job, once the edits before them have run (as the MCP edit_many
        # does): a Rebuild that is refused, or whose edit stops, files none, so sending it again cannot file one twice
        for n, (_, t, body) in enumerate(to_comment, 1):
            files[f"comment-{n}.md"] = body
            calls.append(["comment", "add", doc, f"--body-file={{file:comment-{n}.md}}", *([f"--target={t}"] if t else [])])
    if ids:
        files["comments.md"] = _comments_text(doc, ids)
        # the comment ids, kept on the step (`comments`, 0.6.1): "Changes in this step" names each change's comment
        calls += [["add", doc, "revise", "--scope=document", *(["--after={step}"] if stepped else []),
                   "--set", "comments=" + json.dumps(ids), "--body-file={file:comments.md}"], ["run", doc, "{step}"]]
        calls += [["comment", "resolve", doc, cid] for cid in ids]      # done once the revise has run
        model_steps += 1
    if picks is not None and not reapply:
        # after a revise, {step} is still its step: `comment resolve` puts no step in its object
        calls += [apply_call[:4] + (["--after={step}"] if stepped or ids else []) + apply_call[4:],
                  ["run", doc, "{step}"]]
        model_steps += 1
    if not calls:       # every edit was taken or made a comment: nothing to run, so the comments are filed now
        added = [bridge.run_cli(["comment", "add", doc, "--body-file={file:body.md}", *([f"--target={t}"] if t else [])],
                                {"body.md": body}).get("comment") for _, t, body in to_comment]
        added = [c.get("id") if isinstance(c, dict) else c for c in added]
        return {"job": None, "status": "done", "doc": doc, "estimate_calls": 0, "taken": taken, "comments": added}
    from dockitchen import jobs
    # paid attribution (0.6.2): each apply, and the revise of comments, may get one matching call after the job
    matched = (1 if ids else 0) + (1 if picks is not None else 0)
    out = _job("rebuild", doc, calls, files, model_steps + matched * jobs.matching_calls(bridge.root()))
    queued = [{"paragraph": p, "target": t} for p, t, _ in to_comment]      # filed by the job: no ids yet
    return {**out, **({"taken": taken} if taken else {}), **({"comments": queued} if queued else {})}


def _edit_groups(apply: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:
    """A Rebuild's edits, in order, as the steps they become: runs of batch edits of at most edits.MAX entries, each
    paragraph (or image) once per batch; a target a batch cannot hold (`first-paragraph`) is a group of its own."""
    groups: list[list[tuple[str, str]]] = []
    open_ = False       # the last group takes more entries
    for target, text in apply:
        if not edit_batches.TARGET.fullmatch(target):
            groups.append([(target, text)])
            open_ = False
            continue
        last = groups[-1] if groups and open_ else None
        if last is None or len(last) >= edit_batches.MAX or edit_batches.element_key(target) in {
                edit_batches.element_key(t) for t, _ in last}:
            groups.append([])
            open_ = True
        groups[-1].append((target, text))
    return groups


def _fix_text(doc: str, label: str, problems: list[str]) -> str:
    """The revise's instruction: what the destination needs, then the template's own instructions for a draft that
    fails its shape (the body of its `when: shape-fails` step, the GEO step), when it has one."""
    from dockitchen.engine import templates_lib as tl
    lines = [f"Before this publishes to {label}, the draft must have what it lacks. Add it, keep everything else:", ""]
    lines += [f"- {p}" for p in problems]
    snap = tl.read_snapshot(doc)
    for st in (snap.template.get("steps") or []) if snap is not None else []:
        if st.get("when") == "shape-fails" and st.get("body"):
            from dockitchen.packs.names import to_path
            f = tl.snapshot_dir(doc) / "files" / to_path(str(st["body"]))      # a pack's part: @<pack>/...
            if f.is_file():
                lines += ["", f.read_text().strip()]
            break
    return "\n".join(lines) + "\n"


@route("POST", "/api/docs/{doc}/fix-for-publish")
def fix_for_publish(req: Request) -> dict:
    """`{target}` (0.5.4): a destination refused the draft for what it lacks (its `requires` and `checks`): one
    document revise on the current draft that asks for exactly that, as a rebuild job (one model call). 409 when the
    draft already has it all."""
    from dockitchen import publish_queue as pq
    doc, b = _doc(req), _body(req)
    target = _ident("target", b.get("target"))
    with bridge.reads():
        if target not in pq.targets():
            raise ApiError(404, f"no destination {target}")
        dest = pq._destination(target)
        step = pq._main_step(doc)
        problems = pq.shape_list(doc, step, dest)
        text = _fix_text(doc, str(dest.get("label") or target), problems) if problems else ""
    if not problems:
        raise ApiError(409, "The draft already has what this destination needs.")
    calls = [["add", doc, "revise", "--scope=document", "--body-file={file:fix.md}"], ["run", doc, "{step}"]]
    return {**_job("rebuild", doc, calls, {"fix.md": text}, 1), "problems": problems}


@route("POST", "/api/docs/{doc}/review")
def review(req: Request) -> dict:
    doc, b = _doc(req), _body(req)
    step = _ident("step", b.get("step"))
    with bridge.reads():
        from dockitchen import jobs
        from dockitchen.engine.cli import auto_meta
        try:
            auto = auto_meta(doc)
        except Exception:  # noqa: BLE001 - as the run decides it; the run says what is wrong
            auto = True
        # the reviewers, then (auto) the meta-reviewer and its picks applied as a new version, or (not auto) the
        # meta-reviewer on its own: counted as the MCP review and a draft's review round are (jobs.review_calls)
        estimate = jobs.review_calls(doc, bridge.root(), meta_without_auto=True)
    calls = [["add", doc, "review", "--scope=document", f"--after={step}"], ["run", doc, "{step}"]]
    if auto:
        return _job("review", doc, calls, None, estimate)
    # the template's meta-reviewer does not apply on its own (review.meta.auto: false): the run stops with the points
    # open, and the meta-reviewer picks them (`dockitchen meta-review`), so the person has switches to change before
    # Rebuild applies them (Task 16)
    return _job("review", doc, [*calls, ["meta-review", doc, "{step}"]], None, estimate)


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
                pattern = None if key == "voice" else PERSONA       # a voice: routes.PARAMS, a pack's too (0.7)
                sets.append(f"--version-set={name}.{key}={_ident(key, v[key], pattern)}")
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


@route("POST", "/api/docs/{doc}/comment.reopen")
def comment_reopen(req: Request) -> dict:
    """`{id, hint}`: "Try again…" on a resolved comment (0.6.2). It is open again with the hint; the next Rebuild
    applies it with the hint."""
    doc, b = _doc(req), _body(req)
    cid = _ident("comment", b.get("id"))
    out = bridge.run_cli(["comment", "reopen", doc, cid, "--hint-file={file:hint.md}"],
                         {"hint.md": _text("the hint", b.get("hint"), 20000)})
    return {"comment": out.get("comment")}


@route("POST", "/api/docs/{doc}/comment.list")
def comment_list(req: Request) -> dict:
    doc = _doc(req, write=False)
    out = bridge.run_cli(["comment", "list", doc, "--all"])
    # a review request (0.7) is not a comment to rebuild with: the review panel shows it
    return {"comments": [c for c in out.get("comments") or [] if isinstance(c, dict) and not c.get("review")]}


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


# ---- images (2026-12-14) ----

def _where(value) -> str | None:
    if value is None or value == "":
        return None
    return _ident("where", value, WHERE)


def _upload(value) -> bytes:
    """The upload's bytes, checked before anything is written: base64, at most 10 MB, a PNG, JPEG, WebP or GIF."""
    from dockitchen import images_store
    if not isinstance(value, dict) or not isinstance(value.get("data_base64"), str):
        raise ApiError(400, "file must be {name, data_base64}")
    name = value.get("name")
    if name is not None and (not isinstance(name, str) or len(name) > 255):
        raise ApiError(400, "the file's name is not valid")
    raw = value["data_base64"]
    if len(raw) > (images_store.MAX_IMAGE_BYTES // 3 + 1) * 4 + 4:     # its decoded size is over the limit for sure
        raise ApiError(400, f"the image is larger than {images_store._mb(images_store.MAX_IMAGE_BYTES)}")
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise ApiError(400, "the file is not base64") from None
    if len(data) > images_store.MAX_IMAGE_BYTES:
        raise ApiError(400, f"the image is larger than {images_store._mb(images_store.MAX_IMAGE_BYTES)}")
    if images_store.sniff_type(data) is None:
        raise ApiError(400, "the file is not a PNG, JPEG, WebP or GIF")
    return data


def _url(value) -> str:
    """An http(s) URL on one line; the command fetches it and checks every address it resolves to is public."""
    if not isinstance(value, str) or len(value) > URL_MAX or not _URL.fullmatch(value):
        raise ApiError(400, "the URL must be an http or https address")
    # {file:...} would be swapped for a local path (with the account name) and sent to the host; {step} cannot resolve
    if _PLACEHOLDER.search(value):
        raise ApiError(400, "the URL may not hold {step} or {file:...}")
    return value


@route("POST", "/api/docs/{doc}/image.add")
def image_add(req: Request) -> dict:
    """`{target, alt, caption?, where?, file: {name, data_base64}} | {..., url}` -> `{step, path, image}`."""
    doc, b = _doc(req), _body(req)
    target = _ident("target", b.get("target"), ELEMENT)
    alt = _text("the description", b.get("alt"), ALT_MAX)
    caption = b.get("caption")
    if caption not in (None, ""):
        caption = _text("the caption", caption, CAPTION_MAX)
    where = _where(b.get("where"))
    shown = None if b.get("step") is None else _ident("step", b.get("step"))    # the draft the canvas showed
    has_file, has_url = b.get("file") is not None, b.get("url") not in (None, "")
    if has_file == has_url:
        raise ApiError(400, "give the image as a file or a URL, not both and not neither")
    files: dict[str, str | bytes] = {"alt.txt": alt}
    argv = ["add-image", doc, f"--target={target}", "--alt-file={file:alt.txt}"]
    if has_file:
        files["image.bin"] = _upload(b["file"])
        argv.append("--file={file:image.bin}")
    else:
        argv.append(f"--url={_url(b['url'])}")
    if caption:
        files["caption.txt"] = caption
        argv.append("--caption-file={file:caption.txt}")
    if where:
        argv.append(f"--where={where}")
    if shown:
        argv.append(f"--after={shown}")
    _no_live_job(doc)                   # the edit step would go on top of steps a running job is changing
    out = bridge.run_cli(argv, files, raise_on_error=False)
    if "error" in out:
        err = str(out["error"])
        # the draft changed under the canvas (the target is gone): a conflict, not a bad request
        status = 409 if out.get("code") != 2 or _NOT_IN_DRAFT.match(err) else 400
        raise ApiError(status, err)
    return {"step": out.get("step"), "path": out.get("path"), "image": out.get("image")}


@route("POST", "/api/docs/{doc}/image.remove")
def image_remove(req: Request) -> dict:
    """`{target, step?}` -> `{step, path, removed}`: take an image or a placeholder out of the draft (0.2.10)."""
    doc, b = _doc(req), _body(req)
    target = _ident("target", b.get("target"), ELEMENT)
    shown = None if b.get("step") is None else _ident("step", b.get("step"))    # the draft the canvas showed
    argv = ["remove-image", doc, f"--target={target}", *([f"--after={shown}"] if shown else [])]
    _no_live_job(doc)                   # the edit step would go on top of steps a running job is changing
    out = bridge.run_cli(argv, raise_on_error=False)
    if "error" in out:
        err = str(out["error"])
        # the draft changed under the canvas (the target is gone): a conflict, not a bad request
        raise ApiError(409 if out.get("code") != 2 or _NOT_IN_DRAFT.match(err) else 400, err)
    return {"step": out.get("step"), "path": out.get("path"), "removed": out.get("removed")}


@route("POST", "/api/docs/{doc}/slot.remove")
def slot_remove(req: Request) -> dict:
    """`{target, step?}` -> `{step, path, removed, taken}`: the Publish box's Remove the slot (0.6). A paragraph's
    slots go with their sentences (`remove-slot`); an image placeholder goes as Remove this image takes it out."""
    doc, b = _doc(req), _body(req)
    target = _ident("target", b.get("target"), ELEMENT)
    shown = None if b.get("step") is None else _ident("step", b.get("step"))    # the draft the box showed
    from dockitchen.engine import store
    from dockitchen.engine.steps import get_current
    with bridge.reads():
        cur = store.latest_document(doc, get_current(doc))
        try:
            el = cur.get(target) if cur is not None else None
        except KeyError:
            el = None
    image = el is not None and el.kind == "image"
    argv = ["remove-image" if image else "remove-slot", doc, f"--target={target}",
            *([f"--after={shown}"] if shown else [])]
    _no_live_job(doc)                   # the edit step would go on top of steps a running job is changing
    out = bridge.run_cli(argv, raise_on_error=False)
    if "error" in out:
        err = str(out["error"])
        raise ApiError(409 if out.get("code") != 2 or _NOT_IN_DRAFT.match(err) else 400, err)
    return {"step": out.get("step"), "path": out.get("path"), "removed": out.get("removed"),
            "taken": out.get("taken") or []}


@route("POST", "/api/docs/{doc}/revert")
def revert(req: Request) -> dict:
    """`{step, paragraphs?: [id], all?: true, version?, expect?: [id]}` -> `{step, reverted, settled, unsettled,
    declined, reopened}` (0.6.1): take back changes of `step` as one revert step, no model call (`dockitchen revert`).
    Only on the current version: `step` must be it (409 otherwise, and when `version`, the version the canvas read, is
    no longer current); 409 while a job runs on the document. `expect` (0.6.2): the paragraphs the canvas showed would
    go back with `paragraphs`; 409 "look again" when the revert would now take back others (the paid matching grouped
    them after the page was drawn)."""
    doc, b = _doc(req), _body(req)
    step = _ident("step", b.get("step"))
    every, paras = b.get("all"), b.get("paragraphs")
    if every is not None and not isinstance(every, bool):
        raise ApiError(400, "all must be true or false")
    if paras is not None and (not isinstance(paras, list) or len(paras) > MAX_EDITS):
        raise ApiError(400, f"paragraphs must be a list of at most {MAX_EDITS} paragraph ids")
    paras = list(dict.fromkeys(_ident("paragraph", p, ELEMENT) for p in paras or []))
    if bool(every) == bool(paras):
        raise ApiError(400, "Give the paragraphs to revert, or all: true.")
    shown = None if b.get("version") is None else _ident("step", b.get("version"))
    expect = b.get("expect")        # the paragraphs the page showed would go back: refused (409) when that changed
    if expect is not None and (every or not isinstance(expect, list) or len(expect) > MAX_EDITS):
        raise ApiError(400, f"expect must be a list of at most {MAX_EDITS} paragraph ids, with paragraphs")
    expect = list(dict.fromkeys(_ident("paragraph", p, ELEMENT) for p in expect or []))
    argv = ["revert", doc, step, *(["--all"] if every else [f"--paragraph={p}" for p in paras]),
            *[f"--expect={p}" for p in expect], *([f"--after={shown}"] if shown else [])]
    _no_live_job(doc)                   # the revert step would go on top of steps a running job is changing
    out = bridge.run_cli(argv, raise_on_error=False)
    if "error" in out:
        err = str(out["error"])
        conflict = re.search(r"not the current version|the draft changed|checked out|is not in the document|"
                             r"changed since|look again", err, re.I)
        raise ApiError(409 if conflict or out.get("code") == 1 else 400, err)
    return {k: out.get(k) for k in ("step", "path", "reverts", "reverted", "settled", "unsettled", "declined",
                                    "reopened")}


@route("POST", "/api/docs/{doc}/attribution")
def attribution_retry(req: Request) -> dict:
    """`{step}` -> `{job, status, doc, estimate_calls}` (0.6.2): match `step`'s changes to their points and comments
    again (`dockitchen attribute`), one model call. A job on no document, so it runs outside the document's busy
    lock, as the matching after a job does, under the same budgets (429 when one refuses it; the match then says
    why). 409 when attribution is off in the workspace or the step gets none, and while a matching job for the step
    is queued or running."""
    from dockitchen import attribution
    doc, b = _doc(req), _body(req)
    step = _ident("step", b.get("step"))
    with bridge.reads():
        if not attribution.enabled():
            raise ApiError(409, "Matching changes to points is off in this workspace (defaults.attribution).")
        from dockitchen import changes
        st = changes._steps(doc).get(step)
        if st is None or not attribution.wants(doc, st):
            raise ApiError(409, f"{step} applied no review points or comments: there is nothing to match.")
        live = attribution.live_job(doc, step)
        if live:                    # one paid run at a time: the queued or running job will store the match
            raise ApiError(409, f"the matching of {step} is already waiting or running (job {live}).", job=live)
    try:
        job = bridge.start_job("attribute", None, [["attribute", doc, step]], {}, 1, stop_on=1)
    except ApiError as e:
        if e.status == 429:         # the daily budget or the API cap: the match says why, and Retry stays
            from dockitchen import jobs
            attribution.fail_direct(jobs._docs_dir(bridge.root()), doc, [step], str(e.message))
        raise
    return {"job": job["job"], "status": job["status"], "doc": doc, "estimate_calls": job["estimate_calls"]}


@route("POST", "/api/docs/{doc}/image.make")
def image_make(req: Request) -> dict:
    """`{target, description, where?}`: a job of the document's image maker, its estimate the maker's `max_calls`."""
    doc, b = _doc(req), _body(req)
    target = _ident("target", b.get("target"), ELEMENT)
    description = _text("the description", b.get("description"), INSTRUCTION_MAX)
    where = _where(b.get("where"))
    shown = None if b.get("step") is None else _ident("step", b.get("step"))    # the draft the canvas showed
    from dockitchen.engine import runner
    from dockitchen.engine.steps import get_current
    with bridge.reads():
        if shown and shown != get_current(doc):
            raise ApiError(409, f"the draft changed: {shown} is not the current version; reload it and try again")
        maker = runner.image_maker_for(doc)
        if maker is None:
            raise ApiError(400, "this document has no image maker")
        maker = _ident("image maker", maker, NAME)      # checked before it goes anywhere, the estimate included
        calls = runner.plugin_max_calls(maker)
    # `make-image` resolves the maker again, takes the scope and the default `where` from the target and adds the step
    return _job("image.make", doc, [["make-image", doc, f"--target={target}", *([f"--where={where}"] if where else []),
                                     *([f"--after={shown}"] if shown else []), "--body-file={file:description.md}"],
                                    ["run", doc, "{step}"]], {"description.md": description}, calls)
