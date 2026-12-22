"""`dockitchen revert` and the `revert` step (0.6.1): take back a step's changes with no model call, settle the point or
comment behind them, Undo, and replay that keeps a settled point out."""
import pytest

from dockitchen import changes, comments
from dockitchen.backends.fake import FakeBackend
from dockitchen.engine.cli import BadInput
from dockitchen.engine.cli import main as cli_main
from dockitchen.engine.replay import execute_replay, plan_replay
from dockitchen.engine.runner import edit_base, run_step
from dockitchen.engine.steps import Step, get_current, list_steps, new_step_path, save_step, set_current
from dockitchen.engine.store import latest_document

pytestmark = pytest.mark.usefixtures("engine_env")

FIRST = ("<text># Title\n\n## Intro\n\nOne fish.\n\nTwo fish.\n\nRed fish.\n\n"
         "| a | b |\n| - | - |\n| 1 | 2 |\n\n![A cat](images/out/cat.png)</text>")
# ids: t, h:intro, p1, p2, p3, p4 (table), img:1 (image)


def add(doc, id, body="", **kw):
    st = Step(id=id, body=body, path=new_step_path(doc, id, kw["action"]), **kw)
    save_step(st)
    return st


def run_ok(doc, step_id, *responses):
    r = run_step(doc, step_id, FakeBackend(list(responses)))
    assert r.stop is None, r.stop
    set_current(doc, step_id)
    return r


def text(doc, step=None):
    return latest_document(doc, step or get_current(doc)).render()


REVISED = ("<text><!-- t -->\n# Title\n\n<!-- h:intro -->\n## Intro\n\n<!-- p:p1 -->\nOne blue fish.\n\n"
           "<!-- p:p3 -->\nRed fish.\n\nA new one.\n\n<!-- p:p4 -->\n| a | b |\n| - | - |\n| 1 | 3 |\n\n"
           "<!-- img:1 -->\n![A dog](images/out/dog.png)</text>")
# p1 changed, p2 deleted, p6 added, p4 (table) and p5 (image) changed


DOC = "demo"


@pytest.fixture
def doc(cli):
    assert cli("new", DOC)[0] == 0
    tmp_doc = DOC
    add(tmp_doc, "s001", after="seed", action="draft", body="Draft it.")
    run_ok(tmp_doc, "s001", FIRST)
    add(tmp_doc, "s002", after="s001", action="revise", body="Tighten it.")
    run_ok(tmp_doc, "s002", REVISED)
    return tmp_doc


def kinds(ch):
    return [(e["para"], e["kind"]) for e in ch["entries"] if e["kind"] != "same"]


def test_step_changes(doc):
    ch = changes.step_changes(doc, "s002")
    assert kinds(ch) == [("p1", "changed"), ("p2", "deleted"), ("p5", "added"), ("p4", "changed"), ("img:1", "changed")]
    assert ch["head"] and not ch["first"]
    assert {e["para"]: e["block"] for e in ch["entries"]}["p4"] == "table"
    assert changes.step_changes(doc, "s001")["first"]


def test_revert_whole_step_then_undo_then_undo_again(doc):
    before, after = text(doc, "s001"), text(doc, "s002")
    out = changes.revert(doc, "s002")
    assert out["step"] == "s003" and get_current(doc) == "s003"
    st = list_steps(doc)[-1]
    assert st.action == "revert" and st.extra["reverts"] == "s002" and st.model is None
    d = latest_document(doc, "s003")
    assert d.render(markers=False) == latest_document(doc, "s001").render(markers=False)
    assert "p2" not in d.ids() and "p5" not in d.ids()      # put back with a new id: ids are never reused
    assert d.get("img:1").image.path == "images/out/cat.png"       # the image's path comes back
    # Undo: a revert of the revert
    changes.revert(doc, "s003")
    assert latest_document(doc, "s004").render(markers=False) == latest_document(doc, "s002").render(markers=False)
    changes.revert(doc, "s004")
    assert latest_document(doc, "s005").render(markers=False) == latest_document(doc, "s001").render(markers=False)
    assert before != after


def test_revert_one_paragraph(doc):
    changes.revert(doc, "s002", ["p2"])         # put the deleted paragraph back, where it was
    d = latest_document(doc, get_current(doc))
    texts = [e.text for e in d.elements if e.kind == "paragraph"]
    assert texts[:3] == ["One blue fish.", "Two fish.", "Red fish."]
    changes.revert(doc, get_current(doc), None)  # Undo
    changes.revert(doc, get_current(doc), None)
    cur = get_current(doc)
    with pytest.raises(BadInput):
        changes.revert(doc, cur, ["p99"])


def test_only_the_current_version(doc):
    with pytest.raises(BadInput, match="not the current version"):
        changes.revert(doc, "s001")
    with pytest.raises(BadInput, match="first draft"):
        set_current(doc, "s001")
        from dockitchen.engine import heads
        heads.set_main(doc, "s001")
        changes.revert(doc, "s001")


def test_stale_after_is_refused(doc):
    with pytest.raises(BadInput, match="the draft changed"):
        changes.revert(doc, "s002", after="s001")


def test_step_with_no_text_change(doc):
    base = edit_base(latest_document(doc, "s002"), "paragraph", "p1")
    add(doc, "s003", after="s002", action="edit", scope="paragraph", target="p1", base=base, body="One blue fish.\n")
    run_ok(doc, "s003")
    with pytest.raises(BadInput, match="nothing to revert"):
        changes.revert(doc, "s003")


def test_review_has_nothing_to_revert(doc):
    add(doc, "s003", after="s002", action="review", reviewers=["writing-editor"])
    run_ok(doc, "s003", "<text>1. [low] Say more.</text>")
    with pytest.raises(BadInput, match="review"):
        changes.revert(doc, "s003")


def test_hand_edit_names_itself_and_revert_names_the_step(doc):
    base = edit_base(latest_document(doc, "s002"), "paragraph", "p3")
    add(doc, "s003", after="s002", action="edit", scope="paragraph", target="p3", base=base, body="Red, red fish.\n",
        extra={"by": "pat"})
    run_ok(doc, "s003")
    ch = changes.step_changes(doc, "s003")
    assert [e["causes"] for e in ch["entries"] if e["kind"] != "same"] == [[{"kind": "edit", "by": "pat"}]]
    out = changes.revert(doc, "s003")
    ch = changes.step_changes(doc, out["step"])
    assert [e["causes"] for e in ch["entries"] if e["kind"] != "same"] == [[{"kind": "revert", "step": "s003"}]]


def test_a_branch_step_is_read_only(doc):
    add(doc, "s003", after="s001", action="revise", body="Another try.")
    r = run_step(doc, "s003", FakeBackend([REVISED]))
    assert r.stop is None
    assert get_current(doc) == "s002"
    with pytest.raises(BadInput, match="not the current version"):
        changes.revert(doc, "s003")
    assert not changes.step_changes(doc, "s003")["head"]


def test_cli_and_json(doc, capsys):
    assert cli_main(["revert", doc, "s002", "--paragraph", "p1"]) == 0
    out = capsys.readouterr().out
    assert "reverted p1 of s002 as s003" in out
    assert latest_document(doc, "s003").get("p1").text == "One fish."
    assert cli_main(["revert", doc, "s003", "--all", "--paragraph", "p1"]) == 2
    assert cli_main(["diff", doc, "s003", "--paragraphs"]) == 0
    assert "p1 changed (revert of s002)" in capsys.readouterr().out


# -- settling: points and comments ----------------------------------------------------------------------------------

REVIEW = "<text>1. [high] Say what a failure prints.\n2. [low] Shorter title.</text>"
APPLIED = ("<text><!-- t -->\n# Title\n\n<!-- h:intro -->\n## Intro\n\n<!-- p:p1 -->\nOne fish prints.\n\n"
           "<!-- p:p2 -->\nTwo fish print.\n\n<!-- p:p3 -->\nRed fish.\n\n<!-- p:p4 -->\n| a | b |\n| - | - |\n| 1 | 2 |"
           "\n\n<!-- img:1 -->\n![A cat](images/out/cat.png)</text>")


@pytest.fixture
def applied(cli):
    """s001 draft, s002 review (editor 1 and 2), s003 a person's apply of editor 1 only: it changed p1 and p2."""
    assert cli("new", DOC)[0] == 0
    tmp_doc = DOC
    add(tmp_doc, "s001", after="seed", action="draft", body="Draft it.")
    run_ok(tmp_doc, "s001", FIRST)
    add(tmp_doc, "s002", after="s001", action="review", reviewers=["writing-editor"])
    run_ok(tmp_doc, "s002", REVIEW)
    add(tmp_doc, "s003", after="s002", action="apply-review", from_review="s002",
        body="Say what a failure prints.\n", extra={"picks": ["editor 1"]})
    run_ok(tmp_doc, "s003", APPLIED)
    return tmp_doc


def test_a_point_is_reverted_as_a_whole_and_settled(applied):
    ch = changes.step_changes(applied, "s003")
    causes = [e["causes"] for e in ch["entries"] if e["kind"] != "same"]
    assert len(causes) == 2 and all(c[0]["point"] == "editor 1" and c[0]["sev"] == "high" for c in causes)
    out = changes.revert(applied, "s003", ["p1"])
    assert out["reverted"] == ["p1", "p2"]          # the point changed both: both go back
    assert out["settled"] == [{"review": "s002", "point": "editor 1"}]
    assert changes.settled_points(applied) == {("s002", "editor 1")}
    from dockitchen import review_points
    pts, _ = review_points.read(applied, "s002")
    assert [(p["number"], p["settled"]) for p in pts] == [(1, True), (2, False)]
    d = latest_document(applied, out["step"])
    assert d.get("p1").text == "One fish." and d.get("p2").text == "Two fish."
    # the canvas: the meta box marks the point settled (shown "you removed it"); the apply step's draft has the
    # "Changes in this step" data, read only now (not the current version); the revert step's own tab can revert
    from dockitchen import flow_canvas
    from dockitchen.engine.config import doc_paths
    meta = doc_paths(applied).root / "meta"        # the meta-reviewer's picks, as after a review round
    meta.mkdir(exist_ok=True)
    (meta / "s002.md").write_text("## Apply\n1. [editor 1] Say what a failure prints.\n## Rejected\n- [editor 2]: no.\n")
    (meta / "s002.apply.txt").write_text("1. [editor 1] Say what a failure prints.\n")
    data = flow_canvas.build(applied)
    pts = [p for n in data["nodes"] for p in (n.get("points") or [])]
    assert any(p.get("settled") for p in pts) and not all(p.get("settled") for p in pts)
    tabs = {n["id"]: t["changes"] for n in data["nodes"] for t in (n.get("tabs") or []) if t.get("changes")}
    assert tabs["s003-out"]["head"] is False and tabs[f"{out['step']}-out"]["head"] is True
    assert [e["kind"] for e in tabs["s003-out"]["entries"] if e["kind"] != "same"] == ["changed", "changed"]
    assert not any("Changes in this step" == t["label"] for n in data["nodes"] if n["id"] in ("s001-out", "s002-out")
                   for t in n.get("tabs") or [])          # no tab on the first draft or a review
    # Undo puts the point back
    undo = changes.revert(applied, out["step"])
    assert undo["unsettled"] == [{"review": "s002", "point": "editor 1"}]
    assert changes.settled_points(applied) == set()


def test_replay_keeps_a_settled_point_out(applied):
    from dockitchen.engine.store import latest_run
    first = (latest_run(applied, "s003") / "prompt.md").read_text()
    assert "Say what a failure prints" in first.split("which are your instructions:", 1)[1]
    out = changes.revert(applied, "s003")
    assert out["settled"] == [{"review": "s002", "point": "editor 1"}]
    be = FakeBackend([REVIEW, APPLIED.replace("One fish prints.", "One fish.").replace("Two fish print.", "Two fish.")])
    stops = execute_replay(applied, plan_replay(applied, "s002"), be)
    assert [s.reason for s in stops if s.reason != "review-changed"] == []
    apply_prompt = be.calls[1][1]
    picked = apply_prompt.split("which are your instructions:", 1)[1]
    assert "Say what a failure prints" not in picked
    # the revert's ops were settled: nothing left to take back, so it passes the text through
    assert latest_document(applied, out["step"]).get("p1").text == "One fish."


def test_a_comment_is_declined_and_undo_takes_that_back(doc):
    c = comments.add(doc, "Make p3 louder.", step="s002", target="p3")
    add(doc, "s003", after="s002", action="revise", body="Make the changes.", extra={"comments": [c.id]})
    run_ok(doc, "s003", REVISED.replace("Red fish.", "RED FISH!"))
    comments.resolve(doc, c.id)
    ch = changes.step_changes(doc, "s003")
    p3 = next(e for e in ch["entries"] if e["para"] == "p3")
    assert p3["causes"][0]["kind"] == "comment" and p3["causes"][0]["id"] == c.id
    out = changes.revert(doc, "s003", ["p3"])
    assert out["declined"] == [c.id]
    assert comments.get(doc, c.id).outcome == "declined" and comments.get(doc, c.id).status == "resolved"
    back = changes.revert(doc, out["step"])
    assert back["reopened"] == [c.id] and comments.get(doc, c.id).outcome is None
