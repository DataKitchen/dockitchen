from dockitchen.engine.document import Document, Element

SAMPLE = """<!-- t -->
# Profile a table in ten minutes

<!-- h:intro -->
## Introduction

<!-- p:p1 -->
Your partner’s CSV arrived broken — at 4pm.

<!-- h:intro.setup -->
### Setup

<!-- p:p2 -->
Line one mentions <!-- not a marker --> inline.
# not a heading because it is inside the paragraph block

<!-- img:hero placeholder -->
![A broken CSV in an inbox](pending)
*Caption: The file that broke Monday.*
"""

def test_round_trip_is_exact():
    assert Document.parse(SAMPLE).render() == SAMPLE

def test_kinds_and_levels():
    d = Document.parse(SAMPLE)
    assert [(e.id, e.kind, e.level) for e in d.elements] == [
        ("t","title",1), ("h:intro","heading",2), ("p1","paragraph",None),
        ("h:intro.setup","heading",3), ("p2","paragraph",None), ("img:hero","image",None)]

def test_hash_line_inside_paragraph_stays_in_paragraph():
    assert "# not a heading" in Document.parse(SAMPLE).get("p2").text

def test_section_scope_includes_subsections():
    assert Document.parse(SAMPLE).scope_ids("section", "h:intro") == ["h:intro","p1","h:intro.setup","p2","img:hero"]

def test_subsection_scope_stops_at_next_heading():
    assert Document.parse(SAMPLE).scope_ids("subsection", "h:intro.setup") == ["h:intro.setup","p2","img:hero"]

def test_replace_paragraph_leaves_rest_untouched():
    d = Document.parse(SAMPLE); d.replace("p1", Element("p1","paragraph",None,"New first line.",None))
    assert d.get("p2").text == Document.parse(SAMPLE).get("p2").text and "New first line." in d.render()

def test_assign_ids_never_reuses():
    d = Document.parse("<!-- p:p1 -->\nA\n\nB\n\nC\n")
    new = d.assign_ids(used={"p1","p2"})
    assert list(new) == ["p3","p4"]

def test_placeholder_parses_and_caption_subtarget():
    d = Document.parse(SAMPLE)
    img = d.get("img:hero").image
    assert img.placeholder and img.path == "pending" and img.alt == "A broken CSV in an inbox"
    assert d.get("img:hero.caption").text == "The file that broke Monday."

def test_render_without_markers_strips_all_markers():
    out = Document.parse(SAMPLE).render(markers=False)
    assert "<!-- t -->" not in out and "<!-- not a marker -->" in out

def test_unknown_id_raises_keyerror():
    import pytest
    d = Document.parse(SAMPLE)
    with pytest.raises(KeyError, match="nope"):
        d.get("nope")
    with pytest.raises(KeyError, match="nope"):
        d.replace("nope", Element("nope","paragraph",None,"x",None))

def test_alt_subtarget_replace_and_caption_replace():
    d = Document.parse(SAMPLE)
    d.replace("img:hero.alt", Element("img:hero.alt","paragraph",None,"New alt",None))
    d.replace("img:hero.caption", Element("img:hero.caption","paragraph",None,"New cap",None))
    assert d.get("img:hero").image.alt == "New alt"
    assert "*Caption: New cap*" in d.render()

def test_insert_section_positions():
    import pytest
    def sec(n):
        return [Element("h:"+n,"heading",2,n.title(),None), Element("p"+n,"paragraph",None,"body",None)]
    d = Document.parse(SAMPLE); d.insert_section("h:a", sec("a"), "start")
    assert d.ids()[:3] == ["t","h:a","pa"]
    d = Document.parse(SAMPLE); d.insert_section("h:b", sec("b"), "end")
    assert d.ids()[-2:] == ["h:b","pb"]
    d = Document.parse(SAMPLE + "\n<!-- h:two -->\n## Two\n"); d.insert_section("h:c", sec("c"), "after:h:intro")
    assert d.ids()[6:9] == ["h:c","pc","h:two"]
    with pytest.raises(ValueError):
        d.insert_section("h:d", sec("d"), "after:h:missing")

def test_unmarked_headings_and_images_get_ids():
    d = Document.parse("# T\n\n## Why it matters\n\ntext\n\n![a](x.png)\n")
    new = d.assign_ids(set())
    assert new == {"t":"title","h:why-it-matters":"heading","p1":"paragraph","img:1":"image"}
    assert Document.parse(d.render()).ids() == d.ids()

def test_heading_glued_to_text_splits():
    d = Document.parse("# T\n\n## Intro\nFirst para.\nSecond line.\n")
    assert [(e.kind, e.text) for e in d.elements] == [
        ("title", "T"), ("heading", "Intro"), ("paragraph", "First para.\nSecond line.")]

def test_marked_heading_glued_to_text_keeps_marker_on_heading():
    d = Document.parse("<!-- h:intro -->\n## Intro\nFirst para.\n")
    assert [(e.id, e.kind) for e in d.elements] == [("h:intro", "heading"), ("", "paragraph")]
    d.assign_ids(set())
    assert d.render() == "<!-- h:intro -->\n## Intro\n\n<!-- p:p1 -->\nFirst para.\n"

def test_glued_title_heading_and_marked_text_split_each():
    d = Document.parse("# T\n## A\n<!-- p:p4 -->\nBody.\n")
    assert [(e.id, e.kind, e.text) for e in d.elements] == [
        ("", "title", "T"), ("", "heading", "A"), ("p4", "paragraph", "Body.")]

def test_hash_line_after_first_line_stays_paragraph():
    d = Document.parse("Some text.\n## not a heading\n")
    assert [(e.kind, e.text) for e in d.elements] == [("paragraph", "Some text.\n## not a heading")]


def test_image_with_a_paragraph_id_round_trips():
    """A paragraph edited into an image line keeps its id: it renders as `<!-- p:p28 -->` (before 0.2.8 it rendered as
    `<!-- p28 -->`, which did not parse, so the marker became text and the image lost its id)."""
    d = Document.parse("<!-- p:p28 -->\n![Six clauses](images/out/six.png)\n")
    assert [(e.id, e.kind) for e in d.elements] == [("p28", "image")]
    assert d.render() == "<!-- p:p28 -->\n![Six clauses](images/out/six.png)\n"
    assert Document.parse(d.render()).render() == d.render()


def test_pre_0_2_8_bare_image_markers_are_repaired():
    """A bare `<!-- p29 -->` reads back as that id, and a stale one stacked under a newer marker is dropped."""
    d = Document.parse("<!-- p29 -->\n![UI](images/out/ui.webp)\n")
    assert [(e.id, e.kind) for e in d.elements] == [("p29", "image")]
    d = Document.parse("<!-- p:p31 -->\n<!-- p29 -->\n![UI](images/out/ui.webp)\n")
    assert [(e.id, e.kind, e.image.path) for e in d.elements] == [("p31", "image", "images/out/ui.webp")]
    assert d.render() == "<!-- p:p31 -->\n![UI](images/out/ui.webp)\n"


# -- code blocks: one paragraph, blank lines and comments included ---------------------------------------------------

CODE = "```bash\necho one\n\n# a comment\npip install acme\n\n\n- two\n\n![x](y.png)\n```"


def _saved(text):
    d = Document.parse(text)
    d.assign_ids(set())
    return d.render()


def test_code_block_is_one_paragraph_and_saves_exactly():
    text = f"# T\n\n## Setup\n\n{CODE}\n\nAfter.\n"
    d = Document.parse(text)
    assert [e.kind for e in d.elements] == ["title", "heading", "paragraph", "paragraph"]
    assert d.elements[2].text == CODE
    saved = _saved(text)
    assert Document.parse(saved).render(markers=False) == text
    assert Document.parse(saved).render() == saved


def test_a_block_saved_in_parts_reads_and_saves_as_it_was():
    old = "<!-- p:p1 -->\n```\na\n\n<!-- h:c -->\n## c\n\n<!-- p:p2 -->\nb\n```\n\n<!-- p:p3 -->\nAfter.\n"
    d = Document.parse(old)
    assert d.ids() == ["p1", "h:c", "p2", "p3"]
    assert d.render() == old


def test_an_older_steps_output_is_split_as_before():
    d = Document.parse("```\na\n\nb\n```\n", whole_code=False)
    assert [e.text for e in d.elements] == ["```\na", "b\n```"]


def test_a_marker_shown_as_code_stays():
    text = "```md\n<!-- p:p9 -->\nText\n```"
    assert Document.parse(text).elements[0].text == text


def test_a_code_block_that_holds_another_ends_at_its_own_last_line():
    for text in ("````md\na\n\n```sql\nx\n\ny\n```\n\nb\n````", "```md\na\n\n```sql\nx\n\ny\n```\n\nb\n```"):
        d = Document.parse(text + "\n\n## Next\n\nAfter.\n")
        assert [e.text for e in d.elements] == [text, "Next", "After."]


def test_a_code_block_nothing_closes_does_not_take_in_the_rest():
    d = Document.parse("```sql\nx\n\n## Next\n\n```py\ny\n```\n\nAfter.\n")
    assert [e.kind for e in d.elements] == ["paragraph", "heading", "paragraph", "paragraph"]


def test_text_and_a_heading_right_above_a_code_block():
    d = Document.parse("## H\nRun:\n```\na\n\nb\n```\nThen stop.\n")
    assert [(e.kind, e.text) for e in d.elements] == [("heading", "H"), ("paragraph", "Run:\n```\na\n\nb\n```\nThen stop.")]


def test_a_long_line_of_tildes_or_spaces_reads_fast():
    import time
    start = time.process_time()
    for line in ("~" * 50_000 + "`", "~~~" + " " * 50_000 + "`"):
        assert Document.parse(line).elements[0].text == line
    Document.parse("```py\nx\n\n" * 5_000)
    assert time.process_time() - start < 2
