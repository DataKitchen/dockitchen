"""What one step changed, and taking it back (0.6.1): "Changes in this step" in the canvas, the MCP `diff` with
`paragraphs: true`, and `dockitchen revert`.

`step_changes(doc, step)` is the paragraph diff (engine/paradiff.py) of the step's draft against the draft before it,
each change with its free causes, the ones known with no model call:

- a change on a paragraph a comment was about, in a step that applied that comment, names the comment;
- an apply step that applied one change (one point, or one meta-reviewer line naming several) names its point(s) on
  every change no comment explains; a step that applied more names none (0.6.2's matching call will);
- a hand edit names itself (and who made it); a revert names the step it reverted.

With paid attribution on (attribution.py, 0.6.2), a change no free cause explains gets the causes one model call
found after the step (`paid: true`), or {"kind": "none"}: "No point or comment asked for this". A point found that
way groups paragraphs for a revert as a free one does. `attribution` says the state (off, matching, failed, done).

`dockitchen revert <doc> <step> (--paragraph P ... | --all)` takes changes of `step` back as one `revert` step (no
model call, engine/revert.py). Only on the document's current version (`main`): `step` must be it, and so must the
person's current step. A change whose point changed other paragraphs too takes them back with it: a point is reverted
as a whole. The step records the points it settled (`settles`) and the comments it declined (`declines`); a declined
comment gets `outcome: declined`. Reverting a revert (Undo) puts them back: `unsettles`, and the comments lose the
outcome again (`reopens`). A settled point shows "you removed it" in the review's picks, is not pending, and replay
leaves it out of its apply step.
"""
from __future__ import annotations

import re
import sys
from typing import Optional

import yaml

from dockitchen import jsonout
from dockitchen.engine import paradiff
from dockitchen.engine.document import Document

WRITING_LIKE = ("draft", "revise", "rewrite", "apply-review", "edit", "revert", "python", "plugin")


def _bad(text: str) -> Exception:
    from dockitchen.engine.cli import BadInput
    return BadInput(text)


def _steps(doc: str) -> dict:
    from dockitchen.engine.steps import list_steps
    return {s.id: s for s in list_steps(doc)}


def who_made(st) -> str:
    """The person a step's `by:` names: "owner (for Owner <o@example.com> (app))" -> "Owner"."""
    by = str((st.extra or {}).get("by") or "")
    asked = re.search(r"\(for ([^<()]+?) <", by)
    return (asked.group(1) if asked else by.split(" (for ")[0]).strip()


def main_chain(doc: str) -> list:
    """The steps from the first one down to `main`, in order."""
    from dockitchen.engine import heads
    steps = _steps(doc)
    out, s = [], heads.main(doc)
    while s and s in steps:
        out.append(steps[s])
        s = steps[s].after
    return list(reversed(out))


def settled_points(doc: str) -> set[tuple[str, str]]:
    """The review points settled on the current version: (review step, "editor 2" lowercased)."""
    from dockitchen.engine import revert
    return revert.settled(main_chain(doc))


# -- causes -------------------------------------------------------------------------------------------------------

def _shown(doc: str, step: str, steps: dict) -> str:
    """heads.shown_step from steps already read: `step`, or its nearest ancestor with a run."""
    from dockitchen.engine import heads
    from dockitchen.engine.config import doc_paths
    root, seen, sid = doc_paths(doc).root, set(), step
    while sid in steps and sid not in seen:
        if heads._run_document(root, sid) is not None:
            return sid
        seen.add(sid)
        sid = steps[sid].after
    return step


def comments_used(doc: str, st, steps: Optional[dict] = None) -> list:
    """The comments a revise step applied: the ids it recorded (`comments`, 0.6.1), else the resolved comments made on
    the draft it revised. Each is a comments.Comment."""
    from dockitchen import comments
    from dockitchen.engine import heads
    if st.action not in ("revise", "rewrite"):
        return []
    try:
        every = comments.list_comments(doc, status="all")
    except Exception:  # noqa: BLE001 - a broken comments folder hides no change
        return []
    every = [c for c in every if not c.review]     # a review request is never a change's cause, nor declined (0.7)
    named = (st.extra or {}).get("comments")
    if isinstance(named, list):
        want = {str(c) for c in named}
        return [c for c in every if c.id in want]
    try:
        before = _shown(doc, st.after, steps) if steps is not None else heads.shown_step(doc, st.after)
    except Exception:  # noqa: BLE001
        before = st.after
    return [c for c in every if c.status == "resolved" and not c.thread_parent and c.target
            and c.step in (st.after, before) and (c.resolved_at or "") >= (c.created_at or "")]


def _point_info(doc: str, review: str) -> dict:
    """(label lowercased, number) -> {point, text, sev} for the points of `review`."""
    from dockitchen import review_points
    from dockitchen.library import reviewer_label
    try:
        points, _ = review_points.read(doc, review)
    except Exception:  # noqa: BLE001 - a review that cannot be read: points without their text
        return {}
    out = {}
    for p in points:
        label = str(reviewer_label(p["reviewer"]))
        info = {"point": f"{label} {p['number']}", "text": p["text"], "sev": p["severity"]}
        out[(label.lower(), int(p["number"]))] = info
        out[(str(p["reviewer"]).lower(), int(p["number"]))] = info
    return out


def applied_groups(st) -> list[list[str]]:
    """The changes an apply step asked for, each as the points it names ("editor 2"): a person's picks one each, else
    the meta-reviewer's picked lines (`1. [editor 2, tech 1] ...`)."""
    from dockitchen.engine.revert import line_refs
    if st.action != "apply-review":
        return []
    picks = (st.extra or {}).get("picks")
    if isinstance(picks, list):
        return [[str(p)] for p in picks]
    groups = []
    for ln in str(st.body or "").splitlines():
        refs = line_refs(ln)
        if refs:
            groups.append(sorted(refs))
    return groups


def _review_of(st) -> Optional[str]:
    return st.from_review or (st.extra or {}).get("meta_review")


def _point(info: dict, review: str, ref: str) -> dict:
    label, _, n = ref.rpartition(" ")
    got = info.get((label.lower(), int(n))) if n.isdigit() else None
    return {"kind": "point", "review": review, "point": (got or {}).get("point") or ref,
            "text": (got or {}).get("text") or "", "sev": (got or {}).get("sev") or ""}


def step_changes(doc: str, step: str, paid: bool = True) -> Optional[dict]:
    """The step's changes (see the module doc), or None for a step with no draft before it or after it (a review,
    a step that has not run). {step, after, action, first, head, entries: [paradiff entry + causes], points, comments,
    words: [before, after], attribution?}. `paid` false: the free causes only."""
    from dockitchen.engine import heads, store
    from dockitchen.engine.graph import SEED
    steps = _steps(doc)
    st = steps.get(step)
    if st is None or st.action not in WRITING_LIKE:
        return None
    new = store.latest_document(doc, step)
    old = store.latest_document(doc, st.after) if st.after != SEED else None
    if new is None:
        return None
    first = old is None
    entries = paradiff.diff(old or Document.parse(""), new)
    review = _review_of(st)
    info = _point_info(doc, review) if review and st.action == "apply-review" else {}
    groups = applied_groups(st)
    points = [_point(info, review, ref) for g in groups for ref in g] if review else []
    used = comments_used(doc, st, steps)
    for e in entries:
        e["causes"] = []
        if e["kind"] == "same":
            continue
        for c in used:
            if c.target and c.target in (e["para"], e.get("old_id")):
                e["causes"].append({"kind": "comment", "id": c.id, "author": c.author, "body": c.body,
                                    **({"outcome": c.outcome} if c.outcome else {})})
        if not e["causes"] and len(groups) == 1 and review:
            e["causes"] = [_point(info, review, ref) for ref in groups[0]]
        if st.action == "edit":
            e["causes"].append({"kind": "edit", "by": who_made(st)})
        elif st.action == "revert":
            e["causes"].append({"kind": "revert", "step": str((st.extra or {}).get("reverts") or "")})
    try:
        head = heads.main(doc) == step
    except Exception:  # noqa: BLE001
        head = False
    out = {"step": step, "after": st.after, "action": st.action, "first": first, "head": head, "review": review,
           "entries": entries, "points": points,
           "comments": [{"id": c.id, "target": c.target, "author": c.author, "body": c.body,
                         **({"outcome": c.outcome} if c.outcome else {})} for c in used],
           "words": [paradiff.words(old.render(markers=False)) if old else 0,
                     paradiff.words(new.render(markers=False))]}
    if paid and not first:
        from dockitchen import attribution
        try:
            attribution.merge(doc, st, out, info)
        except Exception:  # noqa: BLE001 - a stored match that does not read hides no change: the free causes stay
            pass
    return out


def public(entry: dict) -> dict:
    """An entry as the MCP `diff` gives it: {para, kind, old, new, causes} (and its block when not text). A cause the
    paid matching found carries `paid: true`; {"kind": "none"} is a change no point or comment asked for."""
    out = {"para": entry["para"], "kind": entry["kind"], "old": entry.get("old"), "new": entry.get("new"),
           "causes": entry.get("causes") or []}
    if entry.get("block") and entry["block"] != "text":
        out["block"] = entry["block"]
    if entry.get("old_id") and entry["old_id"] != entry["para"]:
        out["old_id"] = entry["old_id"]
    return out


# -- revert -------------------------------------------------------------------------------------------------------

def _key(p: dict) -> tuple[str, str]:
    return str(p["review"]), str(p["point"]).lower()


def _selected(ch: dict, paragraphs: Optional[list[str]]) -> list[dict]:
    """The changes to take back: every one, or the named ones plus every change that shares a point with them."""
    changed = [e for e in ch["entries"] if e["kind"] != "same"]
    if paragraphs is None:
        return changed
    want, out = set(paragraphs), []
    known = {e["para"] for e in changed} | {e.get("old_id") for e in changed if e.get("old_id")}
    missing = sorted(want - known)
    if missing:
        raise _bad(f"{', '.join(missing)}: no change of {ch['step']} there (dockitchen diff {ch['step']} --paragraphs)")
    pts = set()
    for e in changed:
        if e["para"] in want or e.get("old_id") in want:
            pts |= {_key(c) for c in e["causes"] if c["kind"] == "point"}
    for e in changed:
        if e["para"] in want or e.get("old_id") in want or pts & {_key(c) for c in e["causes"] if c["kind"] == "point"}:
            out.append(e)
    return out


def plan(doc: str, ch: dict, paragraphs: Optional[list[str]]) -> dict:
    """The revert of `ch` (step_changes): {ops, settles, unsettles, declines, reopens, reverted}."""
    from dockitchen.engine import store
    from dockitchen.engine.revert import element_dict, ops_of
    from dockitchen.engine.runner import _target_text
    from dockitchen.engine.runner import sha as _sha
    picked = _selected(ch, paragraphs)
    if not picked:
        raise _bad(f"nothing to revert: {ch['step']} changed no text")
    old = store.latest_document(doc, ch["after"])
    new = store.latest_document(doc, ch["step"])

    def el(d, eid):
        try:
            return d.get(eid)
        except KeyError:
            return None
    chosen = {id(e) for e in picked}
    entries = ch["entries"]
    ops, reverted = [], []
    settles: dict[tuple, dict] = {}
    declines: list[str] = []

    def anchor(k: int) -> Optional[str]:
        """Where entry k goes back: after the nearest earlier element the reverted document keeps."""
        for j in range(k - 1, -1, -1):
            e = entries[j]
            if e["kind"] == "deleted":
                if id(e) in chosen:
                    return "old:" + str(e["old_id"])
                continue
            if e["kind"] in ("added", "moved") and id(e) in chosen:
                continue
            return e["para"]
        return None
    for k, e in enumerate(entries):
        if id(e) not in chosen:
            continue
        pts = [c for c in e["causes"] if c["kind"] == "point"]
        cms = [c["id"] for c in e["causes"] if c["kind"] == "comment"]
        tag = {"settled": True} if pts or cms else {}
        if pts:
            tag["points"] = sorted({c["point"] for c in pts})
        if cms:
            tag["comments"] = cms
        now = el(new, e["para"]) if e["kind"] != "deleted" else None
        before = el(old, e.get("old_id") or e["para"]) if e["kind"] != "added" else None
        if e["kind"] == "changed":
            ops.append({"op": "replace", "target": e["para"], "base": _sha(_target_text(now)),
                        "was": element_dict(before), **tag})
        elif e["kind"] == "added":
            ops.append({"op": "remove", "target": e["para"], "base": _sha(_target_text(now)), **tag})
        elif e["kind"] == "moved":
            ops.append({"op": "move", "target": e["para"], "after": e.get("after"), "base": _sha(_target_text(now)),
                        **({"was": element_dict(before)} if e.get("old") != e.get("new") else {}), **tag})
        elif e["kind"] == "deleted":
            ops.append({"op": "insert", "key": e["old_id"], "after": anchor(k), "was": element_dict(before), **tag})
        reverted.append(e["para"])
        for c in pts:
            settles[_key(c)] = {"review": c["review"], "point": c["point"]}
        declines += [x for x in cms if x not in declines]
    whole = paragraphs is None
    if whole and ch["action"] == "apply-review" and ch.get("review"):     # the whole step: every point it applied
        for p in ch["points"]:
            settles.setdefault(_key(p), {"review": p["review"], "point": p["point"]})
    if whole:
        declines += [c["id"] for c in ch["comments"] if c["id"] not in declines]
    unsettles, reopens = [], []
    if ch["action"] == "revert":         # an Undo: what the reverted step settled comes back
        st = _steps(doc)[ch["step"]]
        undone = ops_of(st.body)
        keys = set(reverted) | {e.get("old_id") for e in picked if e.get("old_id")}
        texts = {paradiff._norm(e.get("new") or "") for e in picked}
        hit = [o for o in undone if whole or o.get("target") in keys or o.get("key") in keys
               or paradiff._norm(paradiff.block_text(_element_of(o.get("was")))) in texts]
        named_pts = {str(p).lower() for o in hit for p in o.get("points") or []}
        for x in (st.extra or {}).get("settles") or []:
            if whole or str(x.get("point", "")).lower() in named_pts:
                unsettles.append({"review": str(x["review"]), "point": str(x["point"])})
        named_cms = {c for o in hit for c in o.get("comments") or []}
        reopens = [c for c in (st.extra or {}).get("declines") or [] if whole or c in named_cms]
    return {"ops": ops, "settles": list(settles.values()), "unsettles": unsettles, "declines": declines,
            "reopens": reopens, "reverted": reverted}


def _element_of(d):
    from dockitchen.engine.revert import element_of
    return element_of(d if isinstance(d, dict) else {})


def revert(doc: str, step: str, paragraphs: Optional[list[str]] = None, after: Optional[str] = None,
           expect: Optional[list[str]] = None) -> dict:
    """Take back `step`'s changes (every one when `paragraphs` is None) as a new revert step on `main`, run it, and
    decline (or, for an Undo, put back) the comments it covers. {step, reverted, settled, unsettled, declined,
    reopened}. `expect`: the paragraphs the caller showed would go back (the app's group of a point); refused, with
    "look again", when the changes it would take back now differ (the paid matching finished, or grouped them anew,
    after the page was drawn). BadInput for anything it cannot do, with nothing written."""
    from dockitchen import comments
    from dockitchen.engine import heads
    from dockitchen.engine import cli as ecli
    from dockitchen.engine.steps import Step, get_current, new_step_path, next_step_id, save_step, set_current
    main = heads.main(doc)
    if after and after != main:
        raise _bad(f"the draft changed: {after} is not the current version ({main}); reload it and try again")
    steps = _steps(doc)
    st = steps.get(step)
    if st is None:
        raise _bad(f"{doc} has no step {step}")
    if st.action == "review":
        raise _bad(f"{step} is a review: it changes no text, so there is nothing to revert")
    if step != main:
        raise _bad(f"only the current version's changes can be reverted: {step} is not the current version ({main}). "
                   f"Older steps and other versions are read only")
    if get_current(doc) != main:
        raise _bad(f"you have another step checked out ({get_current(doc)}): go back to the current version first")
    ch = step_changes(doc, step)
    if ch is None:
        raise _bad(f"{step} has no draft to compare")
    if ch["first"]:
        raise _bad(f"{step} is the first draft: there is no draft before it to go back to")
    if expect is not None and paragraphs is not None:
        now = {e["para"] for e in _selected(ch, paragraphs)}
        if now != set(expect):
            raise _bad(f"the changes of {step} were updated since you looked: the revert would now take back "
                       f"{', '.join(sorted(now))}, not {', '.join(sorted(set(expect))) or 'nothing'}; look again and "
                       f"revert from there")
    p = plan(doc, ch, paragraphs)
    if not p["ops"]:
        raise _bad(f"nothing to revert: {step} changed no text")
    sid = next_step_id(doc)
    extra = {"reverts": step}
    for k in ("settles", "unsettles", "declines", "reopens"):
        if p[k]:
            extra[k] = p[k]
    new = Step(id=sid, after=main, action="revert", scope="document", model=None,
               body=yaml.safe_dump({"ops": p["ops"]}, sort_keys=False, allow_unicode=True), extra=extra,
               path=new_step_path(doc, sid, f"revert-{step}"))
    save_step(new)
    set_current(doc, sid)
    ecli._refresh(doc)
    if ecli.main(["run", doc, sid]) != ecli.OK:
        try:
            ecli.main(["drop", doc, sid])
        except Exception:  # noqa: BLE001
            print(f"warning: the step {sid} could not be taken back and is still in {doc}; drop it by hand",
                  file=sys.stderr)
        raise _bad("the revert could not be made, so the step was taken out again")
    declined, reopened = [], []
    for cid in p["declines"]:
        try:
            if comments.decline(doc, cid) is not None:
                declined.append(cid)
        except Exception as e:  # noqa: BLE001 - the text is reverted; a comment that cannot be saved is a warning
            jsonout.warn(f"comment {cid} was not marked declined: {e}")
    for cid in p["reopens"]:
        try:
            if comments.undecline(doc, cid) is not None:
                reopened.append(cid)
        except Exception as e:  # noqa: BLE001
            jsonout.warn(f"comment {cid} is still marked declined: {e}")
    return {"step": sid, "reverted": p["reverted"], "settled": p["settles"], "unsettled": p["unsettles"],
            "declined": declined, "reopened": reopened}


def cmd_revert(args) -> int:
    if bool(args.all) == bool(args.paragraph):
        raise _bad("give --all or the paragraphs to revert (--paragraph P, repeatable), not both")
    if args.expect and args.all:
        raise _bad("--expect goes with --paragraph, not --all")
    out = revert(args.doc, args.step, None if args.all else list(dict.fromkeys(args.paragraph)), args.after,
                 list(dict.fromkeys(args.expect)) if args.expect else None)
    print(f"reverted {', '.join(out['reverted'])} of {args.step} as {out['step']} (no model call)")
    for p in out["settled"]:
        print(f"settled: {p['point']} of {p['review']} (it stays out)")
    for p in out["unsettled"]:
        print(f"back in: {p['point']} of {p['review']}")
    for c in out["declined"]:
        print(f"declined: comment {c}")
    for c in out["reopened"]:
        print(f"no longer declined: comment {c}")
    jsonout.put(reverted=out["reverted"], reverts=args.step, settled=out["settled"], unsettled=out["unsettled"],
                declined=out["declined"], reopened=out["reopened"])
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("revert", help="take back a step's changes (all, or some paragraphs) as a new step, with no "
                                      "model call; only on the current version")
    p.add_argument("doc")
    p.add_argument("step", help="the step whose changes to take back: the current version")
    p.add_argument("--paragraph", action="append", metavar="ID", help="a changed paragraph (repeatable); a change "
                   "whose review point changed other paragraphs takes them back too")
    p.add_argument("--all", action="store_true", help="every change of the step (Revert whole step)")
    p.add_argument("--after", help="the version (main step) the caller read; refused when it is no longer current")
    p.add_argument("--expect", action="append", metavar="ID", help="with --paragraph: a paragraph the caller showed "
                   "would go back (repeatable); refused when the changes it would take back now differ")
    p.set_defaults(fn=cmd_revert)
