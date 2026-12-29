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


# ---------- 0.7.1: batch text round-trips exactly; a gone entry can be dropped ----------

TRICKY = {
    "hard-break": "First line  \nsecond line\\\nthird.",
    "crlf": "One line.\r\nAnother line.\r\n",
    "cr": "Old\rMac.",
    "tab": "Tab\there.",
    "bom": "\ufeffStarts with a BOM.",
    "u2028": "Line\u2028separator.",
    "u2029": "Para\u2029separator.",
    "nel": "Next\x85line.",
    "nel-only": "A\x85",
    "quotes": "She said \"no\" and 'yes' \\ done.",
    "nul": "Nul\x00here.",
    "esc": "Esc\x1b[1mbold.",
    "list": "- one\n- two",
    "key": "key: value",
    "keys": "edits:\n- target: p9\n  text: x",
    "blank-lines": "Para one.\n\n\nPara two.\n",
    "spaces": "   Leading and trailing.   ",
}


@pytest.mark.parametrize("text", TRICKY.values(), ids=TRICKY.keys())
def test_batch_body_round_trips_every_text_exactly(text):
    from dockitchen.engine import edits
    items = [{"target": "p1", "scope": "paragraph", "base": "b", "text": text},
             {"target": "p2", "scope": "paragraph", "base": "c", "text": "Plain."}]
    assert edits.entries(edits.dump(items)) == items


def test_batch_body_of_plain_text_is_written_as_before():
    """Text that round-trips in YAML's usual style keeps it: 0.7.0 bodies and new ones of plain text look the same."""
    from dockitchen.engine import edits
    body = edits.dump([{"target": "p1", "scope": "paragraph", "base": "b", "text": "Two lines.\nOf text."}])
    assert body == ("edits:\n- target: p1\n  scope: paragraph\n  base: b\n  text: 'Two lines.\n\n    Of text.'\n")


@pytest.mark.parametrize("text", TRICKY.values(), ids=TRICKY.keys())
def test_batch_and_single_edit_give_the_same_document(drafted, tmp_path, text):
    """The same text, as a single edit of p1 and as a batch entry for p1: the documents they make are identical."""
    from dockitchen.engine import edits
    one = tmp_path / "one.md"
    one.write_bytes(text.encode("utf-8"))              # as a job writes an edit's file (jobs.py)
    code, out = drafted("add", DOC, "edit", "--scope", "paragraph", "--target", "p1", "--after", "s001",
                        "--body-file", one)
    assert code == 0, out
    single = list_steps(DOC)[-1].id
    many = tmp_path / "many.yaml"
    many.write_bytes(edits.dump([{"target": "p1", "text": text}, {"target": "p3", "text": "Three."}]).encode("utf-8"))
    code, out = drafted("add", DOC, "edit", "--scope", "paragraphs", "--after", "s001", "--body-file", many)
    assert code == 0, out
    batched = next(s.id for s in list_steps(DOC) if s.id not in ("s001", single))
    # the entry holds the text as the single edit's body does (line ends included: a CR kept in it came back from the
    # stored document as a line break of its own on Windows)
    assert edits.entries(step(batched).body)[0]["text"].strip() == step(single).body.strip()
    r1, r2 = drafted("run", DOC, single), drafted("run", DOC, batched)
    assert r1[0] == r2[0], (r1, r2)
    if r1[0] != 0:
        return
    def shape(step_id):     # a new paragraph's id is the next unused one, which the other branch already took
        return [(e.kind, e.level, e.text, e.image) for e in latest_document(DOC, step_id).elements]
    assert shape(single) == shape(batched)


def _gone_p3(drafted, tmp_path, entries):
    batch(drafted, tmp_path, entries)
    assert drafted("run", DOC, "s002")[0] == 0
    other = "<text># Title\n\n## Intro\n\n<!-- p:p1 -->\nOne, redrafted.\n\n<!-- p:p2 -->\nTwo.\n</text>"
    code, out = drafted("replay", DOC, "s001", "--yes", responses_list=[other])
    assert code == 1 and "missing-target" in out and "p3" in out, out
    return out


def test_batch_stop_on_a_gone_target_names_drop_missing(drafted, tmp_path):
    out = _gone_p3(drafted, tmp_path, [{"target": "p1", "text": "Uno."}, {"target": "p3", "text": "Tres."}])
    assert "keep-edit s002 --drop-missing" in out, out
    code, out = drafted("keep-edit", DOC, "s002")
    assert code == 2 and "--drop-missing" in out, out


def test_keep_edit_drop_missing_keeps_the_rest_and_records_the_dropped(drafted, tmp_path):
    _gone_p3(drafted, tmp_path, [{"target": "p1", "text": "Uno."}, {"target": "p2", "text": "Dos."},
                                 {"target": "p3", "text": "Tres."}])
    code, out = drafted("keep-edit", DOC, "s002", "--drop-missing")
    assert code == 0, out
    assert "dropped p3" in out, out
    st = step("s002")
    assert (st.scope, st.target) == ("paragraphs", "p1,p2")
    assert [e["target"] for e in yaml.safe_load(st.body)["edits"]] == ["p1", "p2"]
    assert st.extra.get("dropped") == ["p3"]
    code, out = drafted("run", DOC, "s002")
    assert code == 0, out
    after = texts("s002")
    assert (after["p1"], after["p2"]) == ("Uno.", "Dos.") and "p3" not in after


def test_keep_edit_drop_missing_refuses_when_every_entry_is_gone(drafted, tmp_path):
    _gone_p3(drafted, tmp_path, [{"target": "p3", "text": "Tres."}])
    body = step("s002").body
    code, out = drafted("keep-edit", DOC, "s002", "--drop-missing")
    assert code == 2 and "every" in out and "drop" in out, out
    assert step("s002").body == body


def test_keep_edit_drop_missing_is_for_a_batch_only(drafted):
    assert drafted("add", DOC, "edit", "--scope", "paragraph", "--target", "p2", "--body", "Two, by hand.")[0] == 0
    code, out = drafted("keep-edit", DOC, "s002", "--drop-missing")
    assert code == 2 and "batch" in out, out


def test_keep_edit_drop_missing_with_nothing_gone_just_keeps(drafted, tmp_path):
    batch(drafted, tmp_path, [{"target": "p1", "text": "Uno."}, {"target": "p3", "text": "Tres."}])
    assert drafted("run", DOC, "s002")[0] == 0
    code, out = drafted("keep-edit", DOC, "s002", "--drop-missing")
    assert code == 0, out
    st = step("s002")
    assert st.target == "p1,p3" and "dropped" not in st.extra
