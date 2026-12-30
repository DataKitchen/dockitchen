"""Open slots: places a draft is still waiting on a person (2026-12-18, from Aarthy's feedback on the coding-agents
post, where Publish was offered while three `[story needed: ...]` notes were still in the text).

A writing step that needs a fact it does not have leaves a bracketed slot (`[story needed: ...]`, `[need the real
number here]`) or an image placeholder, and asks for it in notes.md. Those are instructions to a person, never
copy. Publishing one prints it on the live page word for word, so every publish path refuses a draft that still
has one, and the canvas greys out its Publish oval with the list.
"""
from __future__ import annotations

import re

from dockitchen.engine.document import Document

# Bracketed notes the writer personas are told to leave (engine/templates/*.md, the writing-editor skill), plus the
# usual editorial markers. Case-insensitive; the bracket must open the note, so prose like "[sic]" or a markdown
# link's "[need help?](url)" text does not match (a link is skipped below). A pack or a workspace words its own slots
# (`[fact needed: ...]`, `[customer quote needed: ...]`), so one to four words then "needed:" is a slot whatever the
# words are. Without the colon only the known ones match: "[no experience needed]" is prose.
SLOT_RE = re.compile(r"\[(?:need(?:ed)?\b|tk\b|todo\b|tbd\b|placeholder\b|fill in\b|"
                     r"(?:story|stories|facts?|numbers?|details?|examples?|quotes?|names?|dates?|image|image file|"
                     r"citation|source) needed\b|"
                     r"(?:[\w'’-]+[ \t]+){1,4}needed[ \t]*:)[^\]]*\]", re.I)


_CODE_RE = re.compile(r"```.*?```|~~~.*?~~~|`[^`\n]*`", re.S)


def _slot_spans(text: str) -> list[tuple[int, int]]:
    """(start, end) of each slot in prose only: code (fenced or inline) is blanked first, since a post may quote
    `[TODO]` on purpose (review, 2026-12-18), and a bracket followed by `(` or `[` is a link, inline or
    reference-style."""
    text = _CODE_RE.sub(lambda m: " " * len(m.group(0)), text)
    return [(m.start(), m.end()) for m in SLOT_RE.finditer(text) if text[m.end():m.end() + 1] not in ("(", "[")]


def _slots_in(text: str) -> list[str]:
    return [text[a:b] for a, b in _slot_spans(text)]


# -- Taking a slot out (0.6, the Publish box's Remove the slot) ----------------------------------------------------
# A first-time user's draft honestly leaves "Here is what that looks like in practice: [story needed: ...]." and the
# Publish box refused it with no way out but hand-editing the paragraph. The rule, kept simple so it never leaves
# half a sentence: every sentence that holds a slot goes, lead-in and all. A sentence ends at . ! or ? followed by a
# space (or the line's end); a slot followed directly by a capital letter, another bracket or the line's end is its
# own sentence. Lines left empty, or holding only a list marker, go too.

_END = re.compile(r"[.!?][\"'”’)\]]*(?=\s|$)")
_MARKER_ONLY = re.compile(r"^\s*(?:[-*+]|\d+[.)])?\s*$")


def _sentence(text: str, a: int, b: int) -> tuple[int, int]:
    """The sentence of `text` holding the slot text[a:b], as (start, end)."""
    line_start = text.rfind("\n", 0, a) + 1
    start = line_start
    for m in _END.finditer(text, line_start, a):
        start = m.end()
    line_end = text.find("\n", b)
    line_end = len(text) if line_end < 0 else line_end
    rest = text[b:line_end]
    lead = rest.lstrip(" \t")
    if not lead or lead[0] in "[" or lead[0].isupper():
        return start, b                          # the slot stands as its own sentence
    m = _END.search(text, b, line_end)
    return start, (m.end() if m else line_end)


def without_slots(text: str) -> tuple[str, list[str]]:
    """`text` with every sentence that holds an open slot taken out: (the new text, the sentences taken out). The new
    text is "" when nothing is left (the paragraph was only slots)."""
    spans = sorted(_sentence(text, a, b) for a, b in _slot_spans(text))
    if not spans:
        return text, []
    merged: list[list[int]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    taken = [" ".join(text[a:b].split()) for a, b in merged]
    out, at = [], 0
    for a, b in merged:
        out.append(text[at:a])
        at = b
    out.append(text[at:])
    lines = [re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in "".join(out).split("\n")]
    lines = [re.sub(r"^((?:[-*+]|\d+[.)])) +", r"\1 ", ln) for ln in lines if not _MARKER_ONLY.match(ln)]
    return "\n".join(lines).strip(), taken


def open_slots(doc: Document) -> list[dict]:
    """Every open slot in the draft, in order: {"id", "kind": "note"|"image", "text"}. `id` is the element's id
    (p3, img:hero), so the canvas and the error can point at it."""
    out = []
    for e in doc.elements:
        if e.kind == "image":
            if e.image and (e.image.placeholder or e.image.path.strip() in ("pending", "")
                            or "[image file needed]" in e.image.path):
                out.append({"id": e.id, "kind": "image",
                            "text": (e.image.alt or e.image.caption or "image placeholder")[:120]})
            continue
        for s in _slots_in(e.text):
            out.append({"id": e.id, "kind": "note", "text": s[:160]})
    return out


def slots_problem(doc: Document | None) -> str | None:
    """One line for a refusal, naming each slot; None when the draft has none."""
    if doc is None:
        return None
    found = open_slots(doc)
    if not found:
        return None
    where = "; ".join(f"{s['id'] or '?'}: {s['text']}" for s in found[:6]) + (" …" if len(found) > 6 else "")
    n = len(found)
    return (f"the draft still has {n} open slot{'s' if n > 1 else ''} waiting on a person ({where}). "
            f"Fill or delete {'each one' if n > 1 else 'it'} before publishing (Remove the slot in the Publish box "
            f"deletes it with no model call): a slot would print on the live page word for word")


# -- Heading levels (2026-12-18) -----------------------------------------------------------------------------------
# Aarthy's post came in from a Google Doc with every section at one level, and the canvas gave her no way to see or
# fix it. Not a refusal (a flat post can be right), a warning check-shape and the Publish box show.

SKIP_SECTIONS = {"key points", "faq", "frequently asked questions"}


def heading_warnings(doc: Document) -> list[str]:
    """What looks wrong with the draft's heading levels: bold markup inside a heading (an import artifact) and a long
    run of headings all at one level. [] when nothing does."""
    out = []
    heads, in_faq = [], False
    for e in doc.elements:
        if e.kind != "heading":
            continue
        if "**" in e.text or e.text.strip().startswith("__"):
            out.append(f"{e.id or 'a heading'} has bold markup inside it ({e.text.strip()[:60]}): an import leftover; "
                       f"the heading level already makes it bold")
        name = e.text.replace("*", "").strip().lower()
        if e.level == 2:
            in_faq = name in SKIP_SECTIONS
            if in_faq:
                continue
        elif in_faq:
            continue                      # FAQ questions are ### by design
        heads.append(e.level)
    if len(heads) >= 6 and len(set(heads)) == 1:
        out.append(f"all {len(heads)} section headings are level {heads[0]} (H{heads[0]}): if some are subsections "
                   f"of the one before, make those H{heads[0] + 1} (an import often loses this)")
    return out
