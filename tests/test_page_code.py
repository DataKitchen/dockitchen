"""Code blocks on the reading page (engine/page.py), behind the Read tab and `current.html`: a <pre>, with no ``` marks
left over, however the document model split the block."""
from __future__ import annotations

import re
import time

from dockitchen.engine.document import Document
from dockitchen.engine.page import render_page


def page(text: str) -> str:
    """The page's body for a document as DocKitchen stores it: parsed, given ids, written with markers."""
    d = Document.parse(text)
    d.assign_ids(set())
    return re.search(r"<main>(.*)</main>", render_page(d.render(), "demo", "s1"), re.S).group(1)


def test_code_block_is_a_pre_and_its_text_is_not_markdown():
    body = page("# T\n\n```sql\nselect *\n  from a\n where x < 1 and *y*\n```\n\nAfter.")
    assert "<pre><code>select *\n  from a\n where x &lt; 1 and *y*</code></pre>" in body
    assert "```" not in body and "<p>After.</p>" in body


def test_blank_lines_and_comments_inside_a_block_stay_in_it():
    body = page("# T\n\n```bash\none\n\n# a comment\n\n- two\n\n![x](y.png)\n```\n\n## Next\n\nAfter.")
    assert "<pre><code>one\n\n# a comment\n\n- two\n\n![x](y.png)</code></pre>" in body
    assert body.count("<h1>") == 1 and "<img" not in body and "<!--" not in body
    assert "<h2>Next</h2>" in body and "<p>After.</p>" in body


def test_a_comment_in_a_block_is_not_the_page_title():
    out = render_page("# Real\n\n```\na\n\n# not a title\n\nb\n```\n", "demo", "s1")
    assert "<title>Real</title>" in out


def test_a_block_can_hold_another():
    body = page("# T\n\n````markdown\nText\n\n```sql\nselect 1\n```\n\nMore\n````\n\nAfter.")
    assert "<pre><code>Text\n\n```sql\nselect 1\n```\n\nMore</code></pre>" in body
    assert body.count("<pre>") == 1 and "<p>After.</p>" in body


def test_tildes():
    assert "<pre><code>a\n```\nb</code></pre>" in page("~~~\na\n```\nb\n~~~")


def test_a_block_against_the_text_around_it():
    body = page("# T\n\nRun this:\n```\ngo\n```\nThen stop.")
    assert "<p>Run this:</p>\n<pre><code>go</code></pre>\n<p>Then stop.</p>" in body


def test_a_block_in_a_list_loses_its_indent_and_the_numbers_go_on():
    body = page("# T\n\n1. First\n   ```\n   go\n     on\n   ```\n2. Second")
    assert "<ol><li>First</li></ol>\n<pre><code>go\n  on</code></pre>\n" in body
    assert '<ol start="2"><li>Second</li></ol>' in body


def test_a_block_nothing_closes_does_not_take_in_the_rest():
    body = page("# T\n\n```\nlost\n\n## Next\n\nAfter.")
    assert "<pre><code>lost</code></pre>" in body
    assert "<h2>Next</h2>" in body and "<p>After.</p>" in body


def test_inline_code_is_still_inline():
    body = page("# T\n\nUse `go` here.\n\n```go``` too.")
    assert "Use <code>go</code> here." in body and "<pre>" not in body


def test_a_block_can_hold_others_with_the_same_mark():
    """A runbook shown in a ```markdown block, its own steps in ```sh blocks: the prose after it stays prose."""
    code = "## One\n\n```sh\na\n```\n\n## Two\n\n```sh manual\nb\n```"
    body = page(f"# T\n\n```markdown\n{code}\n```\n\nAfter.\n\n```sh\nc\n```\n\nLast.")
    assert f"<pre><code>{code}</code></pre>\n<p>After.</p>\n<pre><code>c</code></pre>\n<p>Last.</p>" in body


def test_an_unclosed_block_does_not_end_at_a_later_one():
    body = page("# T\n\n```sql\nlost\n\n## Next\n\n```py\ny\n```\n\nAfter.")
    assert "<h2>Next</h2>" in body and "<pre><code>y</code></pre>" in body and "<p>After.</p>" in body


def test_many_unclosed_blocks_do_not_slow_the_page():
    """Each one was once looked for to the end of the document again: 800 took 39 s."""
    text = "# T\n\n" + "```py\nx = 1\n\n" * 800
    start = time.process_time()
    out = render_page(text, "demo", "s1")
    assert time.process_time() - start < 2
    assert out.count("<pre>") == 800
