"""Hand edits on images (2026-12-14): an image that kept a paragraph id is edited like a paragraph, and an edit may add
an image after its paragraph. No model is called."""
import shutil

import pytest

from dockitchen.backends.fake import FakeBackend
from dockitchen.engine.document import Document
from dockitchen.engine.replay import execute_replay, plan_replay
from dockitchen.engine.runner import edit_base, run_step
from dockitchen.engine.steps import Step, new_step_path, save_step
from dockitchen.engine.store import commit_run, latest_document, new_run
from engine_helpers import PERSONAS

pytestmark = pytest.mark.usefixtures("engine_env")

DRAFT = """<!-- t -->
# Acme sales

<!-- p:p2 -->
Sales rose in March.

<!-- p:p3 -->
![Old](images/out/old.png)
"""


def add(doc, id, body="", **kw):
    st = Step(id=id, body=body, path=new_step_path(doc, id, kw["action"]), **kw)
    save_step(st)
    return st


@pytest.fixture
def doc(tmp_doc, tmp_path):
    shutil.copytree(PERSONAS, tmp_path / "personas")
    add(tmp_doc, "s001", after="seed", action="draft")
    run = new_run(tmp_doc, "s001")
    (run / "document.md").write_text(DRAFT)
    commit_run(tmp_doc, "s001", run, {})
    return tmp_doc


def _edit(doc, scope, target, body):
    parent = Document.parse(DRAFT)
    return add(doc, "s002", after="s001", action="edit", scope=scope, target=target,
               base=edit_base(parent, scope, target), body=body)


def test_edit_replaces_image_with_paragraph_id(doc):
    _edit(doc, "paragraph", "p3", "![New](images/out/new.png)\n")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None and r.calls == 0
    el = latest_document(doc, "s002").get("p3")
    assert (el.id, el.kind) == ("p3", "image") and el.image.path == "images/out/new.png"


def test_edit_inserts_image_after_paragraph(doc):
    _edit(doc, "paragraph", "p2", "Sales rose in March.\n\n![Chart](images/out/c.png)\n*Caption: Sales*\n")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None and r.calls == 0
    d = latest_document(doc, "s002")
    assert d.get("p2").text == "Sales rose in March."
    i = d.ids().index("p2")
    img = d.elements[i + 1]
    assert img.id.startswith("img:") and img.kind == "image"
    assert (img.image.alt, img.image.caption) == ("Chart", "Sales")


def test_edit_on_image_replays_without_model_call(doc):
    _edit(doc, "paragraph", "p3", "![New](images/out/new.png)\n")
    run_step(doc, "s002", FakeBackend([]))
    before = latest_document(doc, "s002").render()
    plan = plan_replay(doc, "s002")
    assert plan.model_calls == 0
    assert execute_replay(doc, plan, FakeBackend([])) == []
    assert latest_document(doc, "s002").render() == before


def test_edit_base_of_image_is_its_rendered_block(doc):
    from dockitchen.engine.store import sha
    d = Document.parse(DRAFT)
    assert edit_base(d, "paragraph", "p3") == sha("![Old](images/out/old.png)")


def test_edit_conflict_when_image_changed(doc):
    add(doc, "s002", after="s001", action="edit", scope="paragraph", target="p3",
        base="0123456789ab", body="![New](images/out/new.png)\n")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop.reason == "edit-conflict"


def test_legacy_empty_base_on_image_still_applies(doc):
    from dockitchen.engine.store import sha
    add(doc, "s002", after="s001", action="edit", scope="paragraph", target="p3",
        base=sha(""), body="![New](images/out/new.png)\n")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None
    assert latest_document(doc, "s002").get("p3").image.path == "images/out/new.png"


def test_edit_base_of_captioned_image_includes_caption(doc):
    from dockitchen.engine.store import sha
    d = Document.parse("<!-- p:p3 -->\n![Old](images/out/old.png)\n*Caption: Sales*\n")
    assert edit_base(d, "paragraph", "p3") == sha("![Old](images/out/old.png)\n*Caption: Sales*")
