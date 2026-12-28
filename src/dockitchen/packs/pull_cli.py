"""`dockitchen pack add | update | remove | list | use | request | approve | decline` (0.7, P13): pull and update packs.

    pack add <git-url | folder | index-name> [--ref TAG] [--name NAME] [--yes]
    pack update [NAME ...] [--ref TAG] [--check] [--yes]
    pack remove NAME [--yes]
    pack list [--updates]
    pack use DOC NAME [--yes]                 move one document from its snapshot to the installed version
    pack request add|update|remove ...        what an agent's request_pack runs: pending, never installed
    pack approve ID [--commit SHA] [--yes]    a person's yes to a pending request (the app's button runs this)
    pack decline ID

`add` and `update` print a preview (every file, what it adds to the pickers, the diff for an update) and change
nothing until a person says yes: a yes at the prompt, or `--yes` after reading it. Each change is one commit of
packs.lock naming who approved it (and the agent, for a request). A command an MCP agent caused is refused: an agent
asks with `request_pack`, and a person approves it in the app. Documents keep their snapshot of a pack through an
update and a remove; `pack use` moves one on purpose and shows the replay it makes stale.
"""
from __future__ import annotations

import argparse
import sys

from dockitchen import jsonout

from . import PackError, pull

ACTIONS = ("add", "update", "remove", "list", "use", "request", "approve", "decline")


def add_parsers(sp) -> None:
    """Add the pull subcommands to `dockitchen pack`'s subparsers."""
    a = sp.add_parser("add", help="preview a pack, then add it with a person's yes")
    a.add_argument("source", help="the pack's git URL (https:// or ssh), a local folder's full path, or its index name")
    a.add_argument("--ref", help="a tag, branch or commit (default: the author's newest version tag)")
    a.add_argument("--name", help="the pack's name (default: the name in its dockitchen.pack.yaml)")
    a.add_argument("--commit", help="the commit the person saw: refused when the pack now names another")
    a.add_argument("--yes", action="store_true", help="add it without asking (after reading the preview)")
    u = sp.add_parser("update", help="show each pack's newer version and its diff, then update with a person's yes")
    u.add_argument("names", nargs="*", help="the packs to update (default: every pack)")
    u.add_argument("--ref", help="move to this tag, branch or commit instead of the newest tag (one pack only)")
    u.add_argument("--check", action="store_true", help="only list what is newer; change nothing")
    u.add_argument("--commit", help="the commit the person saw (one pack): refused when it now names another")
    u.add_argument("--yes", action="store_true", help="update without asking (after reading the diff)")
    r = sp.add_parser("remove", help="take a pack out of the workspace; documents keep their copies")
    r.add_argument("name")
    r.add_argument("--yes", action="store_true", help="remove it without asking")
    ls = sp.add_parser("list", help="the workspace's packs, who approved each, and pending requests")
    ls.add_argument("--updates", action="store_true", help="also ask each pack's repo for a newer version")
    us = sp.add_parser("use", help="move one document from its snapshot of a pack to the installed version")
    us.add_argument("doc")
    us.add_argument("name")
    us.add_argument("--yes", action="store_true", help="move it without asking (after reading the diff)")
    q = sp.add_parser("request", help="ask for a pack change (an agent's request_pack): a person approves it in the app")
    q.add_argument("what", choices=pull.ACTIONS, metavar="{add,update,remove}")
    q.add_argument("pack", help="add: the pack's git URL, folder or index name; update and remove: its name")
    q.add_argument("--ref", help="add or update: a tag, branch or commit")
    q.add_argument("--name", help="add: the pack's name (default: its own)")
    ap = sp.add_parser("approve", help="say yes to a pending request (what the app's button runs)")
    ap.add_argument("id")
    ap.add_argument("--commit", help="the commit the person saw: refused when the request now names another")
    ap.add_argument("--yes", action="store_true", help="approve it without asking")
    d = sp.add_parser("decline", help="drop a pending request")
    d.add_argument("id")


def run(a: argparse.Namespace) -> int:
    try:
        if a.action in ("add", "remove", "use", "approve", "decline") or (a.action == "update" and not a.check):
            pull.refuse_agent()         # an agent asks (request); it never changes packs itself
        return {"add": _add, "update": _update, "remove": _remove, "list": _list, "use": _use,
                "request": _request, "approve": _approve, "decline": _decline}[a.action](a)
    except PackError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


# ---- printing ------------------------------------------------------------------------------------------------------

def _show(p: pull.Preview) -> None:
    head = f"pack {p.name} from {p.source} at {p.ref} ({p.commit[:12]})"
    if p.action == "update" and p.old is not None:
        head = f"update {p.name}: {p.old.tag} ({p.old.commit[:12]}) -> {p.ref} ({p.commit[:12]})"
    print(head)
    m = p.manifest
    for key in ("summary", "licence", "maintainer"):
        if m.get(key):
            print(f"  {key}: {m[key]}")
    if p.action == "add":
        print("files:")
        for f in p.files:
            print(f"  {f['path']} ({f['size']} bytes)")
    else:
        for label, paths in (("added", p.added), ("removed", p.removed), ("changed", p.changed)):
            for path in paths:
                print(f"  {label}: {path}")
        if p.diff:
            sys.stdout.write(p.diff)
    if p.adds:
        print("adds to the pickers: " + ", ".join(p.adds))
    for w in p.warnings:
        jsonout.warn(w)


def _entry(e) -> dict:
    return {"name": e.name, "source": e.source, "tag": e.tag, "commit": e.commit, "approved_by": e.approved_by,
            "approved_at": e.approved_at, "requested_by": e.requested_by}


# ---- add, update, remove -------------------------------------------------------------------------------------------

def _add(a) -> int:
    p = pull.preview_add(a.source, a.ref, a.name)
    if a.commit and a.commit != p.commit:
        raise PackError(f"{p.name} at {p.ref} now names {p.commit[:12]}, not the {a.commit[:12]} shown; look again")
    _show(p)
    jsonout.put(preview=p.as_dict(), added=False)
    who = _yes(f"Add pack {p.name} ({p.ref})?", a.yes)
    if who is None:
        return 1
    e = pull.add(p, approved_by=who)
    print(f"added {e.name} {e.tag} ({e.commit[:12]}), approved by {e.approved_by}; its names start with {e.name}:")
    jsonout.put(added=True, entry=_entry(e))
    return 0


def _yes(question: str, yes: bool) -> str | None:
    """The approver, or None (printed: nothing changed) when the person said no. NeedsPerson goes up (exit 2)."""
    who = pull.person(question, yes)
    if not who:
        print("nothing changed")
        return None
    return who


def _update(a) -> int:
    from . import installed
    have = installed()
    wanted = a.names or list(have)
    if (a.ref or a.commit) and len(wanted) != 1:
        raise PackError("--ref and --commit move one pack: name it")
    for n in wanted:
        if n not in have:
            raise PackError(f"no pack {n!r} in this workspace (`dockitchen pack list` shows them)")
    rows, updated = [], []
    for n in wanted:
        p = pull.preview_update(n, a.ref)
        if p is None:
            print(f"{n}: up to date at {have[n].tag} ({have[n].commit[:12]})")
            rows.append({"name": n, "tag": have[n].tag, "update": False})
            continue
        if a.commit and a.commit != p.commit:
            raise PackError(f"{n} at {p.ref} now names {p.commit[:12]}, not the {a.commit[:12]} shown; look again")
        _show(p)
        rows.append({"name": n, "tag": have[n].tag, "update": True, "preview": p.as_dict()})
        if a.check:
            continue
        try:
            who = pull.person(f"Update {n} to {p.ref}?", a.yes)
        except pull.NeedsPerson:
            jsonout.put(packs=rows, updated=updated)
            raise
        if not who:
            print(f"{n}: not updated")
            continue
        e = pull.add(p, approved_by=who)
        rows[-1]["entry"] = _entry(e)
        updated.append(n)
        used = pull.used_by(n)
        print(f"updated {n} to {e.tag} ({e.commit[:12]}), approved by {e.approved_by}")
        if used:
            print(f"  documents that used {n} keep their copy: {', '.join(used)}; "
                  f"`dockitchen pack use <doc> {n}` moves one to {e.tag}")
    jsonout.put(packs=rows, updated=updated)
    return 0


def _remove(a) -> int:
    from . import installed, lock
    e = installed().get(a.name)
    if e is None:
        raise PackError(f"no pack {a.name!r} in this workspace (`dockitchen pack list` shows them)")
    used = pull.used_by(a.name)
    print(f"remove {a.name} ({e.source} at {e.tag})")
    print(f"documents that used it keep their copies: {', '.join(used)}" if used else "no document used it")
    jsonout.put(name=a.name, used_by=used, removed=False)
    who = _yes(f"Remove pack {a.name}?", a.yes)
    if who is None:
        return 1
    lock.drop_entry(a.name, who)
    print(f"removed {a.name}, by {who}")
    jsonout.put(removed=True, removed_by=who, entry=_entry(e))
    return 0


def _list(a) -> int:
    from . import installed
    have = installed()
    news = {r["name"]: r for r in pull.updates()} if a.updates else {}
    rows = []
    for n, e in have.items():
        row = {**_entry(e), "used_by": pull.used_by(n)}
        line = f"{n}  {e.tag} ({e.commit[:12]})  {e.source}  approved by {e.approved_by} at {e.approved_at}"
        if e.requested_by:
            line += f", asked by {e.requested_by}"
        if n in news:
            row["newest"] = news[n]["newest"]
            row["update"] = news[n]["update"]
            if news[n].get("error"):
                row["error"] = news[n]["error"]
                line += f"  (can't check: {news[n]['error']})"
            elif news[n]["update"]:
                line += f"  update available: {news[n]['newest']}"
        print(line)
        rows.append(row)
    if not have:
        print("no packs: `dockitchen pack add <git-url>` adds one")
    pending = pull.requests()
    for r in pending:
        print(f"pending {r['id']}: {r['requested_by']} asks to {r['action']} {r['name']}"
              + (f" at {r['ref']}" if r.get("ref") else ""))
    jsonout.put(packs=rows, requests=pending)
    return 0


# ---- a document moves to the installed version ---------------------------------------------------------------------

def _use(a) -> int:
    import re
    from pathlib import Path
    from dockitchen.engine import lockfile, templates_lib as tl
    from dockitchen.engine.config import doc_paths
    from . import installed, names
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", a.doc) or names.problem(a.name):
        raise PackError("pack use DOC NAME: a document's name and a pack's name")
    e = installed().get(a.name)
    if e is None:
        raise PackError(f"no pack {a.name!r} in this workspace")
    folder = doc_paths(a.doc).root
    if not folder.is_dir():
        raise PackError(f"no document {a.doc!r}")
    snap = tl.read_snapshot(a.doc)
    from_template = snap is not None and names.split(str(snap.name))[0] == a.name
    if a.doc not in pull.used_by(a.name):
        raise PackError(f"{a.doc} holds no copy of pack {a.name}: it reads the installed version already")
    was = pull.doc_commit(a.doc, a.name)
    added, removed, changed, diff = pull.doc_diff(a.doc, a.name)
    print(f"{a.doc}: pack {a.name} {was[:12] or '(not recorded)'} -> {e.tag} ({e.commit[:12]})")
    for label, paths in (("added", added), ("removed", removed), ("changed", changed)):
        for p in paths:
            print(f"  {label}: {p}")
    if diff:
        sys.stdout.write(diff)
    if from_template:
        print(f"  and its template {snap.name} is taken again from {a.name} {e.tag}")
    jsonout.put(doc=a.doc, name=a.name, from_commit=was, to_commit=e.commit, changed=changed + added + removed,
                moved=False)
    if was == e.commit and not (added or removed or changed):
        print("nothing to move: the document is on the installed version")
        return 0
    who = _yes(f"Move {a.doc} to {a.name} {e.tag}? Steps that used the pack go stale.", a.yes)
    if who is None:
        return 1
    from dockitchen.engine import replay as rp
    from dockitchen.engine.ids import SEED
    before = set(rp.plan_stale(a.doc, SEED).steps)
    pull.retake(a.doc, a.name)
    if from_template:
        from dockitchen.engine.template_cli import cmd_upgrade
        cmd_upgrade(argparse.Namespace(doc=a.doc, yes=True))
    else:
        lockfile.write(a.doc)
        from dockitchen.engine.cli import _refresh
        _refresh(a.doc)
    plan = rp.plan_stale(a.doc, SEED)
    stale = [s for s in plan.steps if s not in before]
    commit = _commit_doc(Path(folder), f"DocKitchen: {a.doc} moves to pack {a.name} {e.tag} ({e.commit[:12]})", who)
    print(f"{a.doc}: now on {a.name} {e.tag}; stale now: {', '.join(stale) or 'nothing new'}; replay costs "
          f"{plan.model_calls} model calls (`dockitchen replay {a.doc} seed --stale-only`)")
    jsonout.put(moved=True, stale=stale, model_calls=plan.model_calls, commit=commit or "")
    return 0


def _commit_doc(folder, message: str, who: str) -> str | None:
    """Commit the document's folder (its snapshot and recipe lock) when it is in a git repo; the sha, else None."""
    from pathlib import Path
    from dockitchen import gitsync
    top = gitsync._run(folder, "rev-parse", "--show-toplevel").stdout.strip()
    if not top:
        return None
    try:
        rel = folder.resolve().relative_to(Path(top).resolve()).as_posix()
        if not gitsync.changed(Path(top), [rel]):
            return None
        return gitsync.commit(Path(top), [rel], message, requested_by=who)
    except (ValueError, gitsync.SyncError) as err:
        jsonout.warn(f"not committed: {err}")
        return None


# ---- an agent's requests -------------------------------------------------------------------------------------------

def _request(a) -> int:
    if a.what == "add":
        rec = pull.request("add", spec=a.pack, ref=a.ref, name=a.name)
    else:
        rec = pull.request(a.what, name=a.pack, ref=a.ref)
    print(f"asked: {a.what} {rec['name']}" + (f" at {rec['ref']}" if rec.get("ref") else "")
          + f" (request {rec['id']}). Nothing changes until a person approves it on the app's Packs page "
            "(Settings, Packs).")
    jsonout.put(request=rec, pending=True)
    return 0


def _approve(a) -> int:
    from . import installed, lock
    rec = pull.get_request(a.id)
    if a.commit and rec.get("commit") and a.commit != rec["commit"]:
        raise PackError("the request changed since it was shown; look again")
    action, name = rec["action"], rec["name"]
    p = pull.request_preview(rec)
    if p is not None:
        _show(p)
    print(f"{rec['requested_by']} asks to {action} {name}")
    jsonout.put(request=rec, approved=False)
    who = _yes(f"Approve: {action} pack {name}?", a.yes)
    if who is None:
        return 1
    if action == "remove":
        e = installed().get(name)
        if e is None:
            raise PackError(f"{name} is no longer in this workspace")
        lock.drop_entry(name, who)
        out = {**_entry(e), "used_by": pull.used_by(name)}
        print(f"removed {name}, approved by {who} (asked by {rec['requested_by']})")
    else:
        if action == "add" and name in installed():
            raise PackError(f"this workspace has a pack named {name} already")
        e = pull.add(p, approved_by=who, requested_by=rec["requested_by"])
        out = _entry(e)
        print(f"{'added' if action == 'add' else 'updated'} {name} {e.tag} ({e.commit[:12]}), approved by {who} "
              f"(asked by {rec['requested_by']})")
    pull.drop_request(a.id)
    jsonout.put(approved=True, approved_by=who, entry=out)
    return 0


def _decline(a) -> int:
    rec = pull.get_request(a.id)
    pull.drop_request(a.id)
    print(f"declined {rec['action']} {rec['name']} (asked by {rec['requested_by']})")
    jsonout.put(request=rec, declined=True)
    return 0
