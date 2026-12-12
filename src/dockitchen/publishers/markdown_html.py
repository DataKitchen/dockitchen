"""A small Markdown to HTML converter on the standard library (Step 2.2b Task 9).

It covers what DocKitchen documents use: ATX headings, paragraphs, bullet and numbered lists (nested, with code
blocks inside items), fenced code, block quotes, rules, pipe tables, and inline code, emphasis, links, images and
autolinks. Raw HTML in the source is never passed through: every `<`, `&` and quote in text and in attribute values
is escaped, and a link to `javascript:`, `vbscript:` or `data:` loses its URL. The output is deterministic.

    convert(markdown) -> html          # blocks, one per line
    inline(text) -> html               # one line of inline Markdown
    attr(text) -> str                  # an attribute value, escaped (for callers that build tags)
"""
from __future__ import annotations

import html
import re

_PUNCT = set("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
_UNSAFE_SCHEMES = {"javascript", "vbscript", "data"}


def attr(text: str) -> str:
    return html.escape(text, quote=True)


def _safe_url(url: str) -> str:
    m = re.match(r"([a-zA-Z][a-zA-Z0-9+.\-]*):", re.sub(r"[\x00-\x20]", "", url))
    return "" if m and m.group(1).lower() in _UNSAFE_SCHEMES else url


# -- inline ---------------------------------------------------------------------------------------------------------

_AUTOLINK = re.compile(r"<((?:https?://|mailto:)[^\s<>]+)>")


def _link_at(text: str, i: int):
    """(html, end) for `[text](dest "title")` or `![alt](dest)` starting at text[i], else None."""
    image = text[i] == "!"
    start = i + (2 if image else 1)
    depth, j = 1, start
    while j < len(text) and depth:
        c = text[j]
        if c == "\\":
            j += 2
            continue
        depth += (c == "[") - (c == "]")
        j += 1
    if depth or j >= len(text) or text[j] != "(":
        return None
    label = text[start:j - 1]
    j += 1
    while j < len(text) and text[j] in " \t\n":
        j += 1
    if j < len(text) and text[j] == "<":
        end = text.find(">", j)
        if end < 0:
            return None
        dest, j = text[j + 1:end], end + 1
    else:
        k, parens = j, 0
        while k < len(text) and not text[k].isspace():
            if text[k] == "(":
                parens += 1
            elif text[k] == ")":
                if parens == 0:
                    break
                parens -= 1
            k += 1
        dest, j = text[j:k], k
    title = ""
    m = re.compile(r"\s+([\"'])(.*?)\1").match(text, j)
    if m:
        title, j = m.group(2), m.end()
    while j < len(text) and text[j] in " \t\n":
        j += 1
    if j >= len(text) or text[j] != ")":
        return None
    t = f' title="{attr(title)}"' if title else ""
    if image:
        return f'<img src="{attr(_safe_url(dest))}" alt="{attr(label)}"{t}>', j + 1
    return f'<a href="{attr(_safe_url(dest))}"{t}>{inline(label)}</a>', j + 1


_STRONG_EM = re.compile(r"(?<![\w*])\*\*\*(?=[^\s*])(.+?)(?<=[^\s*])\*\*\*(?![\w*])")
_STRONG = re.compile(r"(?<![\w*])\*\*(?=\S)(.+?)(?<=\S)\*\*(?!\*)|(?<![\w_])__(?=\S)(.+?)(?<=\S)__(?![\w_])")
_EM = re.compile(r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])|(?<![\w_])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![\w_])")
_DEL = re.compile(r"(?<!~)~~(?=\S)(.+?)(?<=\S)~~(?!~)")
_SENTINEL = re.compile(r"\x00(\d+)\x00")


def inline(text: str) -> str:
    """One run of inline Markdown as HTML. Code spans, links, images and escapes are set aside first, so emphasis
    never reaches into them and nothing they hold is read as Markdown."""
    text = text.replace("\x00", "")
    held: list[str] = []

    def hold(h: str) -> str:
        held.append(h)
        return f"\x00{len(held) - 1}\x00"

    buf: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n and text[i + 1] in _PUNCT:
            buf.append(hold(attr(text[i + 1])))
            i += 2
        elif c == "`":
            j = i
            while j < n and text[j] == "`":
                j += 1
            close = re.compile(r"(?<!`)" + "`" * (j - i) + r"(?!`)").search(text, j)
            if close is None:
                buf.append(text[i:j])
                i = j
                continue
            code = text[j:close.start()].replace("\n", " ")
            if len(code) > 2 and code[0] == code[-1] == " " and code.strip(" "):
                code = code[1:-1]
            buf.append(hold(f"<code>{html.escape(code, quote=False)}</code>"))
            i = close.end()
        elif c == "[" or (c == "!" and text[i + 1:i + 2] == "["):
            found = _link_at(text, i)
            if found:
                buf.append(hold(found[0]))
                i = found[1]
            else:
                buf.append(c)
                i += 1
        elif c == "<" and (m := _AUTOLINK.match(text, i)):
            buf.append(hold(f'<a href="{attr(m.group(1))}">{html.escape(m.group(1), quote=False)}</a>'))
            i = m.end()
        else:
            buf.append(c)
            i += 1
    out = html.escape("".join(buf), quote=True)
    out = _STRONG_EM.sub(r"<em><strong>\1</strong></em>", out)
    out = _STRONG.sub(lambda m: f"<strong>{m.group(1) or m.group(2)}</strong>", out)
    out = _EM.sub(lambda m: f"<em>{m.group(1) or m.group(2)}</em>", out)
    out = _DEL.sub(r"<del>\1</del>", out)
    return _SENTINEL.sub(lambda m: held[int(m.group(1))], out)


# -- blocks ---------------------------------------------------------------------------------------------------------

_FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})\s*(.*)$")
_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_RULE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_QUOTE = re.compile(r"^ {0,3}>[ ]?(.*)$")
_ITEM = re.compile(r"^( *)([-*+]|\d{1,9}[.)])(?:( +)(.*)|)$")
_COMMENT = re.compile(r"^\s*<!--.*-->\s*$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")


def _item(line: str):
    """(indent, marker, content column, text) when the line starts a list item, else None."""
    m = _ITEM.match(line)
    if not m or _RULE.match(line):
        return None
    indent, marker, spaces, text = len(m.group(1)), m.group(2), m.group(3) or " ", m.group(4) or ""
    gap = len(spaces) if 0 < len(spaces) <= 4 and text else 1
    return indent, marker, indent + len(marker) + gap, text if len(spaces) <= 4 else " " * (len(spaces) - 1) + text


def _cells(row: str) -> list[str]:
    row = row.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|") and not row.endswith("\\|"):
        row = row[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", row)]


def _starts_table(lines: list[str], i: int) -> bool:
    return "|" in lines[i] and i + 1 < len(lines) and "-" in lines[i + 1] and bool(_TABLE_SEP.match(lines[i + 1])) \
        and len(_cells(lines[i])) == len(_cells(lines[i + 1]))


def _interrupts(lines: list[str], i: int) -> bool:
    """Whether the line at i ends a paragraph that is running."""
    line = lines[i]
    if _FENCE.match(line) or _HEADING.match(line) or _RULE.match(line) or _QUOTE.match(line) or _starts_table(lines, i):
        return True
    it = _item(line)
    return bool(it and it[3] and it[1] in ("-", "*", "+", "1.", "1)"))


def _table(lines: list[str], i: int) -> tuple[str, int]:
    head, aligns = _cells(lines[i]), []
    for c in _cells(lines[i + 1]):
        aligns.append({(True, True): "center", (True, False): "left", (False, True): "right"}.get(
            (c.startswith(":"), c.endswith(":")), ""))

    def row(cells: list[str], tag: str) -> str:
        cells = (cells + [""] * len(head))[:len(head)]
        style = lambda a: f' style="text-align:{a}"' if a else ""  # noqa: E731
        return "<tr>" + "".join(f"<{tag}{style(a)}>{inline(c)}</{tag}>" for c, a in zip(cells, aligns)) + "</tr>"

    i += 2
    body = []
    while i < len(lines) and lines[i].strip() and "|" in lines[i]:
        body.append(row(_cells(lines[i]), "td"))
        i += 1
    out = f"<table>\n<thead>\n{row(head, 'th')}\n</thead>"
    if body:
        out += "\n<tbody>\n" + "\n".join(body) + "\n</tbody>"
    return out + "\n</table>", i


def _list(lines: list[str], i: int) -> tuple[str, int]:
    first = _item(lines[i])
    ordered = first[1][0].isdigit()
    items: list[str] = []
    n = len(lines)
    while i < n:
        it = _item(lines[i])
        if it is None or it[1][0].isdigit() != ordered:
            break
        indent, marker, col, text = it
        body = [text]
        i += 1
        while i < n:
            line = lines[i]
            if not line.strip():
                j = i
                while j < n and not lines[j].strip():
                    j += 1
                if j < n and len(lines[j]) - len(lines[j].lstrip(" ")) >= col:
                    body.extend([""] * (j - i))
                    i = j
                    continue
                break
            lead = len(line) - len(line.lstrip(" "))
            if lead >= col:
                body.append(line[col:])
            elif _item(line) is not None or _interrupts(lines, i):
                break
            elif body[-1].strip():
                body.append(line.strip())              # a lazy continuation of the item's paragraph
            else:
                break
            i += 1
        blocks = _blocks(body)
        blocks = [b[3:-4] if b.startswith("<p>") and b.endswith("</p>") and b.count("<p>") == 1 else b
                  for b in blocks]
        items.append(f"<li>{chr(10).join(blocks)}</li>")
        while i < n and not lines[i].strip() and i + 1 < n and (nxt := _item(lines[i + 1])) \
                and nxt[1][0].isdigit() == ordered and nxt[0] == first[0]:
            i += 1                                      # a blank line between items of one list
    tag = "ol" if ordered else "ul"
    start = ""
    if ordered:
        num = int(re.match(r"\d+", first[1]).group())
        start = f' start="{num}"' if num != 1 else ""
    return f"<{tag}{start}>\n" + "\n".join(items) + f"\n</{tag}>", i


def _blocks(lines: list[str]) -> list[str]:
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if not line.strip() or _COMMENT.match(line):
            i += 1
        elif (m := _FENCE.match(line)) and not (m.group(2)[0] == "`" and "`" in m.group(3)):
            indent, fence, info = len(m.group(1)), m.group(2), m.group(3)
            close = re.compile(rf"^ {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}\s*$")
            i += 1
            code = []
            while i < n and not close.match(lines[i]):
                code.append(re.sub(rf"^ {{0,{indent}}}", "", lines[i]))
                i += 1
            i += 1
            lang = info.split()[0] if info.split() else ""
            cls = f' class="language-{attr(lang)}"' if lang else ""
            body = html.escape("\n".join(code), quote=False)
            out.append(f"<pre><code{cls}>{body}{chr(10) if code else ''}</code></pre>")
        elif m := _HEADING.match(line):
            lvl = len(m.group(1))
            out.append(f"<h{lvl}>{inline(m.group(2) or '')}</h{lvl}>")
            i += 1
        elif _RULE.match(line):
            out.append("<hr>")
            i += 1
        elif _QUOTE.match(line):
            quoted = []
            while i < n and (m := _QUOTE.match(lines[i])):
                quoted.append(m.group(1))
                i += 1
            out.append("<blockquote>\n" + "\n".join(_blocks(quoted)) + "\n</blockquote>")
        elif _item(line) is not None:
            block, i = _list(lines, i)
            out.append(block)
        elif _starts_table(lines, i):
            block, i = _table(lines, i)
            out.append(block)
        else:
            para = [line.strip()]
            i += 1
            while i < n and lines[i].strip() and not _interrupts(lines, i):
                para.append(lines[i].strip())
                i += 1
            out.append(f"<p>{inline(chr(10).join(para))}</p>")
    return out


def convert(text: str) -> str:
    """The Markdown as HTML: one block per line (a list, table or code block may span several), ending in a newline,
    or the empty string for empty input."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines[-1] == "":
        lines.pop()
    blocks = _blocks(lines)
    return "".join(b + "\n" for b in blocks)
