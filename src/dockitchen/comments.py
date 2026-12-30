"""Comments and requests as files (Step 2.4, Design calls 6 and 8): `dockitchen comment add|list|resolve|reply`.

One file per comment, `<docs>/<doc>/comments/<id>.yaml`, keys in this order: `kind` (comment|request), `id`, `author`,
`step`, `target`, `anchor_quote`, `status` (open|resolved), `assignees`, `mentions`, `thread_parent`, `due`,
`created_at`, `body`, then `resolved_by`, `resolved_at`, `note` once resolved, and `outcome` (0.6.1): `declined` when
the person kept the old text instead (a revert of the change it asked for, or `comment resolve --outcome declined`), or
`done`. Then `hint`, `reopened_by`, `reopened_at` (0.6.2) once someone asked to try a resolved comment again
(`comment reopen`, the app's "Try again…"): the comment is open again, and the next rebuild reads the hint, what to do
differently, with its body. Then `review` (0.7) on a review request: a request for a human review before
publishing (human_review.py), `{to, settings?, reviewer_name?, answer?, step?, moved_from?}`. A key whose value is
None is left out.
A request is a comment with at least one assignee (the spec's `from` is `author`, its `to` is `assignees`).

The id is `c<YYYYmmdd-HHMMSS>-<user>` in UTC, with `-2`, `-3`, ... when that id is taken in the workspace: the author
is part of the id, so two people writing in the same second on two clones never pick the same file.

Every change commits its one file, and only it, in both sync modes: a record of who said what is the point. With
`git.sync: auto` the command pulls first (gitsync.before_change) and pushes after (gitsync.after_commit). Comments live
beside a document's recipe, never under `recipe/`, `build/` or `steps/`, and nothing reads them into a prompt, a
template snapshot or a step's inputs: adding one changes no replay.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Optional, Sequence

import yaml

from dockitchen import gitsync, identity, jsonout
from dockitchen.engine import memo

DIR = "comments"
KINDS = ("comment", "request")
STATUSES = ("open", "resolved")
OUTCOMES = ("done", "declined")      # a resolved comment's outcome (0.6.1); none: resolved as asked
MAX_BODY = 20000
MAX_QUOTE = 500
ID_RE = re.compile(r"^c[0-9]{8}-[0-9]{6}-[a-z0-9]{1,16}(-[0-9]+)?\Z")      # \Z, not `$`: no trailing newline
TARGET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
DUE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
MENTION_RE = re.compile(r"(?<![A-Za-z0-9_.@])@([A-Za-z0-9][A-Za-z0-9._-]*)")
STAMP = "%Y%m%d-%H%M%S"


def _bad(text: str) -> Exception:
    from dockitchen.engine.cli import BadInput
    return BadInput(text)


@dataclass
class Comment:
    kind: str
    id: str
    author: str
    step: str
    target: Optional[str]
    anchor_quote: Optional[str]
    status: str
    assignees: list[str]
    mentions: list[str]
    thread_parent: Optional[str]
    due: Optional[str]
    created_at: str
    body: str
    resolved_by: Optional[str] = None
    resolved_at: Optional[str] = None
    note: Optional[str] = None
    outcome: Optional[str] = None
    hint: Optional[str] = None
    reopened_by: Optional[str] = None
    reopened_at: Optional[str] = None
    review: Optional[dict] = None       # a review request's own keys (human_review.py, 0.7)

    def to_dict(self) -> dict:
        """The file's keys in Design call 6's order; None values left out."""
        return {f.name: getattr(self, f.name) for f in fields(self) if getattr(self, f.name) is not None}

    @classmethod
    def from_dict(cls, data: dict) -> "Comment":
        known = {f.name for f in fields(cls)}
        kw = {k: v for k, v in data.items() if k in known}
        for k in ("target", "anchor_quote", "thread_parent", "due", "resolved_by", "resolved_at", "note", "outcome",
                  "hint", "reopened_by", "reopened_at", "review"):
            kw.setdefault(k, None)
        for k, v in kw.items():
            if k == "review":
                kw[k] = dict(v) if isinstance(v, dict) else None
            elif k in ("assignees", "mentions"):
                kw[k] = [str(x) for x in (v or [])]
            elif isinstance(v, (dt.date, dt.datetime)):     # a hand-edited file: an unquoted date or time
                kw[k] = v.isoformat()
            elif v is not None and not isinstance(v, str):
                kw[k] = str(v)
        return cls(**kw)


# -- files ----------------------------------------------------------------------------------------------------------

class _Dumper(yaml.SafeDumper):
    """Multi-line strings as `|` blocks, so a comment file reads like the comment."""


def _str(dumper: yaml.SafeDumper, s: str):
    return dumper.represent_scalar("tag:yaml.org,2002:str", s, style="|" if "\n" in s else None)


_Dumper.add_representer(str, _str)


def dumps(c: Comment) -> str:
    """The file's text. Any body round-trips exactly: when the readable form would not (PyYAML falls back from a
    block for some text, but not every case), the plain quoted form is used, then the escaped ASCII form (U+0085,
    a line break to YAML, survives only escaped). BadInput when none does."""
    data = c.to_dict()
    for text in (yaml.dump(data, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=4096),
                 yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
                 yaml.safe_dump(data, sort_keys=False, allow_unicode=False)):    # escapes: U+0085 and friends
        if yaml.safe_load(text) == data:      # a check of a text just made: not cached
            return text
    raise _bad("the text cannot be kept exactly in a comment file (an unusual character); remove it and retry")


def _doc_root(doc: str) -> Path:
    from dockitchen.engine.config import doc_paths
    return doc_paths(doc).root


def _require_doc(doc: str) -> None:
    from dockitchen.engine.cli import _require_doc as require
    if not doc or "/" in doc or "\\" in doc or doc.startswith("."):
        raise _bad(f"bad document name {doc!r}")
    require(doc)


def path(doc: str, id: str) -> Path:
    return _doc_root(doc) / DIR / f"{id}.yaml"


def _check_id(id: str) -> None:
    if not ID_RE.match(id or ""):
        raise _bad(f"bad comment id {id!r}: expected c<YYYYmmdd>-<HHMMSS>-<user>[-N]")


def _load(p: Path) -> Comment:
    data = memo.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data.get("id"):
        raise ValueError("not a comment file")
    return Comment.from_dict(data)


def get(doc: str, id: str) -> Comment:
    """The comment `id` of `doc`; BadInput when there is none."""
    _check_id(id)
    p = path(doc, id)
    if not p.is_file():
        raise _bad(f"no comment {id} on {doc}")
    return _load(p)


def _docs_with_comments() -> list[str]:
    from dockitchen.engine.config import docs_root
    root = docs_root()
    if not root.is_dir():
        return []
    return sorted(d.name for d in root.iterdir() if (d / DIR).is_dir())


def list_comments(doc: Optional[str] = None, *, status: str = "open", assigned_to: Optional[str] = None,
                  kind: Optional[str] = None) -> list[Comment]:
    """The comments of `doc` (every document when None), oldest first. `status`: open, resolved or all. A file that
    cannot be read is skipped with a warning."""
    if status not in (*STATUSES, "all"):
        raise _bad(f"status must be open, resolved or all, got {status!r}")
    who = identity.normalize(assigned_to) if assigned_to is not None else None
    out = []
    for d in ([doc] if doc else _docs_with_comments()):
        folder = _doc_root(d) / DIR
        for p in sorted(folder.glob("c*.yaml")) if folder.is_dir() else []:
            try:
                c = _load(p)
            except Exception as e:  # noqa: BLE001 - one broken file must not hide the others
                jsonout.warn(f"{d}: cannot read {DIR}/{p.name}: {type(e).__name__}: {' '.join(str(e).split())}")
                continue
            if status != "all" and c.status != status:
                continue
            if who is not None and who not in c.assignees:
                continue
            if kind is not None and c.kind != kind:
                continue
            out.append((d, c))
    out.sort(key=lambda dc: (dc[1].created_at, dc[1].id))
    return [c for _, c in out]


def doc_of(c: Comment) -> Optional[str]:
    """The document a listed comment belongs to (its file's folder)."""
    for d in _docs_with_comments():
        if path(d, c.id).is_file():
            return d
    return None


# -- making ---------------------------------------------------------------------------------------------------------

def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def _taken(id: str) -> bool:
    from dockitchen.engine.config import docs_root
    root = docs_root()
    return root.is_dir() and any((d / DIR / f"{id}.yaml").exists() for d in root.iterdir() if d.is_dir())


def new_id(user: str, now: Optional[dt.datetime] = None) -> str:
    """`c<YYYYmmdd-HHMMSS>-<user>` (UTC), then `-2`, `-3`, ... while that id is taken in the workspace."""
    who = identity.normalize(user) or "user"
    base = f"c{(now or _now()).astimezone(dt.timezone.utc).strftime(STAMP)}-{who}"
    cid, n = base, 1
    while _taken(cid):
        n += 1
        cid = f"{base}-{n}"
    return cid


def mentions(body: str) -> list[str]:
    """The `@name` tokens of `body`, normalized (identity.normalize), each once, in order."""
    out: list[str] = []
    for m in MENTION_RE.finditer(body):
        name = identity.normalize(m.group(1))
        if name and name not in out:
            out.append(name)
    return out


def _names(values: Sequence[str]) -> list[str]:
    out: list[str] = []
    for v in values:
        for part in str(v).split(","):
            if not part.strip():
                continue
            name = identity.normalize(part)
            if not name:
                raise _bad(f"bad assignee {part.strip()!r}: a name needs letters or digits")
            if name not in out:
                out.append(name)
    return out


def _known_step(doc: str, step: str) -> bool:
    from dockitchen.engine.heads import SEED
    from dockitchen.engine.steps import list_steps
    return step == SEED or step in {s.id for s in list_steps(doc)}


def _check_body(body: str) -> None:
    if not isinstance(body, str) or not body.strip():
        raise _bad("the body is empty")
    if len(body) > MAX_BODY:
        raise _bad(f"the body has {len(body)} characters; at most {MAX_BODY}")


def _build(doc: str, body: str, *, kind: str = "comment", step: Optional[str] = None, target: Optional[str] = None,
           quote: Optional[str] = None, assignees: Sequence[str] = (), due: Optional[str] = None,
           parent: Optional[str] = None, review: Optional[dict] = None) -> Comment:
    from dockitchen.engine import heads
    _require_doc(doc)
    if kind not in KINDS:
        raise _bad(f"kind must be comment or request, got {kind!r}")
    _check_body(body)
    if quote is not None and len(quote) > MAX_QUOTE:
        raise _bad(f"the quote has {len(quote)} characters; at most {MAX_QUOTE}")
    if quote is not None and not quote.strip():
        quote = None
    if target is not None and not TARGET_RE.match(target):
        raise _bad(f"bad target {target!r}: an element id such as p3")
    who = _names(assignees)
    if kind == "request" and not who:
        raise _bad("a request needs at least one assignee (--assign NAME)")
    if due is not None:
        if kind != "request":
            raise _bad("--due is for requests (--request --assign NAME)")
        try:
            if not DUE_RE.match(due):
                raise ValueError
            dt.date.fromisoformat(due)
        except ValueError:
            raise _bad(f"bad due date {due!r}: expected YYYY-MM-DD") from None
    if step is None:
        step = heads.shown_step(doc, heads.main(doc))
    elif parent is None and not _known_step(doc, step):     # a reply keeps its parent's step, even a pruned one
        raise _bad(f"no step {step!r} in {doc} (dockitchen status {doc})")
    if parent is not None:
        get(doc, parent)
    author = identity.user()
    if review is not None:          # a request for a human review before publishing (human_review.py, 0.7)
        from dockitchen import human_review
        if kind != "request" or parent is not None:
            raise _bad("--review is for a request (--request --assign NAME)")
        review = human_review.check_ask(doc, author, who, review)
    now = _now()
    return Comment(kind=kind, id=new_id(author, now), author=author, step=step, target=target, anchor_quote=quote,
                   status="open", assignees=who, mentions=mentions(body), thread_parent=parent, due=due,
                   created_at=now.isoformat(), body=body, review=review)


def message(doc: str, c: Comment, action: str) -> str:
    """The commit message: `add` (a comment or a request), `reply`, `resolve`, `reopen` (an Undo of a decline) or
    `try-again` (reopened with a hint, 0.6.2)."""
    if action == "try-again":
        return f"Try {c.id} again on {doc}"
    if action == "resolve":
        return f"{'Decline' if c.outcome == 'declined' else 'Resolve'} {c.id} on {doc}"
    if action == "reopen":
        return f"Undo the decline of {c.id} on {doc}"
    if action == "reply":
        return f"Reply {c.id} to {c.thread_parent} on {doc}"
    if c.kind == "request" and c.review:
        return f"Ask {', '.join(c.assignees)} to review {doc} ({c.id})"
    if c.kind == "request":
        return f"Request {c.id} on {doc} for {', '.join(c.assignees)}"
    return f"Comment {c.id} on {doc}"


def _top(doc: str) -> Optional[Path]:
    root = _doc_root(doc)
    p = gitsync._run(root if root.is_dir() else root.parent, "rev-parse", "--show-toplevel")
    return Path(p.stdout.strip()).resolve() if p.returncode == 0 and p.stdout.strip() else None


def _mode(doc: str) -> str:
    """The document's sync mode: the workspace file's at or above its folder (Design call 9)."""
    return gitsync.sync_mode(_doc_root(doc))


def _pull(doc: str) -> None:
    """With git.sync auto, pull before reading or writing (BadInput when it fails)."""
    top = _top(doc)
    if top is None:
        return
    try:
        gitsync.before_change(top, mode=_mode(doc))
    except gitsync.SyncError as e:
        raise _bad(str(e)) from None


def _put_back(p: Path, old: Optional[bytes]) -> None:
    """The comment file as it was before this command (`old` None: there was none)."""
    if old is None:
        p.unlink(missing_ok=True)
    else:
        p.write_bytes(old)


def save(doc: str, c: Comment, message: str, *, pulled: bool = False) -> Optional[str]:
    """Write the comment's file (saying `comment <id> on <doc> (<step>)`) and commit exactly it (pulling first and
    pushing after with git.sync auto); the new commit's sha, or None when the document is not in a git repo (said in
    one line). When the commit fails the file is put back as it was, and the command fails."""
    top = _top(doc)
    with gitsync.lock(top):
        return _save(doc, c, message, top, pulled)


def _save(doc: str, c: Comment, message: str, top: Optional[Path], pulled: bool) -> Optional[str]:
    if top is not None and not pulled:
        _pull(doc)
    p = path(doc, c.id)
    p.parent.mkdir(parents=True, exist_ok=True)
    old = p.read_bytes() if p.is_file() else None
    p.write_text(dumps(c), encoding="utf-8")
    print(f"comment {c.id} on {doc} ({c.step})")
    if top is None:
        print(f"{_doc_root(doc)} is not in a git repo; not committed")
        return None
    try:
        sha = gitsync.commit(top, [(p.parent.resolve() / p.name).relative_to(top).as_posix()], message)
    except gitsync.SyncError as e:
        _put_back(p, old)       # no file left behind that the next step command would refuse on
        raise _bad(str(e)) from None
    print(f"committed {sha[:7]}")
    gitsync.after_commit(top, sha, mode=_mode(doc))
    return sha


def _locked(doc: str):
    """The clone's sync lock (gitsync.lock), held from the pull to the push: a step command's commit in the same clone
    never meets this comment's file half-written or in git's index."""
    return gitsync.lock(_top(doc))


def _add(doc: str, body: str, **kw) -> tuple[Comment, Optional[str]]:
    _require_doc(doc)
    with _locked(doc):
        _pull(doc)
        c = _build(doc, body, **kw)
        sha = save(doc, c, message(doc, c, "reply" if c.thread_parent else "add"), pulled=True)
    return _told(doc, c, sha)


def _told(doc: str, c: Comment, sha: Optional[str]) -> tuple[Comment, Optional[str]]:
    from dockitchen import notify
    notify.comment_events(doc, c)       # after the file is saved and committed; a failed send is a warning
    return c, sha


def add(doc: str, body: str, *, kind: str = "comment", step: Optional[str] = None, target: Optional[str] = None,
        quote: Optional[str] = None, assignees: Sequence[str] = (), due: Optional[str] = None,
        parent: Optional[str] = None, review: Optional[dict] = None) -> Comment:
    """Add a comment (or, with kind `request`, a request; with `review`, a review request) to `doc`, write its file and
    commit it."""
    return _add(doc, body, kind=kind, step=step, target=target, quote=quote, assignees=assignees, due=due,
                parent=parent, review=review)[0]


def _reply(doc: str, parent_id: str, body: str) -> tuple[Comment, Optional[str]]:
    _require_doc(doc)
    _check_id(parent_id)
    with _locked(doc):
        _pull(doc)
        parent = get(doc, parent_id)
        c = _build(doc, body, step=parent.step, target=parent.target, parent=parent_id)
        sha = save(doc, c, message(doc, c, "reply"), pulled=True)
    return _told(doc, c, sha)


def reply(doc: str, parent_id: str, body: str) -> Comment:
    """Reply to comment `parent_id`: a comment on the same step and target, threaded under it."""
    return _reply(doc, parent_id, body)[0]


def _resolve(doc: str, id: str, note: Optional[str] = None,
             outcome: Optional[str] = None) -> tuple[Comment, Optional[str]]:
    _require_doc(doc)
    _check_id(id)
    if note is not None:
        if len(note) > MAX_BODY:
            raise _bad(f"the note has {len(note)} characters; at most {MAX_BODY}")
        note = note if note.strip() else None
    if outcome is not None and outcome not in OUTCOMES:
        raise _bad(f"outcome must be {' or '.join(OUTCOMES)}, got {outcome!r}")
    with _locked(doc):
        _pull(doc)
        c = get(doc, id)
        _not_review(doc, c)
        if c.status == "resolved":
            if outcome is None or outcome == c.outcome:
                raise _bad(f"{id} on {doc} is already resolved (by {c.resolved_by} at {c.resolved_at})")
            # a resolved comment declined afterwards (its change reverted): the resolution stays, the outcome changes
            c.outcome, c.note = outcome, note if note is not None else c.note
        else:
            c.status, c.resolved_by, c.resolved_at, c.note = "resolved", identity.user(), _now().isoformat(), note
            c.outcome, c.hint = outcome, None       # a hint is for the rebuild that resolves it, never brought back
        return c, save(doc, c, message(doc, c, "resolve"), pulled=True)


def _not_review(doc: str, c: Comment) -> None:
    """A review request is answered (accept, changes) or cancelled with `human-review`, never resolved by hand."""
    if c.review:
        raise _bad(f"{c.id} on {doc} is a review request: answer it with dockitchen human-review {doc} {c.id} "
                   f"accept|changes, or cancel it (human-review ... cancel)")


def resolve(doc: str, id: str, note: Optional[str] = None, outcome: Optional[str] = None) -> Comment:
    """Mark comment `id` resolved, recording who and when (and the note and the outcome), and commit it. A resolved
    comment takes a new outcome (`declined`) and keeps its resolution."""
    return _resolve(doc, id, note, outcome)[0]


def decline(doc: str, id: str) -> Optional[Comment]:
    """A revert kept the old text a resolved comment had changed (0.6.1): it is declined. None when it already was."""
    c = get(doc, id)
    if c.outcome == "declined" or c.review:         # a review request is never declined by a revert (0.7)
        return None
    return _resolve(doc, id, None, "declined")[0]


def undecline(doc: str, id: str) -> Optional[Comment]:
    """An Undo of that revert: the comment is resolved as it was, with no outcome. None when it was not declined."""
    _require_doc(doc)
    _check_id(id)
    with _locked(doc):
        _pull(doc)
        c = get(doc, id)
        if c.outcome != "declined" or c.review:
            return None
        c.outcome = None
        save(doc, c, message(doc, c, "reopen"), pulled=True)
        return c


def _reopen(doc: str, id: str, hint: str) -> tuple[Comment, Optional[str]]:
    _require_doc(doc)
    _check_id(id)
    if not isinstance(hint, str) or not hint.strip():
        raise _bad("the hint is empty: say what to do differently this time")
    if len(hint) > MAX_BODY:
        raise _bad(f"the hint has {len(hint)} characters; at most {MAX_BODY}")
    with _locked(doc):
        _pull(doc)
        c = get(doc, id)
        _not_review(doc, c)
        if c.thread_parent:
            raise _bad(f"{id} on {doc} is a reply; try its comment {c.thread_parent} again instead")
        if c.status != "resolved":
            raise _bad(f"{id} on {doc} is open: a rebuild applies it as it is (add a reply to say more)")
        c.status, c.resolved_by, c.resolved_at, c.note, c.outcome = "open", None, None, None, None
        c.hint, c.reopened_by, c.reopened_at = hint, identity.user(), _now().isoformat()
        return c, save(doc, c, message(doc, c, "try-again"), pulled=True)


def reopen(doc: str, id: str, hint: str) -> Comment:
    """"Try again…" (0.6.2): open the resolved comment `id` again with `hint`, what to do differently, recording who and
    when, and commit it. The next rebuild applies it with the hint. Its earlier resolution stays in git's history."""
    return _reopen(doc, id, hint)[0]


TRY_AGAIN = "This was tried before and was not right. This time: "


def instruction(body: str, hint: Optional[str]) -> str:
    """A comment's request as a rebuild's revise step reads it: its body, then its hint when it was tried again."""
    text = str(body or "").strip()
    if hint and str(hint).strip():
        text += "\n" + TRY_AGAIN + str(hint).strip()
    return text


# -- command line ---------------------------------------------------------------------------------------------------

def line(doc: str, c: Comment) -> str:
    first = " ".join(c.body.split())[:60]
    return f"{c.id}  {doc}  {c.step}  {c.kind}  {c.status}  {c.author}: {first}"


def _body(args) -> str:
    if (args.body is None) == (args.body_file is None):
        raise _bad("give the text with --body or --body-file (one of them)")
    if args.body is not None:
        return args.body
    try:
        return Path(args.body_file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise _bad(f"cannot read --body-file {args.body_file}: {e}") from None


def _done(doc: str, c: Comment, sha: Optional[str]) -> int:
    jsonout.put(comment=c.to_dict(), commit=sha)
    return 0


def _review(args) -> Optional[dict]:
    """`--review --to DEST [--set key=value ...] [--reviewer-name TEXT]`: a review request's mapping, else None."""
    if not getattr(args, "review", False):
        if args.to or args.set or args.reviewer_name:
            raise _bad("--to, --set and --reviewer-name are for a review request: add --review")
        return None
    settings = {}
    for kv in args.set or []:
        key, sep, value = str(kv).partition("=")
        if not sep or not key.strip():
            raise _bad(f"--set wants key=value, got {kv!r}")
        settings[key.strip()] = value
    out = {"to": args.to}
    if settings:
        out["settings"] = settings
    if args.reviewer_name:
        out["reviewer_name"] = args.reviewer_name
    return out


def cmd_add(args) -> int:
    if args.assign and not args.request:
        raise _bad("--assign is for requests: add --request")
    c, sha = _add(args.doc, _body(args), kind="request" if args.request else "comment", step=args.step,
                  target=args.target, quote=args.quote, assignees=args.assign or (), due=args.due,
                  review=_review(args))
    return _done(args.doc, c, sha)


def cmd_reply(args) -> int:
    c, sha = _reply(args.doc, args.id, _body(args))
    return _done(args.doc, c, sha)


def cmd_resolve(args) -> int:
    c, sha = _resolve(args.doc, args.id, args.note, getattr(args, "outcome", None))
    return _done(args.doc, c, sha)


def cmd_reopen(args) -> int:
    if (args.hint is None) == (args.hint_file is None):
        raise _bad("give the hint with --hint or --hint-file (one of them)")
    hint = args.hint
    if hint is None:
        try:
            hint = Path(args.hint_file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise _bad(f"cannot read --hint-file {args.hint_file}: {e}") from None
    c, sha = _reopen(args.doc, args.id, hint)
    return _done(args.doc, c, sha)


def cmd_list(args) -> int:
    status = "all" if args.all else "resolved" if args.resolved else "open"
    if args.doc:
        _require_doc(args.doc)
    if args.assigned_to == "me":        # the person running this (an agent's "what waits for me", 0.7)
        args.assigned_to = identity.user()
    found = list_comments(args.doc, status=status, assigned_to=args.assigned_to,
                          kind="request" if args.requests or args.reviews else None)
    if args.reviews:                # review requests only (human_review.py)
        found = [c for c in found if c.review]
    rows = []
    for c in found:
        d = args.doc or doc_of(c) or "?"
        print(line(d, c))
        rows.append({"doc": d, **c.to_dict()})
    if not found:
        print("no comments" if status == "all" else f"no {status} comments")
    jsonout.put(comments=rows)
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("comment", help="comments and requests on a document, kept as files: add | list | resolve | "
                                       "reply | reopen")
    cs = p.add_subparsers(dest="ccmd", required=True)

    def body_args(q):
        q.add_argument("--body", help="the text")
        q.add_argument("--body-file", metavar="F", help="read the text from this file")

    q = cs.add_parser("add", help="add a comment, or a request (--request --assign NAME)")
    q.add_argument("doc")
    body_args(q)
    q.add_argument("--step", help="the step it is about (default: the step main shows)")
    q.add_argument("--target", metavar="ID", help="the element it is about, such as p3")
    q.add_argument("--quote", help="the words it is about (at most 500 characters)")
    q.add_argument("--request", action="store_true", help="a request: someone is asked to act (needs --assign)")
    q.add_argument("--assign", action="append", metavar="NAME", help="who the request is for (repeatable)")
    q.add_argument("--due", metavar="YYYY-MM-DD", help="when a request is due")
    q.add_argument("--review", action="store_true", help="a request for a human review before publishing: holds a live "
                   "publish until the reviewer accepts it (needs --request, one --assign and --to)")
    q.add_argument("--to", metavar="DESTINATION", help="a review request: the destination it is for")
    q.add_argument("--set", action="append", metavar="KEY=VALUE", help="a review request: a publish setting the author "
                   "means to publish with (slug, title, description, tags, ...; repeatable)")
    q.add_argument("--reviewer-name", metavar="TEXT", help="a review request: the reviewer's name, to show")
    q.set_defaults(fn=cmd_add)

    q = cs.add_parser("list", help="list open comments (of one document, or every one)")
    q.add_argument("doc", nargs="?")
    which = q.add_mutually_exclusive_group()
    which.add_argument("--all", action="store_true", help="open and resolved")
    which.add_argument("--resolved", action="store_true", help="resolved only")
    q.add_argument("--assigned-to", metavar="NAME", help="only requests for this person")
    q.add_argument("--requests", action="store_true", help="only requests")
    q.add_argument("--reviews", action="store_true", help="only review requests (human review before publishing)")
    q.set_defaults(fn=cmd_list)

    q = cs.add_parser("resolve", help="mark a comment resolved")
    q.add_argument("doc")
    q.add_argument("id")
    q.add_argument("--note", help="how it was resolved")
    q.add_argument("--outcome", choices=OUTCOMES, help="declined: the person kept the old text instead (a resolved "
                   "comment takes it too); done: made as asked")
    q.set_defaults(fn=cmd_resolve)

    q = cs.add_parser("reply", help="reply to a comment")
    q.add_argument("doc")
    q.add_argument("id")
    body_args(q)
    q.set_defaults(fn=cmd_reply)

    q = cs.add_parser("reopen", help="try a resolved comment again, with a hint: what to do differently")
    q.add_argument("doc")
    q.add_argument("id")
    q.add_argument("--hint", help="what to do differently this time")
    q.add_argument("--hint-file", metavar="F", help="read the hint from this file")
    q.set_defaults(fn=cmd_reopen)
