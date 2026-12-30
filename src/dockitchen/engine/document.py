"""Document model: a Markdown document as a list of id-addressed elements.

Markers are HTML comments on the line above an element:
  <!-- t -->  <!-- h:intro -->  <!-- p:p3 -->  <!-- img:hero [placeholder] -->
Paragraph ids drop the "p:" prefix (marker p:p3 is element id p3).

Elements are split at blank lines, except inside a code block: a ``` or ~~~ block is part of one paragraph, blank lines
and `# comments` included. A block saved by 0.7.3 or earlier was split there too, each part under its own marker; it is read
the way it was saved, so the document's text, hashes and ids stay as they were.
"""
from __future__ import annotations

import re
from bisect import bisect_left
from dataclasses import dataclass, field
from typing import Literal, Optional

# `p\d+` alone: an image that kept a paragraph's id, written without `p:` before 0.2.8; read back as that id
MARKER_RE = re.compile(r"^<!--\s*(t|h:\S+|p:\S+|img:\S+|p\d+)(\s+placeholder)?\s*-->$")
IMG_RE = re.compile(r"^!\[(.*)\]\((.*)\)$")
CAPTION_RE = re.compile(r"^\*Caption:\s?(.*)\*$")
HEAD_RE = re.compile(r"^(#{1,3}) (.*)$")
_FENCE_RE = re.compile(r"\s*(`{3,}|~{3,})")
# a marker line as `render` writes it; `t2` (a second title's id) is one here only, never above an element
_IN_CODE_MARKER_RE = re.compile(r"^<!--\s*(t\d*|h:\S+|p:\S+|img:\S+|p\d+)(\s+placeholder)?\s*-->$")


@dataclass
class ImageRef:
    path: str
    alt: str = ""
    caption: str = ""
    placeholder: bool = False


@dataclass
class Element:
    id: str  # "" means unmarked (not yet assigned)
    kind: Literal["title", "heading", "paragraph", "image"]
    level: Optional[int]
    text: str
    image: Optional[ImageRef] = None


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "section"


def _marker_for(e: Element) -> str:
    if not e.id:
        return ""
    if e.kind == "paragraph" or (e.kind == "image" and re.fullmatch(r"p\d+", e.id)):
        body = "p:" + e.id     # an image made by editing a paragraph keeps the paragraph's id, so it round-trips
    else:
        body = e.id
    if e.kind == "image" and e.image and e.image.placeholder:
        body += " placeholder"
    return f"<!-- {body} -->"


def _block_for(lines: list[str], marker: Optional[re.Match]) -> Element:
    eid = ""
    placeholder = False
    if marker:
        m = marker.group(1)
        eid = m[2:] if m.startswith("p:") else m
        placeholder = bool(marker.group(2))
    first = lines[0] if lines else ""
    h = HEAD_RE.match(first) if len(lines) == 1 else None
    if h:
        n = len(h.group(1))
        return Element(eid, "title" if n == 1 else "heading", n, h.group(2))
    im = IMG_RE.match(first)
    if im and len(lines) <= 2:
        cap = ""
        if len(lines) == 2:
            c = CAPTION_RE.match(lines[1])
            if c:
                cap = c.group(1)
            else:
                im = None
        if im:
            return Element(eid, "image", None, "",
                           ImageRef(im.group(2), im.group(1), cap, placeholder))
    return Element(eid, "paragraph", None, "\n".join(lines))


def fence(line: str) -> Optional[tuple[str, int, bool]]:
    """(mark character, its length, whether a language follows) when the line opens or closes a code block."""
    m = _FENCE_RE.match(line)
    if not m or "`" in line[m.end():]:
        return None
    return m.group(1)[0], len(m.group(1)), bool(line[m.end():].strip())


def code_ends(lines: list[str]) -> dict[int, int]:
    """{line that can open a code block: the line that closes it}. A block nothing closes is left out, so it never
    takes in the rest of the document. The closing line has the same mark, at least as long, and no language. A block
    with a language inside one of the same mark is counted, so the outer block ends at its own last line.

    One pass per mark, however many blocks are open: a line's depth goes up at each fence with a language and down at
    each one without, and a block ends at the first later fence below its own depth (`waiting` holds the open ones)."""
    fences = [(i, f) for i, ln in enumerate(lines) if (f := fence(ln))]
    ends: dict[int, int] = {}
    for char, size in {f[:2] for _, f in fences}:
        depth, waiting = 0, []          # waiting: (line, depth just after it, whether it has this very mark)
        for i, (c, n, language) in fences:
            if c != char or n < size:
                continue
            depth += 1 if language else -1
            while waiting and waiting[-1][1] > depth:
                j, _, own = waiting.pop()
                if own:
                    ends[j] = i
            waiting.append((i, depth, n == size))
    return ends


@dataclass
class Document:
    elements: list[Element] = field(default_factory=list)

    @classmethod
    def parse(cls, text: str, whole_code: bool = True) -> "Document":
        """`whole_code=False`: split code blocks at their blank lines too, as 0.7.3 did (the output of a step made
        then, so its replay gives the same ids)."""
        blocks: list[list[str]] = []
        cur: list[str] = []
        src, k = text.split("\n"), 0
        ends = code_ends(src) if whole_code else {}
        # a marker with a blank line above it, inside a code block: the block was saved in parts
        parts = [i for i in range(1, len(src)) if not src[i - 1].strip() and _IN_CODE_MARKER_RE.match(src[i].strip())] \
            if ends else []
        while k < len(src):
            end = ends.get(k)
            if end is not None and bisect_left(parts, k + 1) == bisect_left(parts, end):
                cur += src[k:end + 1]
                k = end
            elif src[k].strip():
                cur.append(src[k])
            elif cur:
                blocks.append(cur)
                cur = []
            k += 1
        if cur:
            blocks.append(cur)
        elements: list[Element] = []
        pending: Optional[re.Match] = None
        i = 0
        while i < len(blocks):
            lines = blocks[i]
            i += 1
            m = MARKER_RE.match(lines[0].strip())
            if m:
                lines = lines[1:]
                while lines and MARKER_RE.match(lines[0].strip()):   # stale markers stacked under it (pre-0.2.8 images): the first one wins
                    lines = lines[1:]
                if not lines:  # marker alone: attaches to the next block
                    pending = m
                    continue
            else:
                m, pending = pending, None
            pending = None
            if len(lines) > 1 and HEAD_RE.match(lines[0]):
                # A heading glued to the text below it (no blank line): the heading
                # is its own element and the rest is the next (unmarked) block.
                blocks.insert(i, lines[1:])
                lines = lines[:1]
            elements.append(_block_for(lines, m))
        return cls(elements)

    def render(self, markers: bool = True) -> str:
        blocks = []
        for e in self.elements:
            if e.kind in ("title", "heading"):
                body = "#" * (e.level or 1) + " " + e.text
            elif e.kind == "image":
                im = e.image
                body = f"![{im.alt}]({im.path})"
                if im.caption:
                    body += f"\n*Caption: {im.caption}*"
            else:
                body = e.text
            mk = _marker_for(e) if markers else ""
            blocks.append(mk + "\n" + body if mk else body)
        return "\n\n".join(blocks) + "\n" if blocks else ""

    # -- lookup ---------------------------------------------------------
    def ids(self) -> list[str]:
        return [e.id for e in self.elements]

    def _index(self, id: str) -> int:
        for i, e in enumerate(self.elements):
            if e.id and e.id == id:
                return i
        raise KeyError(id)

    @staticmethod
    def _sub(id: str):
        m = re.fullmatch(r"(img:.+)\.(caption|alt)", id)
        return (m.group(1), m.group(2)) if m else None

    def get(self, id: str) -> Element:
        sub = self._sub(id)
        if sub and sub[0] in self.ids():
            img = self.elements[self._index(sub[0])].image
            return Element(id, "paragraph", None, getattr(img, sub[1]), None)
        return self.elements[self._index(id)]

    def replace(self, id: str, new) -> None:
        sub = self._sub(id)
        if sub and sub[0] in self.ids():
            img = self.elements[self._index(sub[0])].image
            if isinstance(new, list):
                new = new[0]
            setattr(img, sub[1], new.text)
            return
        i = self._index(id)
        new_list = list(new) if isinstance(new, list) else [new]
        self.elements[i:i + 1] = new_list

    # -- scopes ---------------------------------------------------------
    def scope_ids(self, scope: str, target: Optional[str]) -> list[str]:
        if scope == "document":
            return self.ids()
        if scope in ("title", "heading", "paragraph", "image"):
            self._index(target)
            return [target]
        if scope not in ("section", "subsection"):
            raise ValueError(f"unknown scope: {scope}")
        i = self._index(target)
        head = self.elements[i]
        want = 2 if scope == "section" else 3
        if head.kind != "heading" or head.level != want:
            raise ValueError(f"{target} is not a level-{want} heading")
        j = i + 1
        while j < len(self.elements):
            e = self.elements[j]
            if e.kind == "title":
                break
            if e.kind == "heading" and (scope == "subsection" or e.level == 2):
                break
            j += 1
        return [e.id for e in self.elements[i:j]]

    def insert_section(self, section_id: str, elements: list[Element], position: str) -> None:
        """Insert `elements` (a new section; `section_id` names it and is given
        to a leading unmarked heading) at start | end | after:<section id>."""
        if elements and not elements[0].id and elements[0].kind == "heading":
            elements[0].id = section_id
        if position == "start":
            idx = 1 if self.elements and self.elements[0].kind == "title" else 0
        elif position == "end":
            idx = len(self.elements)
        elif position.startswith("after:"):
            target = position[len("after:"):]
            try:
                i = self._index(target)
            except KeyError:
                raise ValueError(f"unknown position target: {target}")
            h = self.elements[i]
            if h.kind != "heading":
                raise ValueError(f"position target is not a section: {target}")
            scope = "section" if h.level == 2 else "subsection"
            idx = i + len(self.scope_ids(scope, target))
        else:
            raise ValueError(f"unknown position: {position}")
        self.elements[idx:idx] = elements

    # -- ids ------------------------------------------------------------
    def assign_ids(self, used: set[str]) -> dict[str, str]:
        taken = set(used) | {e.id for e in self.elements if e.id}
        nums = [int(m.group(1)) for x in taken if (m := re.fullmatch(r"p(\d+)", x))]
        pn = max(nums, default=0)
        imgn = max([int(m.group(1)) for x in taken if (m := re.fullmatch(r"img:(\d+)", x))],
                   default=0)
        new: dict[str, str] = {}
        section = ""
        for e in self.elements:
            if e.id:
                if e.kind == "heading" and e.level == 2:
                    section = e.id[2:] if e.id.startswith("h:") else e.id
                continue
            if e.kind == "paragraph":
                pn += 1
                e.id = f"p{pn}"
            elif e.kind == "title":
                e.id = "t"
                k = 1
                while e.id in taken:
                    k += 1
                    e.id = f"t{k}"
            elif e.kind == "heading":
                slug = _slug(e.text)
                base = f"h:{slug}" if e.level == 2 else f"h:{section}.{slug}" if section else f"h:{slug}"
                e.id, k = base, 1
                while e.id in taken:
                    k += 1
                    e.id = f"{base}-{k}"
                if e.level == 2:
                    section = e.id[2:]
            else:
                imgn += 1
                e.id = f"img:{imgn}"
            taken.add(e.id)
            new[e.id] = e.kind
        return new


# "need" inside the brackets: `[Image credit: Getty]` and `[Image 1]` are prose, not requests (2026-12-14)
_IMAGE_REQUEST_RE = re.compile(r"^\[image\b[^\]]*\bneed[^\]]*\]$", re.I)


def image_requests_to_placeholders(doc: Document, used: set[str]) -> Document:
    """A model's image request (a `[image needed: ...]` paragraph, or an image whose path is a bracketed slot such as
    `images/out/[image file needed]`) becomes a real placeholder element: `pending` path, its own id kept (a `p<n>` id
    renders `<!-- p:pN placeholder -->`, the 0.2.8 rule), a fresh `img:<n>` only when it has none (2026-12-14).
    `used`: ids taken elsewhere in the document's history, so new ids are never reused. Real images are untouched."""
    taken = set(used) | {e.id for e in doc.elements if e.id}
    n = max([int(m.group(1)) for x in taken if (m := re.fullmatch(r"img:(\d+)", x))], default=0)
    out: list[Element] = []
    for e in doc.elements:
        alt, caption = None, ""
        if e.kind == "paragraph" and _IMAGE_REQUEST_RE.match(e.text.strip()):
            body = e.text.strip()[1:-1]
            alt = body.split(":", 1)[1].strip() if ":" in body else body.strip()
        elif e.kind == "image" and e.image and "[" in e.image.path:
            alt, caption = e.image.alt, e.image.caption
        if alt is None:
            out.append(e)
            continue
        if not e.id:
            n += 1
        out.append(Element(e.id or f"img:{n}", "image", None, "", ImageRef("pending", alt, caption, True)))
    return Document(out)
