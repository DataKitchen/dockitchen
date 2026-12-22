"""The paragraph diff (0.6.1): what one step changed, paragraph by paragraph, for "Changes in this step" and the MCP
`diff` with `paragraphs: true`.

Two documents' elements are paired by paragraph id first, then (for the ones left) by the same text, then by
similar text: a rewrite whose model dropped the id markers still shows as a change, not a delete and an add. Each
element of the newer document, and each deleted one at the place it had, becomes one entry:

    {para, kind, block, old, new, ...}

- `kind`: same, changed, added, deleted or moved (a paragraph kept, in another place; its text may have changed too).
- `block`: text, table, code, image, heading or title. A table, a code block and an image are shown whole (old struck
  through, then new), never word by word.
- `old` / `new`: the element as Markdown without its marker (None where there is none).
- `old_id`: the id it had before, when that differs (paired by text), or the deleted element's id.
- `after`: for a deleted element, the current id of the element it followed (None: the top of the document); for a
  moved one, the current id of the element it followed before.

Read only; no model call.
"""
from __future__ import annotations

import bisect
import difflib
import re
from typing import Optional

from dockitchen.engine.document import Document, Element

SIMILAR = 0.5       # the least SequenceMatcher ratio for two unmarked paragraphs to count as one paragraph changed


def block_text(e: Element) -> str:
    """The element as Markdown, without its marker: what the reader sees and what a revert puts back."""
    return Document(elements=[Element("", e.kind, e.level, e.text, e.image)]).render(markers=False).rstrip("\n")


def block_kind(e: Element) -> str:
    if e.kind in ("title", "heading", "image"):
        return e.kind
    lines = [ln for ln in e.text.splitlines() if ln.strip()]
    if lines and re.match(r"^\s*(```|~~~)", lines[0]):
        return "code"
    if lines and all(ln.lstrip().startswith("|") for ln in lines):
        return "table"
    return "text"


def _norm(text: str) -> str:
    return " ".join(text.split())


def _lis(seq: list[int]) -> set[int]:
    """The positions (in `seq`) of one longest increasing subsequence."""
    vals: list[int] = []
    idx: list[int] = []
    prev = [-1] * len(seq)
    for i, v in enumerate(seq):
        k = bisect.bisect_left(vals, v)
        if k == len(vals):
            vals.append(v)
            idx.append(i)
        else:
            vals[k], idx[k] = v, i
        prev[i] = idx[k - 1] if k else -1
    out, i = set(), (idx[-1] if idx else -1)
    while i >= 0:
        out.add(i)
        i = prev[i]
    return out


def pair(old: Document, new: Document) -> dict[int, int]:
    """new element index -> old element index, for the elements that are one element in both."""
    olds, news = old.elements, new.elements
    by_id = {e.id: i for i, e in enumerate(olds) if e.id}
    pairs: dict[int, int] = {}
    for j, e in enumerate(news):
        if e.id and e.id in by_id:
            pairs[j] = by_id[e.id]
    taken = set(pairs.values())
    left_new = [j for j in range(len(news)) if j not in pairs]
    # the same text under another id (or none), then similar text, each old element once, in order
    for j in left_new:
        want = _norm(block_text(news[j]))
        for i, e in enumerate(olds):
            if i not in taken and e.kind == news[j].kind and _norm(block_text(e)) == want:
                pairs[j] = i
                taken.add(i)
                break
    for j in [j for j in left_new if j not in pairs]:
        if news[j].kind != "paragraph":
            continue
        best, score = None, SIMILAR
        for i, e in enumerate(olds):
            if i in taken or e.kind != "paragraph" or (e.id and any(x.id == e.id for x in news)):
                continue
            r = difflib.SequenceMatcher(None, _norm(e.text), _norm(news[j].text), autojunk=False).ratio()
            if r >= score:
                best, score = i, r
        if best is not None:
            pairs[j] = best
            taken.add(best)
    return pairs


def diff(old: Document, new: Document) -> list[dict]:
    """Every element of `new` (and every deleted one of `old`, where it was), as entries (see the module doc)."""
    olds, news = old.elements, new.elements
    pairs = pair(old, new)
    paired_new = sorted(pairs)
    keep = {paired_new[k] for k in _lis([pairs[j] for j in paired_new])}
    old_to_new = {i: j for j, i in pairs.items()}

    def current_before(i: int, inserted: set[int]) -> Optional[str]:
        """The current id of the element `old[i]` followed: the nearest earlier one still there (or put back)."""
        for k in range(i - 1, -1, -1):
            if k in old_to_new and old_to_new[k] in keep:
                return news[old_to_new[k]].id or None
            if k in inserted:
                return "old:" + olds[k].id
        return None

    entries: list[dict] = []
    for j, e in enumerate(news):
        nb = block_text(e)
        if j not in pairs:
            entries.append({"para": e.id, "kind": "added", "block": block_kind(e), "old": None, "new": nb})
            continue
        o = olds[pairs[j]]
        ob = block_text(o)
        same = ob == nb
        out = {"para": e.id, "kind": "same" if same else "changed", "block": block_kind(e if not same else o),
               "old": None if same else ob, "new": nb}
        if o.id != e.id:
            out["old_id"] = o.id or None
        if j not in keep:
            out["kind"] = "moved"
            out["old"] = ob
            out["after"] = current_before(pairs[j], set())
        if out["kind"] == "changed" and block_kind(o) != block_kind(e):
            out["block"] = block_kind(o) if block_kind(o) != "text" else block_kind(e)
        entries.append(out)
    # the deleted elements, each after the entry of the element it followed in the old document
    deleted = [i for i in range(len(olds)) if i not in old_to_new]
    for i in deleted:
        o = olds[i]
        ent = {"para": o.id, "kind": "deleted", "block": block_kind(o), "old": block_text(o), "new": None,
               "old_id": o.id or None, "after": current_before(i, set(deleted))}
        anchor = ent["after"]
        if anchor is None:
            pos = 0
            while pos < len(entries) and entries[pos]["kind"] == "deleted":
                pos += 1
        elif anchor.startswith("old:"):
            pos = next(k for k, x in enumerate(entries) if x["kind"] == "deleted" and x["old_id"] == anchor[4:]) + 1
        else:
            pos = next((k for k, x in enumerate(entries) if x["para"] == anchor and x["kind"] != "deleted"),
                       len(entries) - 1) + 1
            while pos < len(entries) and entries[pos]["kind"] == "deleted":
                pos += 1
        entries.insert(pos, ent)
    return entries


def changes(old: Document, new: Document) -> list[dict]:
    """Only the entries that changed something."""
    return [e for e in diff(old, new) if e["kind"] != "same"]


def words(text: Optional[str]) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", text or ""))
