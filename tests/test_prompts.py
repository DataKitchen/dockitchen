import pytest

from dockitchen.engine.document import Document
from dockitchen.engine.prompts import OutputError, build_prompt, parse_output, validate_output
from dockitchen.engine.steps import Step
from dockitchen.engine.store import sha

SAMPLE = """<!-- t -->
# Title

<!-- h:intro -->
## Intro

<!-- p:p1 -->
First {braces} paragraph.

<!-- p:p2 -->
Second paragraph.

<!-- h:setup -->
## Setup

<!-- p:p3 -->
Third paragraph.
"""
parent = Document.parse(SAMPLE)


def step(**kw):
    kw.setdefault("id", "s001")
    kw.setdefault("after", "")
    kw.setdefault("action", "revise")
    return Step(**kw)


def bp(st, **kw):
    args = dict(parent=parent, persona_text="PERSONA", previous_output=None, seed_text="", review_texts=None)
    args.update(kw)
    return build_prompt(st, args["parent"], args["persona_text"], args["previous_output"],
                        args["seed_text"], args["review_texts"])


def test_revise_prompt_has_doc_target_and_comments():
    p = bp(step(action="revise", scope="paragraph", target="p1", body="Too slow."))
    assert p.system == "PERSONA" and "<!-- p:p1 -->" in p.user and "Too slow." in p.user and "p1" in p.user
    assert "{braces}" in p.user and "{{" not in p.user
    assert "<text>" in p.user and "</text>" in p.user


def test_template_hash_is_hash_of_template():
    from dockitchen.engine.prompts import TEMPLATE_DIR
    p = bp(step(action="rewrite", scope="paragraph", target="p1", body="no comments"))
    assert p.template_hash == sha((TEMPLATE_DIR / "rewrite.md").read_text())
    assert "no comments" in p.user


def test_apply_review_includes_reviews_and_picked_points():
    p = bp(step(action="apply-review", scope="paragraph", target="p2", body="Points 1 and 3."),
           review_texts={"skeptic": "1. \"Second\" is vague."})
    assert "skeptic" in p.user and "is vague" in p.user and "Points 1 and 3." in p.user


def test_no_template_actions_raise():
    for a in ("edit", "python", "publish"):
        with pytest.raises(ValueError):
            bp(step(action=a))


def test_draft_document_prompt_has_seed_previous_and_title_ask():
    prev = Document.parse("<!-- p:p9 -->\nOld text.\n")
    p = bp(step(action="draft", scope="document", body="Be brief."), parent=Document(),
           seed_text="SEED NOTES", previous_output=prev)
    assert "SEED NOTES" in p.user and "<!-- p:p9 -->" in p.user and "Be brief." in p.user
    assert "title" in p.user and "##" in p.user
    assert "unmarked" in p.user or "Leave new paragraphs unmarked" in p.user
    assert "The document so far" not in p.user  # empty parent omitted


def test_draft_section_prompt():
    p = bp(step(action="draft", scope="section", target="faq", position="end"), seed_text="s")
    assert "faq" in p.user and "end" in p.user and "## heading" in p.user
    assert "The document so far" in p.user


def test_review_prompt_has_target_and_context_and_cap():
    p = bp(step(action="review", scope="section", target="h:intro"), persona_text="REVIEWER")
    assert p.system == "REVIEWER"
    assert "First {braces} paragraph." in p.user and "Third paragraph." in p.user
    assert "at most 7" in p.user and "intro" in p.user


def test_parse_output_splits_text_and_notes():
    assert parse_output(step(), "<text>New p1.</text>\n## What changed\n- x") == ("New p1.", "## What changed\n- x")


def test_prose_before_text_tag_goes_to_notes():
    assert parse_output(step(), "Sure!\n<text>New</text>") == ("New", "Sure!")


def test_notes_before_and_after_joined():
    assert parse_output(step(), "Sure!\n<text>New</text>\nDone.") == ("New", "Sure!\n\nDone.")


def test_missing_text_tag_fails():
    with pytest.raises(OutputError, match="<text>"):
        parse_output(step(), "just prose")


def test_heading_output_must_be_one_line():
    with pytest.raises(OutputError, match="single line"):
        validate_output(step(scope="heading", target="h:intro"), "Line one\nLine two", parent)


def test_heading_ok_keeps_level_and_id():
    [e] = validate_output(step(scope="heading", target="h:intro"), "New intro", parent)
    assert (e.id, e.kind, e.level, e.text) == ("h:intro", "heading", 2, "New intro")


def test_title_scope():
    [e] = validate_output(step(scope="title", target="t"), "New Title", parent)
    assert (e.id, e.kind, e.level) == ("t", "title", 1)


def test_document_draft_must_keep_title():
    with pytest.raises(OutputError, match="title"):
        validate_output(step(action="draft", scope="document"), "no title here", parent)


def test_document_draft_ok():
    d = validate_output(step(action="draft", scope="document"), "# T\n\n## S\n\nBody.", parent)
    assert isinstance(d, Document) and d.elements[0].kind == "title"


def test_section_draft_needs_h2_first():
    st = step(action="draft", scope="section", target="faq", position="end")
    with pytest.raises(OutputError, match="##"):
        validate_output(st, "Body first.\n\n## FAQ", parent)
    els = validate_output(st, "## FAQ\n\nBody.", parent)
    assert els[0].level == 2 and len(els) == 2


def test_paragraph_scope_returns_paragraphs_with_target_id():
    els = validate_output(step(scope="paragraph", target="p1"), "One.\n\nTwo.", parent)
    assert [e.kind for e in els] == ["paragraph", "paragraph"] and els[0].id == "p1" and els[1].id == ""


def test_paragraph_rejects_leading_hash():
    with pytest.raises(OutputError):
        validate_output(step(scope="paragraph", target="p1"), "# x", parent)


def test_section_scope_needs_matching_heading():
    st = step(scope="section", target="h:intro")
    with pytest.raises(OutputError):
        validate_output(st, "### Wrong\n\nBody.", parent)
    els = validate_output(st, "## Intro\n\nBody.", parent)
    assert els[0].id == "h:intro"


def test_image_caption_subtarget():
    [e] = validate_output(step(scope="image", target="img:hero.caption"), "A caption.", parent)
    assert (e.id, e.kind, e.text) == ("img:hero.caption", "paragraph", "A caption.")


def test_review_output_unchanged():
    assert validate_output(step(action="review"), "1. x", parent) == "1. x"


def test_section_revise_dropped_child_marker_ok():
    st = step(action="revise", scope="section", target="h:intro")
    els = validate_output(st, "<!-- h:intro -->\n## Intro\n\n<!-- p:p1 -->\nOnly one.", parent)
    assert [e.id for e in els] == ["h:intro", "p1"]


def test_section_revise_foreign_marker_fails():
    st = step(action="revise", scope="section", target="h:intro")
    with pytest.raises(OutputError, match="p:p9"):
        validate_output(st, "## Intro\n\n<!-- p:p9 -->\nStray.", parent)
    with pytest.raises(OutputError, match="p:p3"):  # p3 lives in Setup
        validate_output(st, "## Intro\n\n<!-- p:p3 -->\nStray.", parent)


def test_section_draft_first_element_gets_target_id():
    st = step(action="draft", scope="section", target="faq", position="end")
    assert validate_output(st, "## FAQ\n\nBody.", parent)[0].id == "faq"


def test_target_rendered_with_markers_and_marker_instructions():
    for a in ("revise", "rewrite", "apply-review"):
        p = bp(step(action=a, scope="paragraph", target="p1"))
        assert "<target>\n<!-- p:p1 -->" in p.user
        assert "Copy the marker lines" in p.user
    p = bp(step(action="draft", scope="document"))
    assert "copy its marker line, exactly as written" in p.user


def test_every_template_placeholder_is_supplied():
    import re
    from dockitchen.engine import prompts
    src = open(prompts.__file__).read()
    for f in prompts.TEMPLATE_DIR.glob("*.md"):
        for name in re.findall(r"\{\{([A-Z_]+)\}\}", f.read_text()):
            assert f'"{name}"' in src, f"{f.name}: {name} never supplied"


def test_caption_subtarget_prompt_has_caption_text():
    d = Document.parse("<!-- img:hero placeholder -->\n![Alt words](pending)\n*Caption: Cap words.*\n")
    p = bp(step(action="revise", scope="paragraph", target="img:hero.caption", body="x"), parent=d)
    assert "Cap words." in p.user and "img:hero.caption" in p.user
