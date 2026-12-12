"""The destination interface (Step 2.2b Task 8) and the helpers the bundled destinations share.

A destination is where a finished document goes. It has a `name`, `validate(settings)` (a list of problems, run
before anything is published), `preview(doc, settings)` (what a publish would do, as text) and
`publish(doc, settings, dry_run=False)`. It may also have `update`, `unpublish` and `status`. A failure is a
`ValueError` with the reason: the publish stops and nothing is recorded.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol, runtime_checkable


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


_INLINE = [(re.compile(r"`([^`]+)`"), r"<code>\1</code>"),
           (re.compile(r"\*\*([^*]+)\*\*"), r"<strong>\1</strong>"),
           (re.compile(r"(?<![*\w])\*([^*\n]+)\*(?![*\w])"), r"<em>\1</em>"),
           (re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)"), r'<a href="\2">\1</a>')]


_NUM = re.compile(r"^\d+[.)] ")


def _inline(text: str) -> str:
    out = html.escape(text, quote=False)
    for rx, sub in _INLINE:
        out = rx.sub(sub, out)
    return out


def html_of(doc) -> str:
    """A small, dependency-free HTML rendering of the document: headings, paragraphs, lists, code, images."""
    out: list[str] = []
    for e in doc.elements:
        if e.kind in ("title", "heading"):
            n = min(max(e.level or 1, 1), 6)
            out.append(f"<h{n}>{_inline(e.text)}</h{n}>")
        elif e.kind == "image":
            im = e.image
            fig = f'<img src="{html.escape(im.path)}" alt="{html.escape(im.alt)}">'
            if im.caption:
                fig += f"<figcaption>{_inline(im.caption)}</figcaption>"
            out.append(f"<figure>{fig}</figure>")
        else:
            lines = e.text.split("\n")
            if lines[0].startswith("```"):
                body = [ln for ln in lines[1:] if not ln.startswith("```")]
                out.append("<pre><code>" + html.escape("\n".join(body), quote=False) + "</code></pre>")
            elif all(re.match(r"[-*] ", ln) for ln in lines):
                out.append("<ul>" + "".join(f"<li>{_inline(ln[2:])}</li>" for ln in lines) + "</ul>")
            elif all(re.match(r"\d+[.)] ", ln) for ln in lines):
                items = [_inline(_NUM.sub("", ln)) for ln in lines]
                out.append("<ol>" + "".join(f"<li>{i}</li>" for i in items) + "</ol>")
            else:
                out.append(f"<p>{_inline(' '.join(lines))}</p>")
    return "\n".join(out) + "\n"
