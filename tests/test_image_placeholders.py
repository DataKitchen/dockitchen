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
                  target="p2" if action != "draft" else None, body="x", from_review="s003" if action == "apply-review" else None)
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
