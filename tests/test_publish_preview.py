"""The LinkedIn preview (Step 2.5, Task 12): Markdown as plain text, the 3,000-character limit and the cut before
"…see more" at 210 characters."""
from dockitchen.publishers import preview


def test_linkedin_plain_text():
    md = ("<!-- p1 -->\n# A **bold** title\n\nSome `code`, a [link](https://example.com/x) and _emphasis_ and "
          "**strong** text.\n\n- first item\n* second [item](u)\n\n![alt](img/a.png)\n\n---\n\n## FAQ\n\nA question?\n")
    r = preview.linkedin(md)
    assert r["text"] == ("A bold title\n\nSome code, a link and emphasis and strong text.\n\n• first item\n"
                         "• second item\n\nFAQ\n\nA question?")
    for mark in ("**", "_", "`", "[", "](", "<!--", "#"):
        assert mark not in r["text"], mark
    assert r["limit"] == 3000 and r["cut_at"] == 210


def test_count_and_over_3000():
    ok = preview.linkedin("a" * 3000)
    assert ok["chars"] == 3000 and ok["over"] is False
    over = preview.linkedin("a" * 3001)
    assert over["chars"] == 3001 and over["over"] is True
    # the count is of the plain text, not of the Markdown marks
    assert preview.linkedin("**" + "a" * 3000 + "**")["over"] is False


def test_see_more_cut_at_210_on_a_space():
    words = " ".join(f"word{i:03d}" for i in range(60))       # 7-character words, single spaces
    r = preview.linkedin(words)
    assert r["see_more"] is True and r["visible"].endswith("…see more")
    body = r["visible"][: -len("…see more")]
    assert len(body) <= 210 and words.startswith(body) and words[len(body)] == " "     # cut on a space, no half word
    assert not body.endswith(" ")
    short = preview.linkedin("Short post.")
    assert short["see_more"] is False and short["visible"] == "Short post."
    exact = preview.linkedin("a" * 210)
    assert exact["see_more"] is False and exact["visible"] == "a" * 210
    unbroken = preview.linkedin("a" * 300)                 # no space to cut at: a hard cut at 210
    assert unbroken["visible"] == "a" * 210 + "…see more"
