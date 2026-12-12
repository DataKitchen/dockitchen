"""The stdlib Markdown to HTML converter (Step 2.2b Task 9) and `base.html_of`, which uses it."""
from dockitchen.publishers.markdown_html import convert, inline


def test_headings_and_paragraphs():
    assert convert("# One\n\n### Three ###\n\nA line\nmore of it.\n") == \
        "<h1>One</h1>\n<h3>Three</h3>\n<p>A line\nmore of it.</p>\n"


def test_emphasis_strong_and_strike():
    assert inline("a *b* and **c** and _d_ and __e__ and ~~f~~ and ***g***") == (
        "a <em>b</em> and <strong>c</strong> and <em>d</em> and <strong>e</strong> and <del>f</del> and "
        "<em><strong>g</strong></em>")


def test_underscores_inside_words_stay():
    assert inline("snake_case_name and 2*3*4") == "snake_case_name and 2*3*4"


def test_inline_code_is_literal():
    assert inline("run `a < b && **x**` now") == "run <code>a &lt; b &amp;&amp; **x**</code> now"


def test_inline_code_span_with_backticks():
    # a longer fence holds shorter backtick runs; one leading and trailing space is dropped
    assert inline("as in `` `sh timeout=600` ``, or") == "as in <code>`sh timeout=600`</code>, or"
    assert inline("see ```` ```sh ```` here") == "see <code>```sh</code> here"


def test_unmatched_backticks_stay_text():
    # the sentence from the Larder answer: an opening run with no closing run of its own length
    out = inline("set it, as in ``` ```sh timeout=600 ```, or pass `--timeout <seconds>`")
    assert "<code>--timeout &lt;seconds&gt;</code>" in out
    assert "<script" not in out and out.count("<code>") >= 1


def test_links_and_images():
    assert inline("[a *b*](https://x.test/p?q=1&r=2 \"T\")") == \
        '<a href="https://x.test/p?q=1&amp;r=2" title="T">a <em>b</em></a>'
    assert inline("![alt text](img/a.png)") == '<img src="img/a.png" alt="alt text">'
    assert inline("<https://x.test>") == '<a href="https://x.test">https://x.test</a>'
    assert inline("[w](https://en.test/a_(b))") == '<a href="https://en.test/a_(b)">w</a>'


def test_quote_in_a_link_url_cannot_break_out_of_the_attribute():
    out = inline('[x](http://a.test/"onmouseover="alert(1))')
    assert out == '<a href="http://a.test/&quot;onmouseover=&quot;alert(1)">x</a>'
    assert '" onmouseover' not in out and "<a href=\"http://a.test/\"" not in out
    img = inline('![a"b](x"y.png)')
    assert img == '<img src="x&quot;y.png" alt="a&quot;b">'


def test_dangerous_url_schemes_are_dropped():
    for url in ("javascript:alert(1)", "JaVaScript:x", "vbscript:x", "data:text/html,x"):
        assert 'href=""' in inline(f"[x]({url})")


def test_text_is_escaped_and_raw_html_is_not_passed_through():
    assert inline("a <b>x</b> & \"q\"") == "a &lt;b&gt;x&lt;/b&gt; &amp; &quot;q&quot;"
    assert convert("<script>alert(1)</script>\n") == "<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>\n"


def test_backslash_escapes():
    assert inline(r"\*not em\* and \[x\](y) and \`tick\`") == "*not em* and [x](y) and `tick`"


def test_unordered_and_ordered_lists():
    assert convert("- a\n- **b**\n* c\n") == "<ul>\n<li>a</li>\n<li><strong>b</strong></li>\n<li>c</li>\n</ul>\n"
    assert convert("1. a\n2) b\n") == "<ol>\n<li>a</li>\n<li>b</li>\n</ol>\n"
    assert convert("3. a\n4. b\n").startswith('<ol start="3">')


def test_nested_list_and_item_continuation():
    out = convert("- a\n  - b\n  - c\n- d\n  more of d\n")
    assert out == ("<ul>\n<li>a\n<ul>\n<li>b</li>\n<li>c</li>\n</ul></li>\n<li>d\nmore of d</li>\n</ul>\n")


def test_fenced_code_keeps_everything_literal():
    out = convert("```sh timeout=600\necho '<x>' # **no**\n\n\nls\n```\n\nafter\n")
    assert out == ('<pre><code class="language-sh">echo \'&lt;x&gt;\' # **no**\n\n\nls\n</code></pre>\n<p>after</p>\n')


def test_longer_fence_holds_a_shorter_one():
    out = convert("````markdown\n## Step\n\n```sh\nls\n```\n````\n")
    assert out == '<pre><code class="language-markdown">## Step\n\n```sh\nls\n```\n</code></pre>\n'


def test_unclosed_fence_runs_to_the_end():
    assert convert("```\nx\n") == "<pre><code>x\n</code></pre>\n"


def test_table_with_alignment_and_inline_markup():
    out = convert("| Name | Count |\n|:-----|------:|\n| `a` | **1** |\n| b | 2 |\n")
    assert out == ('<table>\n<thead>\n<tr><th style="text-align:left">Name</th>'
                   '<th style="text-align:right">Count</th></tr>\n</thead>\n<tbody>\n'
                   '<tr><td style="text-align:left"><code>a</code></td>'
                   '<td style="text-align:right"><strong>1</strong></td></tr>\n'
                   '<tr><td style="text-align:left">b</td><td style="text-align:right">2</td></tr>\n</tbody>\n</table>\n')


def test_blockquote_and_rule_and_comment_lines():
    assert convert("> quoted *text*\n> more\n\n---\n\n<!-- a marker -->\n\nend\n") == \
        "<blockquote>\n<p>quoted <em>text</em>\nmore</p>\n</blockquote>\n<hr>\n<p>end</p>\n"


def test_list_item_may_hold_a_code_block():
    out = convert("1. Install:\n\n   ```sh\n   pip install x\n   ```\n2. Run it\n")
    assert '<li>Install:\n<pre><code class="language-sh">pip install x\n</code></pre></li>' in out
    assert "<li>Run it</li>" in out


def test_empty_input():
    assert convert("") == "" and convert("\n\n") == ""


# -- base.html_of ---------------------------------------------------------------------------------------------------

def test_html_of_uses_the_converter_and_escapes_attributes():
    from dockitchen.engine.document import Document
    from dockitchen.publishers.base import html_of
    doc = Document.parse("<!-- t -->\n# T & U\n\n<!-- p:p1 -->\nSee [x](http://a.test/\"onclick=\"y) and `<b>`.\n\n"
                         "<!-- p:p2 -->\n- one\n- two\n")
    out = html_of(doc)
    assert "<h1>T &amp; U</h1>" in out
    assert 'href="http://a.test/&quot;onclick=&quot;y"' in out
    assert "<code>&lt;b&gt;</code>" in out
    assert "<ul>" in out and "<li>two</li>" in out
