"""Claims (Step 2.4, Design calls 7 and 8): `dockitchen claim|unclaim|claims`.

A claim says "I am working on this document": `.claims/<doc>.yaml` at the workspace root, with `who`, `since`, `note`
and `expires` (UTC ISO times; 24 hours by default). One claim per document. Claiming and unclaiming commit their one
file, in both sync modes; with `git.sync: auto` they pull first and push after. When the push is rejected because
someone else changed the same claim file meanwhile, the local claim commit is taken back (so `git pull` fast-forwards)
and the command exits 2: "claim not pushed: someone else changed .claims/<doc>.yaml; git pull, then dockitchen claims".

A step-making command on a document someone else holds an unexpired claim on warns (`check`, called by
engine/stepcmd.before) and runs as usual; with the global `--respect-claims` (or `DOCKITCHEN_RESPECT_CLAIMS=1`, which
child processes inherit) it refuses with exit 2 before writing anything. The check reads only the local `.claims/`
folder: no network. Expired claims are ignored there and listed as expired by `dockitchen claims`. Who is compared
after identity.normalize, as comments derive their author: `identity.user()` is the first word of git's user.name, so
two people named alike are one claimant unless each sets $DOCKITCHEN_USER. Claims are never read into a prompt or a
step's inputs.
"""
from __future__ import annotations

import datetime as dt
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml

from dockitchen import gitsync, identity, jsonout
from dockitchen.engine import memo

DIR = ".claims"
ENV_RESPECT = "DOCKITCHEN_RESPECT_CLAIMS"
DEFAULT_HOURS = 24.0
MAX_HOURS = 24.0 * 365
MAX_NOTE = 500
DOC_RE = re.compile(r"^[a-z0-9][a-z0-9-]*\Z")      # \Z: `$` would let a trailing newline in
KEYS = ("who", "since", "note", "expires")


class ClaimError(Exception):
    """A claim someone else holds, or a claim change that could not be pushed."""


class _Held(ClaimError):
    """Someone else holds an unexpired claim (the command line adds how to take it over)."""


def _bad(text: str) -> Exception:
    from dockitchen.engine.cli import BadInput
    return BadInput(text)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


TIME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-9]{2})?$")


def _time(value: str) -> dt.datetime:
    """A claim's time, read the same on every Python (3.10's fromisoformat takes less than 3.11's): only
    `YYYY-MM-DDTHH:MM:SS[.ffffff](+HH:MM|Z)`; ValueError for anything else."""
    text = str(value).strip()
    if not TIME_RE.match(text):
        raise ValueError(f"not a time: {text[:40]!r}")
    t = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return t if t.tzinfo is not None else t.replace(tzinfo=dt.timezone.utc)


@dataclass
class Claim:
    doc: str
    who: str
    since: str
    note: str
    expires: str

    def expired(self, now: Optional[dt.datetime] = None) -> bool:
        """Is `expires` past (or unreadable)? `now` defaults to the current UTC time."""
        try:
            return _time(self.expires) <= (now or _now())
        except ValueError:
            return True

    def to_dict(self) -> dict:
        """The file's keys, in order."""
        return {"who": self.who, "since": self.since, "note": self.note, "expires": self.expires}


def respected() -> bool:
    """Do step-making commands refuse a document someone else claimed ($DOCKITCHEN_RESPECT_CLAIMS)?"""
    return os.environ.get(ENV_RESPECT, "").strip().lower() not in ("", "0", "false", "no", "off")


# -- files ----------------------------------------------------------------------------------------------------------

def _root() -> Path:
    from dockitchen.workspace import settings
    return Path(settings().root)


def _check_doc(doc: str) -> None:
    if not DOC_RE.match(doc or ""):
        raise _bad(f"bad document name {doc!r}: use lowercase letters, digits and dashes")


def path(doc: str) -> Path:
    """`<root>/.claims/<doc>.yaml`."""
    _check_doc(doc)
    return _root() / DIR / f"{doc}.yaml"


def _text(value) -> str:
    if isinstance(value, (dt.date, dt.datetime)):       # a hand-edited file: an unquoted time
        return value.isoformat()
    return "" if value is None else str(value)


def _load(doc: str, p: Path) -> Claim:
    data = memo.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not identity.normalize(_text(data.get("who"))):
        raise ValueError("not a claim file (no who)")
    return Claim(doc=doc, who=identity.normalize(_text(data.get("who"))), since=_text(data.get("since")),
                 note=_text(data.get("note")), expires=_text(data.get("expires")))


def get(doc: str) -> Optional[Claim]:
    """The claim on `doc` (expired or not), or None. A file that cannot be read raises ValueError."""
    p = path(doc)
    return _load(doc, p) if p.is_file() else None


def all_claims() -> list[Claim]:
    """Every claim in the workspace, by document; an unreadable file is skipped with a warning."""
    folder = _root() / DIR
    out = []
    for p in sorted(folder.glob("*.yaml")) if folder.is_dir() else []:
        if not DOC_RE.match(p.stem):
            continue
        try:
            out.append(_load(p.stem, p))
        except Exception as e:  # noqa: BLE001 - one broken file must not hide the others
            jsonout.warn(f"cannot read {DIR}/{p.name}: {type(e).__name__}: {' '.join(str(e).split())}")
    return out


def holder(doc: str) -> Optional[str]:
    """Who holds an unexpired claim on `doc` (None: nobody, or the file cannot be read). Never raises."""
    try:
        c = get(doc)
    except Exception:  # noqa: BLE001 - a list must not stop at a bad name or file
        return None
    return c.who if c is not None and not c.expired() else None


def _says(c: Claim) -> str:
    note = " ".join(c.note.split())
    return f"{c.doc} is claimed by {c.who} until {c.expires}" + (f": {note}" if note else "")


def check(doc: str) -> Optional[str]:
    """A message when someone other than identity.user() holds an unexpired claim on `doc`, else None. Reads the
    local `.claims/` folder only; outside a workspace, for a bad name or an unreadable file it says nothing."""
    try:
        c = get(doc)
    except Exception:  # noqa: BLE001 - a claim check never stops a command by itself failing
        return None
    if c is None or c.expired() or c.who == identity.user():
        return None
    return _says(c)


# -- git ------------------------------------------------------------------------------------------------------------

def _top(root: Path) -> Optional[Path]:
    p = gitsync._run(root, "rev-parse", "--show-toplevel")
    return Path(p.stdout.strip()).resolve() if p.returncode == 0 and p.stdout.strip() else None


def _mode() -> str:
    """The claims' sync mode: the workspace file's at or above the workspace root (Design call 9)."""
    return gitsync.sync_mode(_root())


def _pull(top: Optional[Path]) -> None:
    if top is None:
        return
    try:
        gitsync.before_change(top, mode=_mode())
    except gitsync.SyncError as e:
        raise _bad(str(e)) from None


def _theirs_changed(top: Path, rel: str) -> bool:
    """Did the upstream change `rel` since it and HEAD parted? It fetches first: push_own's pull --rebase does not
    fetch when other changes are in the way."""
    up = gitsync._upstream(top)
    if up is None:
        return False
    gitsync._run(top, "fetch", "-q", up[0])
    return gitsync._run(top, "diff", "--quiet", "HEAD...@{u}", "--", rel).returncode == 1


def _take_back(top: Path, sha: str, rel: str) -> bool:
    """Undo our own unpushed claim commit (it changed only the claim file), so `git pull` fast-forwards: the branch
    moves back one commit and only the claim path is put back as it was there, in the index and on disk. Every other
    staged or unstaged change stays as it is. False (nothing undone) when HEAD is no longer `sha` or git refuses."""
    if gitsync._run(top, "rev-parse", "HEAD").stdout.strip() != sha:
        return False
    parent = f"{sha}~1"
    if gitsync._run(top, "reset", "-q", "--soft", parent).returncode != 0:
        return False
    gitsync._run(top, "reset", "-q", parent, "--", rel)        # the claim path's index entry as in the parent
    if gitsync._run(top, "cat-file", "-e", f"{parent}:{rel}").returncode == 0:
        gitsync._run(top, "checkout", parent, "--", rel)
    else:
        (top / rel).unlink(missing_ok=True)
    return True


def _put_back(p: Path, old: Optional[bytes]) -> None:
    """The claim file as it was before this command (`old` None: there was none)."""
    if old is None:
        p.unlink(missing_ok=True)
    else:
        p.write_bytes(old)


def _record(doc: str, message: str, verb: str, old: Optional[bytes]) -> Optional[str]:
    """Commit the claim file (written or removed) alone, then push with git.sync auto. The sha, or None when the
    workspace is not in a git repo or nothing changed (said in one line). When the commit fails the file is put back
    as it was (`old`), so no claim is left that nobody else can see."""
    root = _root()
    p = path(doc)
    top = _top(root)
    if top is None:
        print(f"{root} is not in a git repo; not committed")
        return None
    rel = (p.parent.resolve() / p.name).relative_to(top).as_posix()
    if not gitsync._run(top, "status", "--porcelain", "--", rel).stdout.strip():
        print("nothing changed; not committed")
        return None
    try:
        sha = gitsync.commit(top, [rel], message)
    except gitsync.SyncError as e:
        _put_back(p, old)
        raise _bad(str(e)) from None
    print(f"committed {sha[:7]}")
    if _mode() != "auto":
        jsonout.put(pushed=False)
        return sha
    out = gitsync.push_own(top, sha)
    jsonout.put(pushed=out["pushed"])
    if out["pushed"]:
        print(f"pushed {sha[:7]}")
        return sha
    if _theirs_changed(top, rel):
        if _take_back(top, sha, rel):
            raise ClaimError(f"{verb} not pushed: someone else changed {DIR}/{doc}.yaml; git pull, then dockitchen "
                             f"claims")
        raise ClaimError(f"{verb} not pushed: someone else changed {DIR}/{doc}.yaml, and the {verb} commit {sha[:7]} "
                         f"is still local; resolve it in {top} (git status), then dockitchen claims")
    gitsync.said(out)
    return gitsync._run(top, "rev-parse", "HEAD").stdout.strip() or sha     # a rebase may have rewritten it


def _require_doc(doc: str) -> None:
    from dockitchen.engine.cli import _require_doc as require
    _check_doc(doc)
    require(doc)


# -- claiming -------------------------------------------------------------------------------------------------------

def _claim(doc: str, note: str = "", hours: float = DEFAULT_HOURS, force: bool = False) -> tuple[Claim, Optional[str]]:
    _require_doc(doc)
    try:
        hours = float(hours)
    except (TypeError, ValueError):
        raise _bad(f"--hours must be a number, got {hours!r}") from None
    if not math.isfinite(hours) or hours <= 0 or hours > MAX_HOURS:
        raise _bad(f"--hours must be more than 0 and at most {MAX_HOURS:g}")
    note = " ".join((note or "").split())
    if len(note) > MAX_NOTE:
        raise _bad(f"the note has {len(note)} characters; at most {MAX_NOTE}")
    with gitsync.lock(_top(_root())):      # from the pull to the push (gitsync.lock): never across a model run
        return _claim_locked(doc, note, hours, force)


def _claim_locked(doc: str, note: str, hours: float, force: bool) -> tuple[Claim, Optional[str]]:
    _pull(_top(_root()))
    me = identity.user()
    now = _now()
    try:
        old = get(doc)
    except Exception:  # noqa: BLE001 - an unreadable claim file is replaced
        old = None
    if old is not None and not old.expired(now) and old.who != me and not force:
        raise _Held(_says(old))
    mine = old is not None and not old.expired(now) and old.who == me
    expires = (now + dt.timedelta(hours=hours)).isoformat()
    c = Claim(doc=doc, who=me, since=old.since if mine else now.isoformat(), note=note or (old.note if mine else ""),
              expires=expires)
    p = path(doc)
    before = p.read_bytes() if p.is_file() else None
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(c.to_dict(), sort_keys=False, allow_unicode=True), encoding="utf-8")
    print(f"claimed {doc} until {c.expires}" + (f" (taken over from {old.who})" if old is not None and not mine
                                                and not old.expired(now) else ""))
    return c, _record(doc, f"Claim {doc} ({me})", "claim", before)


def claim(doc: str, note: str = "", hours: float = DEFAULT_HOURS, force: bool = False) -> Claim:
    """Claim `doc` for `hours` and commit the claim file. Someone else's unexpired claim raises ClaimError unless
    `force`; your own is refreshed (its `since` kept, `expires` moved, the note kept unless a new one is given)."""
    return _claim(doc, note, hours, force)[0]


def _unclaim(doc: str, force: bool = False) -> Optional[str]:
    _check_doc(doc)
    with gitsync.lock(_top(_root())):
        return _unclaim_locked(doc, force)


def _unclaim_locked(doc: str, force: bool) -> Optional[str]:
    _pull(_top(_root()))
    p = path(doc)
    if not p.is_file():
        raise _bad(f"{doc} has no claim (dockitchen claims)")
    me = identity.user()
    try:
        old = get(doc)
    except Exception:  # noqa: BLE001 - an unreadable claim file can be removed by anyone
        old = None
    if old is not None and not old.expired() and old.who != me and not force:
        raise _Held(_says(old))
    before = p.read_bytes()
    p.unlink()
    print(f"unclaimed {doc}")
    return _record(doc, f"Unclaim {doc} ({me})", "unclaim", before)


def unclaim(doc: str, force: bool = False) -> None:
    """Remove the claim on `doc` and commit that. Someone else's unexpired claim raises ClaimError unless `force`."""
    _unclaim(doc, force)


# -- command line ---------------------------------------------------------------------------------------------------

def line(c: Claim, now: Optional[dt.datetime] = None) -> str:
    out = f"{c.doc}  {c.who}  since {c.since}  until {c.expires}"
    if c.expired(now):
        out += "  expired"
    note = " ".join(c.note.split())
    return out + (f"  {note}" if note else "")


def _row(c: Claim, now: dt.datetime) -> dict:
    return {"doc": c.doc, **c.to_dict(), "expired": c.expired(now)}


def _cli(fn, *a, hint: str = ""):
    try:
        return fn(*a)
    except _Held as e:
        raise _bad(f"{e}; {hint}") from None
    except ClaimError as e:
        raise _bad(str(e)) from None


def cmd_claim(args) -> int:
    c, sha = _cli(_claim, args.doc, args.note or "", args.hours, args.force,
                  hint="dockitchen claim --force takes it over")
    jsonout.put(claim=_row(c, _now()), commit=sha)
    return 0


def cmd_unclaim(args) -> int:
    sha = _cli(_unclaim, args.doc, args.force, hint="dockitchen unclaim --force removes it")
    jsonout.put(doc=args.doc, commit=sha)
    return 0


def cmd_claims(args) -> int:
    now = _now()
    found = all_claims()
    for c in found:
        print(line(c, now))
    if not found:
        print("no claims")
    jsonout.put(claims=[_row(c, now) for c in found])
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("claim", help="claim a document: tell others you are working on it (committed)")
    p.add_argument("doc")
    p.add_argument("--note", help="what you are doing")
    p.add_argument("--hours", type=float, default=DEFAULT_HOURS, metavar="N",
                   help=f"how long the claim lasts (default {DEFAULT_HOURS:g})")
    p.add_argument("--force", action="store_true", help="take over someone else's claim")
    p.set_defaults(fn=cmd_claim)

    p = sub.add_parser("unclaim", help="remove the claim on a document (committed)")
    p.add_argument("doc")
    p.add_argument("--force", action="store_true", help="remove someone else's claim")
    p.set_defaults(fn=cmd_unclaim, no_doc_check=True)      # a deleted document's claim can still be removed

    p = sub.add_parser("claims", help="list the workspace's claims")
    p.set_defaults(fn=cmd_claims)
