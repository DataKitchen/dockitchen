"""Open slots (2026-12-18): a draft still waiting on a person cannot be published."""
from dockitchen.engine.document import Document
from dockitchen.engine.slots import open_slots, slots_problem

DOC = """<!-- t -->
# Title

<!-- p:p1 -->
Fine text with a [link](https://example.com) and [sic] in it.

<!-- p:p2 -->
More text. [story needed: a real support ticket] Then more.

<!-- p:p3 -->
[need the real number here]

<!-- p:p4 -->
A [Need help?](https://example.com/help) link is not a slot.

<!-- img:hero placeholder -->
![A chart of merges](pending)
"""


def test_finds_notes_and_placeholders_in_order():
    found = open_slots(Document.parse(DOC))
    assert [(s["id"], s["kind"]) for s in found] == [("p2", "note"), ("p3", "note"), ("img:hero", "image")]
    assert found[0]["text"] == "[story needed: a real support ticket]"


def test_problem_names_each_slot():
    msg = slots_problem(Document.parse(DOC))
    assert "3 open slots" in msg and "p2: [story needed" in msg and "img:hero" in msg


def test_clean_draft_has_no_problem():
    clean = "<!-- t -->\n# Title\n\n<!-- p:p1 -->\nAll done, see [the docs](https://example.com).\n"
    assert open_slots(Document.parse(clean)) == []
    assert slots_problem(Document.parse(clean)) is None
    assert slots_problem(None) is None


def test_other_editorial_markers():
    for marker in ("[TK]", "[TODO: date]", "[citation needed]", "[TBD]"):
        d = Document.parse(f"<!-- p:p1 -->\nText {marker} here.\n")
        assert open_slots(d), marker


def test_any_needed_note_is_a_slot():
    """`[fact needed: ...]`, the wording the starter pack's voice and template ask for, went out unnoticed."""
    from dockitchen.engine.slots import without_slots
    for marker in ("[fact needed: how long setup takes]", "[Fact needed]", "[number needed: hours saved]",
                   "[customer quote needed: why they switched]", "[image needed: a chart]", "[needed: the date]"):
        d = Document.parse(f"<!-- p:p1 -->\nSetup is quick. It takes {marker} on a laptop.\n")
        assert [s["text"] for s in open_slots(d)] == [marker]
        assert slots_problem(d)
        assert without_slots(d.elements[0].text)[0] == "Setup is quick."


def test_needed_in_prose_is_not_a_slot():
    for text in ("Open to all [no experience needed] this week.", "See [what is needed: a list](https://example.com).",
                 "Quote `[fact needed: ...]` in code.", "It said [sic] that help was needed: now."):
        assert open_slots(Document.parse(f"<!-- p:p1 -->\n{text}\n")) == [], text


def test_heading_warnings_flat_and_bold():
    from dockitchen.engine.slots import heading_warnings
    body = "\n\n".join(f"<!-- h:s{i} -->\n## **Section {i}**\n\n<!-- p:p{i} -->\nText." for i in range(7))
    faq = "\n\n<!-- h:faq -->\n## FAQ\n\n<!-- h:faq.q -->\n### Why?\n\n<!-- p:p99 -->\nBecause."
    w = heading_warnings(Document.parse("<!-- t -->\n# T\n\n" + body + faq))
    assert any("all 7 section headings are level 2" in x for x in w)
    assert any("bold markup" in x for x in w)
    mixed = "<!-- t -->\n# T\n\n" + "\n\n".join(
        f"<!-- h:s{i} -->\n{'##' if i % 2 else '###'} Section {i}\n\n<!-- p:p{i} -->\nText." for i in range(7))
    assert heading_warnings(Document.parse(mixed)) == []


def test_quoted_markers_in_code_and_reference_links_are_not_slots():
    d = Document.parse("<!-- p:p1 -->\nThe agent left `[TODO]` markers and a [Need for speed][1] link.\n\n"
                       "<!-- p:p2 -->\n```\n# [TODO] fix\n```\n")
    assert open_slots(d) == []
    assert open_slots(Document.parse("<!-- p:p1 -->\nReal note [TODO: date] here, `[TODO]` quoted.\n"))


def test_without_slots_takes_the_whole_sentence_lead_in_and_all():
    from dockitchen.engine.slots import without_slots
    lead = "Here is what that looks like in practice: [story needed: a real time a team forgot why]."
    assert without_slots(f"Teams forget. {lead} So write it down.") == ("Teams forget. So write it down.", [lead])
    # a slot followed by a capital letter is its own sentence; the next one stays
    assert without_slots("More text. [story needed: a ticket] Then more.") == (
        "More text. Then more.", ["[story needed: a ticket]"])
    # mid-sentence: the sentence goes, never half of it
    assert without_slots("We cut costs by [need the real number here] percent, which matters. Next.")[0] == "Next."
    assert without_slots("[need the real number here]") == ("", ["[need the real number here]"])
    assert without_slots("- one\n- [TODO] fill\n- three")[0] == "- one\n- three"
    # code and links are not slots; no slot, no change
    assert without_slots("Quote `[TODO]` here. A [Need help?](https://x.io) link.") == (
        "Quote `[TODO]` here. A [Need help?](https://x.io) link.", [])
