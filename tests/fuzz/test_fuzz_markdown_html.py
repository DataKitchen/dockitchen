"""The Markdown-to-HTML converter (publishers/markdown_html.py) on any text: it never fails, never passes raw HTML
through, and never writes a link or image whose URL a browser would run (javascript:, vbscript:, data:)."""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

from hypothesis import example, given
from hypothesis import strategies as st

from dockitchen.publishers import markdown_html

ALLOWED = {"a", "blockquote", "code", "del", "em", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "img", "li", "ol", "p",
           "pre", "strong", "table", "tbody", "td", "th", "thead", "tr", "ul", "br"}
ALLOWED_ATTRS = {"href", "src", "alt", "title", "class", "style", "start", "align", "id"}
UNSAFE = ("javascript:", "vbscript:", "data:")

# Markdown and HTML pieces that a converter has to get right, mixed with any text.
PIECES = [
    "# ", "## ", "> ", "- ", "1. ", "```", "~~~", "    ", "| a | b |\n|---|:-:|\n", "---\n", "\n", "\n\n", "*", "**",
    "_", "__", "~~", "`", "``", "\\", "[", "]", "(", ")", "![", "<", ">", "&", "\"", "'", "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>", "<a href=\"javascript:alert(1)\">x</a>", "javascript:alert(1)", "JaVaScRiPt:x",
    "java\tscript:x", "\x01javascript:x", " data:text/html,<b>", "vbscript:x", "<https://x.example/a>",
    "<mailto:a@b.c>", "&#106;avascript:x", "\"onmouseover=\"alert(1)", "\x00", "https://example.com/a(b)c",
]
markdown = st.lists(st.one_of(st.sampled_from(PIECES), st.text(max_size=12)), max_size=40).map("".join)


class _Tags(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, list[tuple[str, str | None]]]] = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, attrs))

    handle_startendtag = handle_starttag


def _scheme(url: str) -> str:
    """The URL as a browser reads its scheme: C0 controls and spaces dropped, lowercased."""
    return re.sub(r"[\x00-\x20]", "", url).lower()


def _check(out: str) -> None:
    parser = _Tags()
    parser.feed(out)
    parser.close()
    for tag, attrs in parser.tags:
        assert tag in ALLOWED, (tag, out)
        for name, value in attrs:
            assert name in ALLOWED_ATTRS and not name.startswith("on"), (tag, name, out)
            if name in ("href", "src") and value:
                assert not _scheme(value).startswith(UNSAFE), (value, out)


@given(text=markdown)
@example(text="[x](javascript:alert(1))")
@example(text="[x](<java script:alert(1)>)")
@example(text="![x](\x01data:text/html;base64,PHNjcmlwdD4=)")
@example(text="[a](b \"c\" onclick=\"d\")")
@example(text="| <b> | `<i>` |\n|---|---|\n| [x](vbscript:y) | z |")
def test_convert_is_safe_html(text):
    _check(markdown_html.convert(text))


@given(text=markdown)
def test_inline_is_safe_html(text):
    _check(markdown_html.inline(text))


@given(text=st.text(max_size=80))
def test_attr_escapes_every_special_character(text):
    out = markdown_html.attr(text)
    assert not set(out) & set("<>\"'")
    assert html.unescape(out) == text


@given(text=st.text(alphabet=st.characters(blacklist_characters="\\`*_~[]()!#>-+|=:0123456789.\n\r\t "), max_size=60))
def test_plain_text_round_trips(text):
    """Text with no Markdown in it comes back as the same text: escaped, never dropped or read as markup."""
    out = markdown_html.inline(text)
    parser = _Tags()
    parser.feed(out)
    assert parser.tags == []
    assert html.unescape(out) == text.replace("\x00", "")
