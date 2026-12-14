"""Image requests become placeholders (images from the app, Task 4, 2026-12-14): a writing step's `[image needed: ...]`
paragraph or broken image path is turned into a placeholder element, never left as a blank gap. Hand edits are not touched."""
import shutil

import pytest

from dockitchen.backends.fake import FakeBackend
from dockitchen.engine.document import Document, image_requests_to_placeholders
from dockitchen.engine.prompts import build_prompt
from dockitchen.engine.runner import run_step
from dockitchen.engine.steps import Step, new_step_path, save_step
from dockitchen.engine.store import commit_run, latest_document, new_run
from engine_helpers import PERSONAS

DRAFT = """<!-- t -->
# Acme sales

<!-- p:p2 -->
Sales rose in March.
"""


def convert(text, used=frozenset()):
    return image_requests_to_placeholders(Document.parse(text), set(used))


def test_request_paragraph_becomes_placeholder():
    d = convert("Intro.\n\n[image needed: cartoon of a contract as YAML]\n")
    e = d.elements[1]
    assert (e.id, e.kind) == ("img:1", "image")
    assert (e.image.placeholder, e.image.alt, e.image.path) == (True, "cartoon of a contract as YAML", "pending")
    assert "<!-- img:1 placeholder -->\n![cartoon of a contract as YAML](pending)" in d.render()


def test_request_without_description_uses_whole_text():
    e = convert("[Image file needed]\n").elements[0]
    assert (e.image.placeholder, e.image.alt) == (True, "Image file needed")


def test_new_ids_skip_used_ids():
    d = convert("[image needed: a]\n\n[image needed: b]\n", used={"img:4"})
    assert [e.id for e in d.elements] == ["img:5", "img:6"]


def test_broken_path_becomes_placeholder():
    d = convert("![Both parts of a contract](images/out/[image file needed])\n")
    e = d.elements[0]
    assert (e.id, e.image.placeholder, e.image.alt, e.image.path) == ("img:1", True, "Both parts of a contract", "pending")


def test_real_images_untouched():
    before = "<!-- img:3 -->\n![x](images/out/x.png)"
    d = convert(before + "\n")
    assert d.render() == before + "\n" and not d.elements[0].image.placeholder


def test_ordinary_brackets_untouched():
    text = "<!-- p:p1 -->\n[story needed: a time a test caught bad data]\n\n<!-- p:p2 -->\nSee [image] below, [image needed: x] too.\n"
    assert convert(text).render() == Document.parse(text).render()


def test_prompts_carry_placeholder_rule():
    for action in ("draft", "revise", "rewrite", "apply-review"):
        st = Step(id="s002", after="s001", action=action, scope="paragraph" if action != "draft" else "document",
                  target="p2" if action != "draft" else None, body="x", from_review="s003" if action == "apply-review" else None,
                  extra={"placeholders": True})
        p = build_prompt(st, Document.parse(DRAFT), "persona", None, "", {"a": "1. x"} if action == "apply-review" else None)
        assert "<!-- img:<name> placeholder -->" in p.user, action
        assert "never an image line with an invented path" in p.user.lower(), action


# ---- the runner ----------------------------------------------------------------------------------------------


def add(doc, id, body="", **kw):
    st = Step(id=id, body=body, path=new_step_path(doc, id, kw["action"]), **kw)
    save_step(st)
    return st


@pytest.fixture
def doc(engine_env, tmp_doc, tmp_path):
    shutil.copytree(PERSONAS, tmp_path / "personas")
    add(tmp_doc, "s001", after="seed", action="draft")
    run = new_run(tmp_doc, "s001")
    (run / "document.md").write_text(DRAFT)
    commit_run(tmp_doc, "s001", run, {})
    return tmp_doc


REQUEST = "<text>\nSales rose in March.\n\n[image needed: a bar chart of March sales]\n</text>\nDone."


def test_revise_output_cleaned(doc):
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p2", body="add a chart")
    r = run_step(doc, "s002", FakeBackend([REQUEST]))
    assert r.stop is None
    d = latest_document(doc, "s002")
    img = d.elements[-1]
    assert (img.id, img.kind, img.image.placeholder, img.image.path) == ("img:1", "image", True, "pending")
    assert img.image.alt == "a bar chart of March sales"
    assert "[image needed" not in d.render()


def test_draft_output_cleaned(doc):
    add(doc, "s002", after="s001", action="draft", scope="document", body="write it")
    out = "<text>\n# Acme sales\n\nSales rose.\n\n![Both parts](images/out/[image file needed])\n</text>"
    r = run_step(doc, "s002", FakeBackend([out]))
    assert r.stop is None
    d = latest_document(doc, "s002")
    assert [(e.id, e.image.placeholder) for e in d.elements if e.kind == "image"] == [("img:1", True)]


def test_edit_is_not_converted(doc):
    from dockitchen.engine.runner import edit_base
    add(doc, "s002", after="s001", action="edit", scope="paragraph", target="p2",
        base=edit_base(Document.parse(DRAFT), "paragraph", "p2"), body="[image needed: typed by hand]\n")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None
    assert "[image needed: typed by hand]" in latest_document(doc, "s002").get("p2").text


def test_recorded_step_keeps_its_saved_document(doc):
    """Conversion happens only when a step runs: a step recorded earlier keeps its saved text, and the hash inputs of
    its prompt template are unchanged (the rule is appended in code, not written into the template files)."""
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p2", body="add a chart")
    run = new_run(doc, "s002")
    (run / "document.md").write_text(DRAFT + "\n<!-- p:p9 -->\n[image needed: old request]\n")
    commit_run(doc, "s002", run, {})
    assert "[image needed: old request]" in latest_document(doc, "s002").render()
    st = Step(id="s003", after="s001", action="revise", scope="paragraph", target="p2", body="x")
    from dockitchen.engine.prompts import TEMPLATE_DIR
    from dockitchen.engine.store import sha
    p = build_prompt(st, Document.parse(DRAFT), "persona", None, "", None)
    assert p.template_hash == sha((TEMPLATE_DIR / "revise.md").read_text())


# ---- final review fixes (2026-12-14) ----------------------------------------------------------------------------


def test_image_with_paragraph_id_keeps_it():
    """An image that took a paragraph's id keeps it as a placeholder (0.2.8 rule), and the marker round-trips."""
    d = convert("<!-- p:p29 -->\n![A chart](images/out/[image file needed])\n")
    e = d.elements[0]
    assert (e.id, e.kind, e.image.placeholder, e.image.path) == ("p29", "image", True, "pending")
    text = d.render()
    assert text == "<!-- p:p29 placeholder -->\n![A chart](pending)\n"
    back = Document.parse(text).elements[0]
    assert (back.id, back.kind, back.image.placeholder, back.image.alt) == ("p29", "image", True, "A chart")


def test_named_image_keeps_its_id():
    d = convert("<!-- img:hero -->\n![The hero](images/out/[image needed])\n")
    assert [(e.id, e.image.placeholder) for e in d.elements] == [("img:hero", True)]
    assert d.render().startswith("<!-- img:hero placeholder -->\n")


def test_request_paragraph_keeps_its_id():
    d = convert("<!-- p:p28 -->\n[image needed: a map of the plants]\n\n[image needed: b]\n", used={"img:2"})
    assert [(e.id, e.kind) for e in d.elements] == [("p28", "image"), ("img:3", "image")]
    assert Document.parse(d.render()).elements[0].image.placeholder


@pytest.mark.parametrize("text", ["[Image credit: Getty]", "[Image 1]", "[image: a chart]", "[images below]"])
def test_bracketed_prose_without_need_stays_prose(text):
    e = convert(text + "\n").elements[0]
    assert (e.kind, e.text) == ("paragraph", text)


@pytest.mark.parametrize("text,alt", [("[image needed: a chart]", "a chart"),
                                      ("[Image file needed]", "Image file needed"),
                                      ("[IMAGE NEEDED]", "IMAGE NEEDED"),
                                      ("[image of the plant needed here]", "image of the plant needed here")])
def test_requests_with_need_convert(text, alt):
    e = convert(text + "\n").elements[0]
    assert (e.kind, e.image.placeholder, e.image.alt) == ("image", True, alt)


def test_document_revise_keeps_ids(doc):
    """A document-scope revise (the other branch of the runner): a request on a marked paragraph keeps the paragraph's
    id as a placeholder image, an unmarked request gets a fresh img id, and the saved document round-trips."""
    add(doc, "s002", after="s001", action="revise", scope="document", body="add charts")
    out = ("<text>\n<!-- t -->\n# Acme sales\n\n<!-- p:p2 -->\n[image needed: a bar chart of March sales]\n\n"
           "Sales rose in March.\n\n[image needed: a map of the stores]\n</text>")
    r = run_step(doc, "s002", FakeBackend([out]))
    assert r.stop is None, r.stop
    d = latest_document(doc, "s002")
    imgs = [(e.id, e.image.placeholder, e.image.alt) for e in d.elements if e.kind == "image"]
    assert imgs == [("p2", True, "a bar chart of March sales"), ("img:1", True, "a map of the stores")]
    assert "<!-- p:p2 placeholder -->\n![a bar chart of March sales](pending)" in d.render()


# ---- only steps recorded with `placeholders: true` get the rule and the clean-up (replay stays byte-for-byte) -----


def _strip_flag(st):
    """Make `st`'s file look as 0.2.8 wrote it: no `placeholders:` key."""
    st.path.write_text(st.path.read_text().replace("placeholders: true\n", ""))
    st.extra.pop("placeholders", None)


def test_new_writing_steps_record_the_flag(doc):
    for action in ("draft", "revise", "rewrite", "apply-review"):
        st = add(doc, f"s1{len(action)}{action[:2]}", after="s001", action=action, scope="document",
                 from_review="s009" if action == "apply-review" else None)
        assert "placeholders: true" in st.path.read_text(), action
    for action in ("review", "edit"):
        st = add(doc, f"s2{action}", after="s001", action=action, scope="document", reviewers=["r"], base="x")
        assert "placeholders" not in st.path.read_text(), action


def test_resaving_an_old_step_never_adds_the_flag(doc):
    st = add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p2", body="x")
    _strip_flag(st)
    st.target = "p3"          # a replay decision (retarget) rewrites the file
    save_step(st)
    assert "placeholders" not in st.path.read_text()


def test_old_step_prompt_has_no_rule_and_matches_without_it():
    base = dict(id="s002", after="s001", action="revise", scope="paragraph", target="p2", body="x")
    old = build_prompt(Step(**base), Document.parse(DRAFT), "persona", None, "", None)
    new = build_prompt(Step(**base, extra={"placeholders": True}), Document.parse(DRAFT), "persona", None, "", None)
    from dockitchen.engine.prompts import IMAGE_RULE
    assert IMAGE_RULE not in old.user
    assert new.user == old.user.rstrip("\n") + "\n\n" + IMAGE_RULE
    assert old.template_hash == new.template_hash


def test_old_step_output_is_not_cleaned(doc):
    st = add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p2", body="add a chart")
    _strip_flag(st)
    r = run_step(doc, "s002", FakeBackend([REQUEST]))
    assert r.stop is None
    d = latest_document(doc, "s002")
    assert "[image needed: a bar chart of March sales]" in d.render()
    assert not any(e.kind == "image" for e in d.elements)
    assert "<!-- img:<name> placeholder -->" not in (r.run_dir / "prompt.md").read_text()


def test_cli_add_records_the_flag(engine_env, monkeypatch, tmp_path):
    from dockitchen.engine.cli import main
    from dockitchen.engine.steps import list_steps
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))
    shutil.copytree(PERSONAS, tmp_path / "personas")
    assert main(["new", "acme-flag"]) == 0
    assert main(["add", "acme-flag", "draft", "--scope", "document", "--body", "Draft it."]) == 0
    st = list_steps("acme-flag")[-1]
    assert st.extra.get("placeholders") is True
