"""The destination interface (Step 2.2b Task 8) and the helpers the bundled destinations share.

A destination is where a finished document goes. It has a `name`, `validate(settings)` (a list of problems, run
before anything is published), `preview(doc, settings)` (what a publish would do, as text) and
`publish(doc, settings, dry_run=False)`. It may also have `update`, `unpublish` and `status`. A failure is a
`ValueError` with the reason: the publish stops and nothing is recorded.

`unpublish(doc, settings, record)` (0.5.2) takes a published document off the destination: `record` is the
document's published.json entry (`path`, `slug`, ...), `doc` the document that was published (None when that step is
gone). It returns a PublishResult whose record names the file it changed as `path`. A destination that can unpublish
only with some settings (a command needs its `unpublish` argv) also has `can_unpublish(settings) -> bool`.
`set_draft` is the website destinations' way: the page stays, with `draft: true` in its front matter.

`drafts` (0.6.2): True when the destination reads a `draft: true` setting and keeps the post off the live site; only
with `publish: agents_live: false`, only such a destination takes an agent's publish (live_gate.py). A `publishers:`
file says so with `DRAFTS = True`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol, runtime_checkable

from .markdown_html import attr, convert, inline


@dataclass
class PublishResult:
    target: str
    record: dict = field(default_factory=dict)


@runtime_checkable
class Destination(Protocol):
    name: str

    def validate(self, settings: dict) -> list[str]: ...

    def preview(self, doc, settings: dict) -> str: ...

    def publish(self, doc, settings: dict, dry_run: bool = False) -> PublishResult: ...


class LegacyFunction:
    """Adapts a publisher function `fn(doc, settings) -> PublishResult` to the interface (publish, and `unpublish` when
    the publisher's file defines `unpublish(doc, settings, record)` beside it)."""

    def __init__(self, fn: Callable, name: str | None = None, unpublish: Callable | None = None, drafts: bool = False):
        self.fn = fn
        self.name = name or getattr(fn, "__name__", "publisher")
        self.drafts = drafts is True        # its file says `DRAFTS = True`: it reads `draft: true` (live_gate.py)
        if callable(unpublish):
            self.unpublish = unpublish

    def __call__(self, doc, settings: dict) -> PublishResult:
        return self.fn(doc, settings)

    def validate(self, settings: dict) -> list[str]:
        return []

    def preview(self, doc, settings: dict) -> str:
        return f"(no preview: {self.name} is a publisher function that publishes directly)"

    def publish(self, doc, settings: dict, dry_run: bool = False) -> PublishResult:
        if dry_run:
            return PublishResult(target="(dry run)", record={})
        return self.fn(doc, settings)


def can_unpublish(dest, settings: dict) -> bool:
    """Can `dest` unpublish with these settings: it has `unpublish`, and its `can_unpublish(settings)`, if it has one,
    says yes."""
    if not callable(getattr(dest, "unpublish", None)):
        return False
    check = getattr(dest, "can_unpublish", None)
    return bool(check(settings)) if callable(check) else True


_FRONT_END = re.compile(r"^---[ \t]*\r?$")
_DRAFT_LINE = re.compile(r"^draft[ \t]*:")


def set_draft(text: str, where: str = "the page") -> str:
    """`text` (a page with YAML front matter between `---` lines) with `draft: true`: an existing top-level `draft:`
    line is replaced, else one is added as the front matter's last line. Every other byte stays as it was. ValueError
    for a page with no front matter."""
    lines = text.splitlines(keepends=True)
    if not lines or not _FRONT_END.match(lines[0].rstrip("\n")):
        raise ValueError(f"{where} has no front matter, so it cannot be marked as a draft")
    end = next((i for i in range(1, len(lines)) if _FRONT_END.match(lines[i].rstrip("\n"))), None)
    if end is None:
        raise ValueError(f"{where}: its front matter has no closing ---")
    nl = "\r\n" if lines[0].endswith("\r\n") else "\n"
    for i in range(1, end):
        if _DRAFT_LINE.match(lines[i]):
            ending = lines[i][len(lines[i].rstrip("\r\n")):] or nl
            lines[i] = "draft: true" + ending
            return "".join(lines)
    lines.insert(end, "draft: true" + nl)
    return "".join(lines)


# -- helpers for the bundled destinations -----------------------------------------------------------------------------

def doc_name(settings: dict) -> str:
    """The document's name: the folder named by the `doc_root` setting the publish command supplies."""
    root = settings.get("doc_root")
    return Path(str(root)).name if root else ""


def title_of(doc) -> str:
    for e in getattr(doc, "elements", []):
        if e.kind == "title":
            return e.text
    return ""


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def slug_of(doc, settings: dict) -> str:
    """The `slug` setting, else the title's, else the document's name."""
    s = settings.get("slug")
    if s:
        slug = slugify(str(s))
        if not slug:
            raise ValueError(f"slug {s!r} has no letters or digits")
        return slug
    return slugify(title_of(doc)) or slugify(doc_name(settings)) or "document"


def markdown_of(doc) -> str:
    return doc.render(markers=False)


def html_of(doc, image_src: dict | None = None) -> str:
    """A small, dependency-free HTML rendering of the document: headings, paragraphs, lists, code, tables, images.
    Text and attribute values are escaped (see `markdown_html`). `image_src` maps an image's path in the document to
    the address to show instead (the service's URL after an upload, publishers/service.py)."""
    out: list[str] = []
    for e in doc.elements:
        if e.kind in ("title", "heading"):
            n = min(max(e.level or 1, 1), 6)
            out.append(f"<h{n}>{inline(e.text)}</h{n}>\n")
        elif e.kind == "image":
            im = e.image
            fig = f'<img src="{attr((image_src or {}).get(im.path, im.path))}" alt="{attr(im.alt)}">'
            if im.caption:
                fig += f"<figcaption>{inline(im.caption)}</figcaption>"
            out.append(f"<figure>{fig}</figure>\n")
        else:
            out.append(convert(e.text))
    return "".join(out)
