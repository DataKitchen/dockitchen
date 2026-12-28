"""Batch edits (0.7): one `edit` step that changes several paragraphs (or images) at once, with no model call.

`dockitchen add <doc> edit --scope paragraphs --body-file edits.yaml` takes `edits: [{target, text}, ...]`: each target is
checked against the parent's document and pinned with its own `base:`. The step is one step, one run, one commit; it
replays like any edit, and a target that changed since stops it as an edit conflict naming every changed target. A
single-target edit step is written and run exactly as before."""
import pytest
import yaml

from dockitchen.engine.config import doc_paths
from dockitchen.engine.replay import execute_replay, plan_replay
from dockitchen.engine.steps import list_steps
from dockitchen.engine.store import latest_document
from engine_helpers import DOC

pytestmark = pytest.mark.usefixtures("engine_env")

THREE = ("<text># Title\n\n## Intro\n\nOne.\n\nTwo.\n\nThree.\n\n![A chart](images/out/c.png)\n*Caption: Sales*\n"
         "</text>")


@pytest.fixture
def drafted(cli):
    """demo with s001, a draft of three paragraphs and an image."""
    assert cli("new", DOC)[0] == 0
    doc_paths(DOC).seed.write_text("Notes.\n")
    assert cli("add", DOC, "draft", "--body", "Draft it.")[0] == 0
    code, out = cli("run", DOC, "s001", responses_list=[THREE])
    assert code == 0, out
    return cli


def step(id):
    return next(s for s in list_steps(DOC) if s.id == id)


def batch(cli, tmp_path, entries, *extra):
    f = tmp_path / "edits.yaml"
    f.write_text(yaml.safe_dump({"edits": entries}, sort_keys=False))
    return cli("add", DOC, "edit", "--scope", "paragraphs", "--body-file", f, *extra)


def texts(step_id):
    return {e.id: e.text for e in latest_document(DOC, step_id).elements if e.id}


def image_id(step_id="s001"):
    return next(e.id for e in latest_document(DOC, step_id).elements if e.kind == "image")


def test_batch_is_one_step_one_run_and_changes_every_paragraph(drafted, tmp_path):
    code, out = batch(drafted, tmp_path, [{"target": "p1", "text": "Uno."}, {"target": "p2", "text": "Dos."},
                                          {"target": "p3", "text": "Tres."}])
    assert code == 0, out
    assert [s.id for s in list_steps(DOC)] == ["s001", "s002"]          # one step
    st = step("s002")
    assert (st.action, st.scope, st.target, st.model) == ("edit", "paragraphs", "p1,p2,p3", None)
    assert st.base
    pinned = yaml.safe_load(st.body)["edits"]
    assert [(e["target"], e["text"]) for e in pinned] == [("p1", "Uno."), ("p2", "Dos."), ("p3", "Tres.")]
    assert all(e["base"] for e in pinned)
    code, out = drafted("run", DOC, "s002")
    assert code == 0, out
    after = texts("s002")
    assert (after["p1"], after["p2"], after["p3"]) == ("Uno.", "Dos.", "Tres.")
    assert len(list((doc_paths(DOC).build / "s002" / "runs").iterdir())) == 1       # one run


def test_batch_may_hold_an_image_target(drafted, tmp_path):
    img = image_id()
    code, out = batch(drafted, tmp_path, [{"target": "p1", "text": "Uno."},
                                          {"target": img, "text": "![New chart](images/out/d.png)"}])
    assert code == 0, out
    code, out = drafted("run", DOC, "s002")
    assert code == 0, out
    d = latest_document(DOC, "s002")
    assert d.get("p1").text == "Uno."
    el = d.get(img)
    assert el.kind == "image" and el.image.path == "images/out/d.png"


@pytest.mark.parametrize("entries, says", [
    ([{"target": "p1", "text": "a"}, {"target": "p1", "text": "b"}], "p1 is named twice"),
    ([{"target": "p1", "text": "a"}, {"target": "p99", "text": "b"}], "p99 is not in"),
    ([], "at least one"),
    ([{"target": f"p{i}", "text": "x"} for i in range(1, 52)], "at most 50"),
    ([{"target": "h:intro", "text": "x"}], "h:intro"),
])
def test_batch_refuses_bad_entries_and_writes_nothing(drafted, tmp_path, entries, says):
    code, out = batch(drafted, tmp_path, entries)
    assert code == 2 and says in out, out
    assert [s.id for s in list_steps(DOC)] == ["s001"]


def test_batch_refuses_two_entries_for_one_image(drafted, tmp_path):
    img = image_id()
    code, out = batch(drafted, tmp_path, [{"target": img, "text": "![x](images/out/x.png)"},
                                          {"target": f"{img}.caption", "text": "A caption"}])
    assert code == 2 and "named twice" in out, out


def test_single_edit_step_is_written_as_before(drafted):
    code, out = drafted("add", DOC, "edit", "--scope", "paragraph", "--target", "p2", "--body", "Two, by hand.")
    assert code == 0, out
    st = step("s002")
    assert (st.scope, st.target, st.body) == ("paragraph", "p2", "Two, by hand.\n")
    assert "edits" not in st.path.read_text()
    assert drafted("run", DOC, "s002")[0] == 0
    assert texts("s002")["p2"] == "Two, by hand."


def test_batch_replays_with_no_model_call(drafted, tmp_path):
    batch(drafted, tmp_path, [{"target": "p1", "text": "Uno."}, {"target": "p3", "text": "Tres."}])
    assert drafted("run", DOC, "s002")[0] == 0
    before = latest_document(DOC, "s002").render()
    plan = plan_replay(DOC, "s002")
    assert plan.model_calls == 0
    from dockitchen.backends.fake import FakeBackend
    assert execute_replay(DOC, plan, FakeBackend([])) == []
    assert latest_document(DOC, "s002").render() == before


def test_batch_replay_over_a_changed_draft_stops_naming_each_changed_target(drafted, tmp_path):
    batch(drafted, tmp_path, [{"target": "p1", "text": "Uno."}, {"target": "p2", "text": "Dos."},
                              {"target": "p3", "text": "Tres."}])
    assert drafted("run", DOC, "s002")[0] == 0
    other = ("<text># Title\n\n## Intro\n\n<!-- p:p1 -->\nOne.\n\n<!-- p:p2 -->\nTwo, redrafted.\n\n<!-- p:p3 -->\n"
             "Three, redrafted.\n</text>")
    code, out = drafted("replay", DOC, "s001", "--yes", responses_list=[other])
    assert code == 1, out
    assert "edit-conflict" in out and "p2" in out and "p3" in out
    # keep the edit on its new base: every entry is re-pinned and the batch applies
    assert drafted("keep-edit", DOC, "s002")[0] == 0
    code, out = drafted("run", DOC, "s002")
    assert code == 0, out
    after = texts("s002")
    assert (after["p1"], after["p2"], after["p3"]) == ("Uno.", "Dos.", "Tres.")


def test_batch_whose_target_is_gone_stops_and_keep_edit_refuses_clearly(drafted, tmp_path):
    batch(drafted, tmp_path, [{"target": "p1", "text": "Uno."}, {"target": "p3", "text": "Tres."}])
    assert drafted("run", DOC, "s002")[0] == 0
    other = "<text># Title\n\n## Intro\n\n<!-- p:p1 -->\nOne.\n\n<!-- p:p2 -->\nTwo.\n</text>"
    code, out = drafted("replay", DOC, "s001", "--yes", responses_list=[other])
    assert code == 1 and "missing-target" in out and "p3" in out, out
    body = step("s002").body
    code, out = drafted("keep-edit", DOC, "s002")
    assert code == 2, out
    assert "p3" in out and "gone" in out and "edit-to-revise" in out and "drop" in out, out
    assert "p1" not in out                                           # names the gone entry, not the kept one
    assert step("s002").body == body                                 # nothing re-pinned


def test_batch_cannot_be_retargeted(drafted, tmp_path):
    batch(drafted, tmp_path, [{"target": "p1", "text": "Uno."}, {"target": "p3", "text": "Tres."}])
    code, out = drafted("retarget", DOC, "s002", "p2")
    assert code == 2 and "batch" in out, out
    assert step("s002").target == "p1,p3"


def test_batch_changes_credit_each_paragraph_to_the_editor(drafted, tmp_path):
    from dockitchen import changes
    batch(drafted, tmp_path, [{"target": "p1", "text": "Uno."}, {"target": "p3", "text": "Tres."}])
    assert drafted("run", DOC, "s002")[0] == 0
    out = changes.step_changes(DOC, "s002", paid=False)
    changed = {e["para"]: e["causes"] for e in out["entries"] if e["kind"] != "same"}
    assert set(changed) == {"p1", "p3"}
    who = changes.who_made(step("s002"))
    for causes in changed.values():
        assert {"kind": "edit", "by": who} in causes


def test_batch_label_names_the_paragraphs(drafted, tmp_path):
    from dockitchen.app.api.new import _phrase
    from dockitchen.engine import edits
    batch(drafted, tmp_path, [{"target": "p1", "text": "Uno."}, {"target": "p3", "text": "Tres."}])
    assert _phrase(step("s002")) == "Edited p1, p3 by hand"
    assert edits.label(["p1", "p2", "p3", "p4"]) == "4 paragraphs"
    assert edits.label(["p1", "p2", "p3"]) == "p1, p2, p3"
    assert edits.label(["p1"]) == "p1"


def test_batch_canvas_box_says_what_it_edited(drafted, tmp_path):
    from dockitchen import flow_canvas
    batch(drafted, tmp_path, [{"target": "p1", "text": "Uno."}, {"target": "p3", "text": "Tres."}])
    assert drafted("run", DOC, "s002")[0] == 0
    nodes = flow_canvas.build(DOC)["nodes"]
    box = next(n for n in nodes if n["id"] == "s002-call")
    assert box["title"] == "Hand edit applied"
    assert box["summary"] == "Edited p1, p3"
    text = box["tabs"][0]["text"]
    assert "p1" in text and "Uno." in text and "p3" in text and "Tres." in text and "base:" not in text
