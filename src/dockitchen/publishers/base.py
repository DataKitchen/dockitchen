"""The destination interface (Step 2.2b Task 8) and the helpers the bundled destinations share.

A destination is where a finished document goes. It has a `name`, `validate(settings)` (a list of problems, run
before anything is published), `preview(doc, settings)` (what a publish would do, as text) and
`publish(doc, settings, dry_run=False)`. It may also have `update`, `unpublish` and `status`. A failure is a
`ValueError` with the reason: the publish stops and nothing is recorded.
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
    """Adapts a publisher function `fn(doc, settings) -> PublishResult` to the interface (publish only)."""

    def __init__(self, fn: Callable, name: str | None = None):
        self.fn = fn
        self.name = name or getattr(fn, "__name__", "publisher")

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


def html_of(doc) -> str:
    """A small, dependency-free HTML rendering of the document: headings, paragraphs, lists, code, tables, images.
    Text and attribute values are escaped (see `markdown_html`)."""
    out: list[str] = []
    for e in doc.elements:
        if e.kind in ("title", "heading"):
            n = min(max(e.level or 1, 1), 6)
            out.append(f"<h{n}>{inline(e.text)}</h{n}>\n")
        elif e.kind == "image":
            im = e.image
            fig = f'<img src="{attr(im.path)}" alt="{attr(im.alt)}">'
            if im.caption:
                fig += f"<figcaption>{inline(im.caption)}</figcaption>"
            out.append(f"<figure>{fig}</figure>\n")
        else:
            out.append(convert(e.text))
    return "".join(out)
