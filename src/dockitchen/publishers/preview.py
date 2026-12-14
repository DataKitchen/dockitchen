"""Previews of a destination's text for the app's Publish box (Step 2.5, Task 12). A destination opts in with
`preview: <name>` in its file; `linkedin` shows the post as LinkedIn will: plain text, a 3,000-character limit and the
cut after the first 210 characters, where the feed says "…see more" (the spec gives no number; Design call 16g)."""
from __future__ import annotations

import re

LIMIT = 3000
CUT_AT = 210
MORE = "…see more"

_COMMENT = re.compile(r"<!--.*?-->", re.S)
_FENCE = re.compile(r"^\s*(```|~~~)")
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_QUOTE = re.compile(r"^\s{0,3}>\s?")
_RULE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _dunder(m: re.Match) -> str:
    """`__bold__` loses its marks; `__init__` (a lone identifier) is a name, not emphasis, and stays as written."""
    inner = m.group(1)
    return m.group(0) if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", inner) else inner


def _inline(line: str) -> str:
    line = _IMAGE.sub("", line)
    line = _LINK.sub(r"\1", line)
    line = re.sub(r"<(https?://[^>\s]+)>", r"\1", line)
    line = re.sub(r"`([^`]*)`", r"\1", line)
    line = re.sub(r"\*\*(.+?)\*\*", r"\1", line)
    line = re.sub(r"(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)", _dunder, line)
    line = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"\1", line)
    line = re.sub(r"(?<!\w)_(?![\s_])(.+?)(?<![\s_])_(?!\w)", r"\1", line)
    line = re.sub(r"~~(.+?)~~", r"\1", line)
    return line


def plain(markdown: str) -> str:
    """Markdown as the plain text a LinkedIn post holds: headings as lines, list items as "• ", links as their text,
    no emphasis marks, backticks, images, comments or rules; one blank line between blocks."""
    out: list[str] = []
    fenced = False
    for raw in _COMMENT.sub("", markdown or "").splitlines():
        if _FENCE.match(raw):
            fenced = not fenced
            continue
        if fenced:
            out.append(raw.rstrip())
            continue
        line = raw.rstrip()
        if not line.strip():
            out.append("")
            continue
        if _RULE.match(line) or _TABLE_SEP.match(line):
            continue
        m = _HEADING.match(line)
        if m:
            out.append(_inline(m.group(1)))
            continue
        line = _QUOTE.sub("", line)
        m = _BULLET.match(line)
        if m:
            out.append("• " + _inline(m.group(2)))
            continue
        if line.lstrip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            out.append(_inline(" | ".join(c for c in cells if c)))
            continue
        out.append(_inline(line.strip()))
    text = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def linkedin(markdown: str) -> dict:
    """`{text, chars, limit, over, cut_at, visible, see_more}`: the plain text, its length, whether it is over the
    limit, and what the feed shows before "…see more": the first 210 characters cut at the last whitespace."""
    text = plain(markdown)
    see_more = len(text) > CUT_AT
    head = text[:CUT_AT]
    if see_more and not text[CUT_AT].isspace():
        cut = max(head.rfind(" "), head.rfind("\n"), head.rfind("\t"))
        if cut > 0:
            head = head[:cut]
    visible = head.rstrip() + (MORE if see_more else "")
    return {"text": text, "chars": len(text), "limit": LIMIT, "over": len(text) > LIMIT, "cut_at": CUT_AT,
            "visible": visible, "see_more": see_more}
