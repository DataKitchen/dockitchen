"""current.html: the current document as a reading page, images included.

Requirement (2026-11-10): "at the end of each writer loop generate a webpage with the document
and images, if any". Written next to current.md every time Writer refreshes it. Image
paths stay relative to the document root, so the page opens straight from disk, and
page_files() lists them for publishing it elsewhere (an Artifact's `files` map)."""
from __future__ import annotations

import html
import re
from dataclasses import replace
from pathlib import Path
from urllib.parse import quote

from dockitchen.engine.document import Document, Element

CSS = """
:root{--bg:#f7f9f7;--fg:#14202e;--mute:#5b6470;--line:#e5e7eb;--g:#138549;--card:#fff}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#12161c;--fg:#e8edf3;--mute:#9aa6b4;--line:#28303a;--g:#4cc38a;--card:#1a1f27}}
:root[data-theme="dark"]{--bg:#12161c;--fg:#e8edf3;--mute:#9aa6b4;--line:#28303a;--g:#4cc38a;--card:#1a1f27}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:17px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,sans-serif}
main{max-width:760px;margin:0 auto;padding:40px 16px 80px}
.meta{color:var(--mute);font-size:13px;margin:0 0 28px}
h1{font-size:38px;line-height:1.15;margin:0 0 10px}h2{font-size:26px;line-height:1.25;margin:44px 0 10px}h3{font-size:19px;margin:28px 0 6px}
p{margin:0 0 16px}a{color:var(--g)}code{font-size:.9em;background:var(--card);border:1px solid var(--line);border-radius:4px;padding:0 4px}
figure{margin:24px 0 28px}figure img{width:100%;height:auto;display:block;border-radius:8px;border:1px solid var(--line);background:#fff}
figcaption{color:var(--mute);font-size:14px;margin-top:8px}.ph{padding:40px 16px;text-align:center;border:2px dashed var(--line);border-radius:8px;color:var(--mute)}
.id{font:11px ui-monospace,Menlo,monospace;color:var(--mute);opacity:.7;margin-right:6px}
pre{margin:0 0 20px;padding:12px 14px;overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:8px;font-size:15px;line-height:1.5}
pre code{padding:0;border:0;background:none}
blockquote{margin:0 0 16px;padding:4px 16px;border-left:3px solid var(--g);color:var(--mute)}
ul,ol{margin:0 0 16px;padding-left:24px}
.tw{overflow-x:auto;margin:0 0 20px}table{border-collapse:collapse;width:100%;font-size:15px;line-height:1.5}
th,td{text-align:left;vertical-align:top;padding:8px 10px;border-bottom:1px solid var(--line)}
th{font-weight:600;border-bottom:2px solid var(--fg)}td:first-child{font-weight:600;white-space:nowrap}
"""


_SAFE_HREF = re.compile(r"(?:https?://|mailto:|#|/|\.{0,2}/|[A-Za-z0-9_-][^:]*\Z)", re.I)


def _link(m: re.Match) -> str:
    """A markdown link: the address keeps its quotes escaped, and only a web, mail, page or relative address is a link
    (never `javascript:` and the like)."""
    url = m.group(2)
    if not _SAFE_HREF.match(url):
        return m.group(0)
    return f'<a href="{url.replace(chr(34), "&quot;").replace(chr(39), "&#x27;")}">{m.group(1)}</a>'


def _inline(t: str) -> str:
    t = html.escape(t, quote=False)
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    t = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", _link, t)
    t = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?![*\w])", r"<em>\1</em>", t)
    return t


_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")
_UL_MARK = re.compile(r"^\s*[-*] ")
_OL_MARK = re.compile(r"^\s*\d+[.)] ")


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _table(lines: list[str]) -> str:
    """A GitHub-style pipe table: header row, separator row, body rows."""
    head = "".join(f"<th>{_inline(c)}</th>" for c in _cells(lines[0]))
    rows = "".join("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in _cells(l)) + "</tr>"
                   for l in lines[2:])
    return f'<div class="tw"><table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>'


_FENCE = re.compile(r"^(\s*)(`{3,}(?=[^`]*$)|~{3,})")     # opens a code block; a language may follow


def _fence_end(lines: list[str], i: int) -> int | None:
    """The line that closes the code block opened at lines[i]: the same mark, at least as long, alone on its line (so
    a four-backtick block can hold a three-backtick one). A block with a language inside one of the same mark is
    counted, so the outer block ends at its own last line. None when nothing closes it."""
    mark = _FENCE.match(lines[i]).group(2)
    same = re.compile(rf"^\s*{re.escape(mark[0])}{{{len(mark)},}}([^`]*)$")
    depth = 1
    for j in range(i + 1, len(lines)):
        if m := same.match(lines[j]):
            depth += 1 if m.group(1).strip(f"{mark[0]} \t") else -1
            if not depth:
                return j
    return None


def _is_open(text: str) -> bool:
    """Whether a code block starts in `text` and does not end there."""
    lines, i = text.splitlines(), 0
    while i < len(lines):
        if _FENCE.match(lines[i]):
            end = _fence_end(lines, i)
            if end is None:
                return True
            i = end
        i += 1
    return False


_TITLE_ID = re.compile(r"^<!-- t\d+ -->\n")      # a second title's marker, which Document.parse leaves in the text


def _join_code(elements: list[Element]) -> list[Element]:
    """The document model splits at blank lines, so a code block with one inside is several elements (a `# comment`
    in it even a title). Here they are one again. A block nothing closes stays as it is, so it never takes in the
    rest of the page."""
    out, i = [], 0
    while i < len(elements):
        e = elements[i]
        i += 1
        if e.kind == "paragraph" and _is_open(e.text):
            text = e.text
            for j in range(i, len(elements)):
                more = Document([replace(elements[j], id="")]).render(markers=False).rstrip("\n")
                text += "\n\n" + _TITLE_ID.sub("", more)
                if ("```" in more or "~~~" in more) and not _is_open(text):
                    e, i = replace(e, text=text), j + 1
                    break
        out.append(e)
    return out


def _text(text: str) -> str:
    """A paragraph element: its code blocks as <pre>, the text around them as blocks."""
    lines, out, run, i = text.strip("\n").splitlines(), [], [], 0
    while i < len(lines):
        m = _FENCE.match(lines[i])
        if not m:
            run.append(lines[i])
            i += 1
            continue
        if run:
            out.append(_block("\n".join(run)))
            run = []
        end = _fence_end(lines, i)
        code = [re.sub(rf"^\s{{0,{len(m.group(1))}}}", "", ln) for ln in lines[i + 1:end]]
        out.append("<pre><code>" + html.escape("\n".join(code), quote=False) + "</code></pre>")
        i = len(lines) if end is None else end + 1
    if any(ln.strip() for ln in run):
        out.append(_block("\n".join(run)))
    return "\n".join(out)


def _block(text: str) -> str:
    lines = text.strip().splitlines()
    if len(lines) >= 2 and lines[0].lstrip().startswith("|") and _TABLE_SEP.match(lines[1]):
        return _table(lines)
    if lines and all(re.match(r"\s*[-*] ", l) for l in lines):
        return "<ul>" + "".join(f"<li>{_inline(_UL_MARK.sub('', l))}</li>" for l in lines) + "</ul>"
    if lines and all(re.match(r"\s*\d+[.)] ", l) for l in lines):
        first = int(re.match(r"\s*(\d+)", lines[0]).group(1))      # a list that goes on after a code block
        return (f'<ol start="{first}">' if first != 1 else "<ol>") + "".join(f"<li>{_inline(_OL_MARK.sub('', l))}</li>" for l in lines) + "</ol>"
    if lines and all(l.startswith(">") for l in lines):
        return "<blockquote>" + _inline(" ".join(l.lstrip("> ") for l in lines)) + "</blockquote>"
    return "<p>" + "<br>".join(_inline(l) for l in lines) + "</p>"


def _img(im, image_base: str | None) -> str:
    if image_base is None:
        return f'<img src="{html.escape(im.path)}" alt="{html.escape(im.alt)}" loading="lazy">'
    src = image_base.rstrip("/") + "/" + quote(im.path, safe="/")
    return f'<img src="{html.escape(src)}" alt="{html.escape(im.alt)}">'


def render_page(doc_text: str, doc_name: str, step: str, show_ids: bool = False, image_base: str | None = None,
                back: str | None = None) -> str:
    """The document as a page. `image_base` (the app's read view): the URL images are served under (each image's
    document-relative path follows it, and none is lazy), instead of the relative path `current.html` keeps. `back`:
    a link to the document's own page, in the header line."""
    d = Document.parse(doc_text)
    out, title = [], doc_name
    for e in _join_code(d.elements):
        tag = f'<span class="id">{html.escape(e.id)}</span>' if show_ids and e.id else ""
        if e.kind == "title":
            title = e.text
            out.append(f"<h1>{tag}{_inline(e.text)}</h1>")
        elif e.kind == "heading":
            lvl = 2 if (e.level or 2) <= 2 else 3
            out.append(f"<h{lvl}>{tag}{_inline(e.text)}</h{lvl}>")
        elif e.kind == "image" and e.image:
            im = e.image
            body = (f'<div class="ph">Image placeholder: {html.escape(im.alt)}</div>' if im.placeholder
                    else _img(im, image_base))
            cap = f"<figcaption>{tag}{_inline(im.caption)}</figcaption>" if im.caption else ""
            out.append(f"<figure>{body}{cap}</figure>")
        elif e.text.strip():
            out.append(_text(e.text))
    link = f' · <a href="{html.escape(back)}">Back to the document</a>' if back else ""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{html.escape(re.sub(r'[*`]', '', title))}</title><style>{CSS}</style></head><body><main>"
            f'<p class="meta">DocKitchen draft · {html.escape(doc_name)} · step {html.escape(step)}{link}</p>'
            + "\n".join(out) + "</main></body></html>\n")


def _repo_rel(p: Path) -> str:
    """p relative to the workspace root (absolute when it lies outside)."""
    from dockitchen.workspace import settings
    try:
        return p.relative_to(settings().root).as_posix()
    except ValueError:
        return str(p)


def page_files(doc_text: str, root: Path) -> dict[str, str]:
    """{relative image path: file path relative to the repo root} for every rendered image the page shows.
    Repo-relative so the tracked current.files.json is the same on every machine; prefix the repo root to publish."""
    d = Document.parse(doc_text)
    out = {}
    for e in d.elements:
        if e.kind == "image" and e.image and not e.image.placeholder:
            p = (root / e.image.path).resolve()
            if p.is_file():
                out[e.image.path] = _repo_rel(p)
    return out
