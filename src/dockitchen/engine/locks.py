"""Locks: the facts a candidate revision must keep (recipe/locks.yaml)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional


from dockitchen.engine.config import doc_paths
from dockitchen.engine.document import Document
from dockitchen.engine import memo

_MONTHS = ("January|February|March|April|May|June|July|August|September|October|"
           "November|December")
_DATE_RE = re.compile(rf"\b(?:{_MONTHS})\s+\d{{1,2}}(?:,\s*\d{{4}})?\b")
_NUM_RE = re.compile(r"\$?\d+(?:,\d{3})*(?:\.\d+)?%?(?:\s+(?:million|billion|trillion|thousand)\b)?")
_URL_RE = re.compile(r"https?://[^\s)\]>\"'”]+")
_QUOTE_RE = re.compile(r"\"([^\"]+)\"|“([^”]+)”")


@dataclass
class Locks:
    thesis: Optional[str] = None
    must_keep: list[str] = field(default_factory=list)
    no_new_numbers: bool = False
    words: Optional[tuple[int, int]] = None
    facts: list[str] = field(default_factory=list)  # verified facts a candidate may add; not required


def numbers_in(text: str) -> set[str]:
    """Number tokens: dates, money, percents, unit numbers, plain figures."""
    out = {m.group(0) for m in _DATE_RE.finditer(text)}
    rest = _DATE_RE.sub(" ", _URL_RE.sub(" ", text))
    out |= {m.group(0).strip() for m in _NUM_RE.finditer(rest)}
    return out


def quoted_phrases(text: str) -> list[str]:
    return [a or b for a, b in _QUOTE_RE.findall(text)]


_DQUOTES = {c: '"' for c in "\u201c\u201d\u201e\u201f\u2033\u00ab\u00bb"}
_SQUOTES = {c: "'" for c in "\u2018\u2019\u201a\u201b\u2032"}
_DASHES = {c: "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"}
_QUOTE_DASH = str.maketrans({**_DQUOTES, **_SQUOTES, **_DASHES, "\u2026": "..."})
_DQUOTES_ONLY = str.maketrans(_DQUOTES)
_LINK_RE = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_EMPHASIS_RE = re.compile(r"[*_`]")
_DASH_SPACE_RE = re.compile(r"\s*-\s*")


def normalize_for_match(s: str, keep_markup: bool = False) -> str:
    """Text as a reader sees it, for matching a reviewer's quote against an element.

    Curly and straight quotes and apostrophes become straight, en and em dashes become
    "-" (spaces around a dash dropped), "\u2026" becomes "...", and whitespace collapses.
    Unless keep_markup, `[text](url)` becomes text, `*`, `_` and backticks go, and the
    text is casefolded. keep_markup=True is for comparing two versions of one element,
    where a changed link or emphasis is a real change.
    """
    s = s.translate(_QUOTE_DASH)
    if not keep_markup:  # reviewers quote a link as "[text]" or just "text"; both match
        s = _EMPHASIS_RE.sub("", _LINK_RE.sub(r"\1", s)).replace("[", "").replace("]", "").casefold()
    return _DASH_SPACE_RE.sub("-", " ".join(s.split()))


def phrase_in(quote: str, text: str) -> bool:
    """A reviewer's quote is in `text` (both normalised). A quote shortened with "..." or
    "\u2026" matches only if every non-empty fragment is in the text."""
    frags = [f.strip() for f in normalize_for_match(quote).split("...")]
    frags = [f for f in frags if f]
    t = normalize_for_match(text)
    return bool(frags) and all(f in t for f in frags)


def all_quotes(text: str) -> list[str]:
    """Every double-quoted span (straight or curly) in `text`."""
    return [q for q in quoted_phrases(text.translate(_DQUOTES_ONLY)) if q]


def first_quote(text: str) -> Optional[str]:
    """The first double-quoted span (straight or curly) in `text`, or None."""
    qs = quoted_phrases(text.translate(_DQUOTES_ONLY))
    return qs[0] if qs else None


def _text_of(doc: Document) -> str:
    return doc.render(markers=False)


def seed_locks(doc_obj: Document) -> Locks:
    text = _text_of(doc_obj)
    title = next((e.text for e in doc_obj.elements if e.kind == "title"), None)
    keep: list[str] = []

    def add(items):
        for x in items:
            if x not in keep:
                keep.append(x)

    add(m.group(0).rstrip(".,;:") for m in _URL_RE.finditer(text))
    sorted_nums = sorted(numbers_in(text), key=lambda n: text.find(n))
    add(sorted_nums)
    add(q for q in quoted_phrases(text) if len(q.split()) >= 4)
    return Locks(thesis=title, must_keep=keep, no_new_numbers=True, words=None)


def load_locks(doc: str) -> Optional[Locks]:
    p = doc_paths(doc).recipe / "locks.yaml"
    if not p.is_file():
        return None
    data = memo.safe_load(p.read_text()) or {}
    words = data.get("words")
    return Locks(thesis=data.get("thesis"),
                 must_keep=[str(x) for x in data.get("must_keep") or []],
                 no_new_numbers=bool(data.get("no_new_numbers", False)),
                 words=(int(words[0]), int(words[1])) if words else None,
                 facts=[str(x) for x in data.get("facts") or []])
