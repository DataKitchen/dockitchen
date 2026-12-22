"""The `revert` step (0.6.1): put a step's changes back as they were, with no model call.

A revert step's body is YAML, `ops:`, a list made by `dockitchen revert` (dockitchen/changes.py) from the paragraph
diff of the step it reverts:

    - {op: replace, target: p3, base: <sha of p3 now>, was: {kind, level, text, image}}   # the old text (or image) back
    - {op: remove, target: p7, base: <sha>}                                               # an added paragraph out
    - {op: insert, key: p5, after: p4 | old:<key> | null, was: {...}}                     # a deleted one back (new id)
    - {op: move, target: p2, after: t | null, base: <sha>, was: {...}?}                   # a moved one back in place

`after` names the element the inserted or moved one goes after: a current id, `old:<key>` for an element put back by
an earlier insert of the same step, or null for the top of the document. Ids are never reused: a paragraph put back
gets a new id. An op whose paragraph has changed since (its `base` differs) stops the step as an edit conflict, unless
the op is `settled: true` (it reverts a point or a comment the step settled): replay leaves a settled point out of the
apply step (`settled_points`), so its paragraph may never have changed and there is nothing to revert; that op is
skipped and said in the run's lines.

The front matter: `reverts: <step>`, `settles: [{review, point}]` (the review points it took out), `unsettles: [...]`
(an Undo: the points it put back), `declines: [comment ids]` and `reopens: [comment ids]`.
"""
from __future__ import annotations

import copy
import re
from typing import Iterable, Optional

from dockitchen.engine.document import Document, Element, ImageRef
from dockitchen.engine.memo import safe_load


def element_dict(e: Element) -> dict:
    out = {"kind": e.kind, "text": e.text}
    if e.level is not None:
        out["level"] = e.level
    if e.image is not None:
        out["image"] = {"path": e.image.path, "alt": e.image.alt, "caption": e.image.caption,
                        **({"placeholder": True} if e.image.placeholder else {})}
    return out


def element_of(d: dict) -> Element:
    im = d.get("image")
    image = ImageRef(str(im.get("path") or ""), str(im.get("alt") or ""), str(im.get("caption") or ""),
                     bool(im.get("placeholder"))) if isinstance(im, dict) else None
    return Element("", str(d.get("kind") or "paragraph"), d.get("level"), str(d.get("text") or ""), image)


def ops_of(body: str) -> list[dict]:
    data = safe_load(body or "") or {}
    ops = data.get("ops") if isinstance(data, dict) else None
    return [o for o in ops if isinstance(o, dict)] if isinstance(ops, list) else []


def _index(d: Document, eid: str) -> Optional[int]:
    for i, e in enumerate(d.elements):
        if e.id and e.id == eid:
            return i
    return None


def apply(parent: Document, ops: list[dict], sha, target_text, lines: list[str]) -> Document:
    """`parent` with the ops applied. `sha` and `target_text` are the runner's (an edit's base is the same hash).
    Raises ValueError(reason, detail) for an op that cannot apply."""
    d = copy.deepcopy(parent)
    put_back: dict[str, Element] = {}

    def where(after) -> Optional[int]:
        """The index the element goes at, or None when its anchor is gone."""
        if after is None:
            return 0
        after = str(after)
        if after.startswith("old:"):
            el = put_back.get(after[4:])
            idx = next((i for i, e in enumerate(d.elements) if e is el), None) if el is not None else None
        else:
            idx = _index(d, after)
        return None if idx is None else idx + 1

    for op in ops:
        kind, target, settled = op.get("op"), op.get("target"), bool(op.get("settled"))
        if kind in ("replace", "remove", "move"):
            i = _index(d, str(target))
            if i is None:
                if settled:
                    lines.append(f"{target} is gone: nothing to revert there (settled)")
                    continue
                raise ValueError("missing-target", f"{target} is not in the document of the step before")
            now = d.elements[i]
            if op.get("base") != sha(target_text(now)):
                if settled:
                    lines.append(f"{target} is not as the reverted step left it: left as it is (settled)")
                    continue
                raise ValueError("edit-conflict", f"{target} changed since the revert was made.\n\n--- now ---\n"
                                 f"{target_text(now)}\n")
            if kind == "replace":
                new = element_of(op.get("was") or {})
                new.id = now.id
                d.elements[i] = new
                lines.append(f"{target}: put back as it was")
            elif kind == "remove":
                del d.elements[i]
                lines.append(f"{target}: taken out")
            else:
                el = d.elements.pop(i)
                if op.get("was"):
                    new = element_of(op["was"])
                    new.id = el.id
                    el = new
                at = where(op.get("after"))
                if at is None:
                    d.elements.insert(i, el)
                    raise ValueError("missing-target", f"{op.get('after')} (where {target} was) is not in the document")
                d.elements.insert(at, el)
                lines.append(f"{target}: moved back")
        elif kind == "insert":
            at = where(op.get("after"))
            if at is None:
                if settled:
                    lines.append(f"{op.get('after')} is gone: {op.get('key')} not put back (settled)")
                    continue
                raise ValueError("missing-target", f"{op.get('after')} (where {op.get('key')} was) is not in the "
                                                   f"document")
            el = element_of(op.get("was") or {})
            d.elements.insert(at, el)
            put_back[str(op.get("key"))] = el
            lines.append(f"{op.get('key')}: put back (with a new id)")
        else:
            raise ValueError("output-error", f"unknown revert op {kind!r}")
    return d


# -- settling ---------------------------------------------------------------------------------------------------------

def _ref(x) -> Optional[tuple[str, str]]:
    if isinstance(x, dict) and x.get("review") and x.get("point"):
        return str(x["review"]), str(x["point"]).lower()
    return None


def _field(st, key):
    """A step's front-matter value, from a Step (its extra) or a canvas step dict."""
    if isinstance(st, dict):
        return st.get(key)
    return (st.extra or {}).get(key)


def _action(st) -> str:
    return str(st.get("action") if isinstance(st, dict) else st.action)


def settled(chain: Iterable) -> set[tuple[str, str]]:
    """The review points settled along `chain` (steps in order, Step objects or canvas dicts): each revert's
    `settles`, less what a later Undo `unsettles`. A point is (review step, "editor 2" lowercased)."""
    out: set[tuple[str, str]] = set()
    for st in chain:
        if _action(st) != "revert":
            continue
        for x in _field(st, "settles") or []:
            r = _ref(x)
            if r:
                out.add(r)
        for x in _field(st, "unsettles") or []:
            r = _ref(x)
            if r:
                out.discard(r)
    return out


def settled_points(doc: str, step) -> set[tuple[str, str]]:
    """The points of apply step `step` that reverts after it settled, along the path from it to `main` (or, when main
    is not after it, along its own descendants in order): replay leaves them out of its points."""
    from dockitchen.engine import heads
    from dockitchen.engine.steps import list_steps
    steps = {s.id: s for s in list_steps(doc)}
    path, s = [], heads.main(doc)
    while s and s in steps:
        path.append(steps[s])
        if s == step.id:
            break
        s = steps[s].after
    if path and path[-1].id == step.id:
        chain = list(reversed(path))[1:]
    else:
        kids: dict[str, list] = {}
        for x in steps.values():
            kids.setdefault(x.after, []).append(x)
        chain, todo = [], [step.id]
        while todo:
            for k in kids.get(todo.pop(0), []):
                chain.append(k)
                todo.append(k.id)
    review = step.from_review or (step.extra or {}).get("meta_review")
    return {p for p in settled(chain) if p[0] == review}


_LINE_REFS = re.compile(r"^\s*\d+[.)]\s*\[([^\]]*)\]")


def line_refs(line: str) -> set[str]:
    """The points a meta-reviewer's picked line names: `1. [editor 2, tech 1] ...` -> {"editor 2", "tech 1"}."""
    m = _LINE_REFS.match(line)
    return {" ".join(p.split()).lower() for p in m.group(1).split(",") if p.strip()} if m else set()


def without_points(body: str, picks, out: set[str]) -> str:
    """An apply step's body less the points in `out` ("editor 2", lowercased): with `picks` (a person's list, one line
    per pick in order) by position; else each meta-reviewer line whose points are all out."""
    lines = body.splitlines()
    if isinstance(picks, list):
        kept = [ln for ln, p in zip([ln for ln in lines if ln.strip()], picks) if str(p).lower() not in out]
        return "\n".join(kept) + ("\n" if kept else "")
    kept = [ln for ln in lines if not ((refs := line_refs(ln)) and refs <= out)]
    return "\n".join(kept) + ("\n" if body.endswith("\n") else "")
