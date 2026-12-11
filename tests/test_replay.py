import shutil

import pytest

from dockitchen.backends import BackendError
from dockitchen.backends.fake import FakeBackend
from dockitchen.engine.config import doc_paths
from dockitchen.engine.graph import Graph
from dockitchen.engine.replay import (ReplayPlan, drop_step, edit_to_revise, execute_replay, keep_edit,
                           plan_replay, plan_stale, retarget)
from dockitchen.engine.runner import edit_base, run_step
from dockitchen.engine.steps import Step, get_current, list_steps, new_step_path, save_step, set_current
from dockitchen.engine.store import latest_document, latest_run
from engine_helpers import PERSONAS

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)

FIRST = "<text># Title\n\n## Intro\n\nOne.\n\nTwo.</text>"  # ids t, h:intro, p1, p2
# a redraft that keeps p1 (new words) and loses p2
REDRAFT = "<text><!-- t -->\n# Title\n\n<!-- h:intro -->\n## Intro\n\n<!-- p:p1 -->\nOne again.</text>"
# a redraft that keeps p1 and p2 but changes p1
REDRAFT_BOTH = ("<text><!-- t -->\n# Title\n\n<!-- h:intro -->\n## Intro\n\n<!-- p:p1 -->\n"
                "One, changed.\n\n<!-- p:p2 -->\nTwo.</text>")


def add(doc, id, body="", **kw):
    st = Step(id=id, body=body, path=new_step_path(doc, id, kw["action"]), **kw)
    save_step(st)
    return st


def run_ok(doc, step_id, *responses):
    r = run_step(doc, step_id, FakeBackend(list(responses)))
    assert r.stop is None, r.stop
    return r


@pytest.fixture
def doc(tmp_doc, tmp_path):
    shutil.copytree(PERSONAS, tmp_path / "personas")
    add(tmp_doc, "s001", after="seed", action="draft", body="Draft it.")
    run_ok(tmp_doc, "s001", FIRST)
    assert latest_document(tmp_doc, "s001").ids() == ["t", "h:intro", "p1", "p2"]
    return tmp_doc


def text(t):
    return f"<text>{t}</text>"


# -- planning -------------------------------------------------------------------

def test_plan_counts_calls(tmp_doc):  # seed→s001 draft→s002 revise→s003 review(3)
    add(tmp_doc, "s001", after="seed", action="draft")
    add(tmp_doc, "s002", after="s001", action="revise", scope="paragraph", target="p1", body="x")
    add(tmp_doc, "s003", after="s002", action="review",
        reviewers=["skeptical-data-engineer", "data-leader-buyer", "writing-editor"])
    assert plan_replay(tmp_doc, "seed") == ReplayPlan(["s001", "s002", "s003"], 5)
    assert plan_replay(tmp_doc, "s002") == ReplayPlan(["s002", "s003"], 4)


def test_plan_counts_zero_for_edit_python_image_and_excludes_publish(tmp_doc):
    add(tmp_doc, "s001", after="seed", action="draft")
    add(tmp_doc, "s002", after="s001", action="edit", scope="paragraph", target="p1", base="abc")
    add(tmp_doc, "s003", after="s002", action="python", run="x.py")
    add(tmp_doc, "s004", after="s003", action="draft", scope="image", target="img:hero")
    add(tmp_doc, "s005", after="s004", action="revise", scope="image", target="img:hero.caption")
    add(tmp_doc, "s006", after="s005", action="publish", publisher="blog_draft")
    add(tmp_doc, "s007", after="s001", action="rewrite", scope="paragraph", target="p2")
    plan = plan_replay(tmp_doc, "seed")
    assert plan == ReplayPlan(["s001", "s002", "s003", "s004", "s005", "s007"], 3)


def test_plan_in_graph_order_across_branches(tmp_doc):
    add(tmp_doc, "s001", after="seed", action="draft")
    add(tmp_doc, "s002", after="s001", action="revise", scope="paragraph", target="p1")
    add(tmp_doc, "s003", after="s001", action="revise", scope="paragraph", target="p2")
    add(tmp_doc, "s004", after="s002", action="revise", scope="paragraph", target="p1")
    assert plan_replay(tmp_doc, "s001").steps == ["s001", "s002", "s004", "s003"]
    assert plan_replay(tmp_doc, "s003").steps == ["s003"]
    with pytest.raises(KeyError):
        plan_replay(tmp_doc, "s099")


# -- execute --------------------------------------------------------------------

def branchy(doc):
    """s001→s002(revise p2)→s004 ; s001→s003(revise p1); all run once."""
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p2", body="x")
    add(doc, "s003", after="s001", action="revise", scope="paragraph", target="p1", body="y")
    add(doc, "s004", after="s002", action="revise", scope="paragraph", target="p1", body="z")
    run_ok(doc, "s002", text("Two, revised."))
    run_ok(doc, "s003", text("One, by s003."))
    run_ok(doc, "s004", text("One, by s004."))


def test_stop_skips_subtree_but_finishes_sibling_branch(doc):
    branchy(doc)
    be = FakeBackend([REDRAFT, text("One, by s003 again.")])
    stops = execute_replay(doc, plan_replay(doc, "s001"), be)
    assert [s.step_id for s in stops] == ["s002"]
    assert stops[0].reason == "missing-target" and "p2" in stops[0].detail
    assert latest_run(doc, "s001").name == "002"
    assert latest_run(doc, "s003").name == "002"
    assert latest_run(doc, "s004").name == "001"
    assert latest_run(doc, "s002").name == "001"
    assert len(be.calls) == 2
    assert latest_document(doc, "s003").get("p1").text == "One, by s003 again."


def test_backend_failure_mid_replay_leaves_earlier_runs(doc):
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p1", body="x")
    add(doc, "s003", after="s002", action="revise", scope="paragraph", target="p2", body="y")
    add(doc, "s004", after="s003", action="revise", scope="paragraph", target="p2", body="w")
    add(doc, "s005", after="s001", action="revise", scope="paragraph", target="p2", body="v")
    run_ok(doc, "s002", text("A."))
    run_ok(doc, "s003", text("B."))
    run_ok(doc, "s004", text("C."))
    run_ok(doc, "s005", text("D."))
    # order: s001, s002, s003 (backend fails), s004 skipped, s005
    answers = [REDRAFT_BOTH, text("A2."), BackendError("claude -p failed (exit 1)"), text("D2.")]

    def reply(system, user, model):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    stops = execute_replay(doc, plan_replay(doc, "s001"), FakeBackend(reply))
    assert [(s.step_id, s.reason) for s in stops] == [("s003", "backend-error")]
    assert latest_run(doc, "s001").name == "002" and latest_run(doc, "s002").name == "002"
    assert latest_document(doc, "s002").get("p1").text == "A2."
    assert latest_run(doc, "s003").name == "001"  # failed run kept on disk, latest unmoved
    assert (doc_paths(doc).build / "s003" / "runs" / "002").is_dir()
    assert latest_run(doc, "s004").name == "001"  # skipped
    assert latest_run(doc, "s005").name == "002"  # other branch finished
    assert latest_document(doc, "s005").get("p2").text == "D2."


def test_second_replay_after_retarget_runs_only_stale(doc):
    branchy(doc)
    stops = execute_replay(doc, plan_replay(doc, "s001"),
                           FakeBackend([REDRAFT, text("One, by s003 again.")]))
    assert [s.reason for s in stops] == ["missing-target"]
    retarget(doc, "s002", "p1")
    st = next(s for s in list_steps(doc) if s.id == "s002")
    assert st.target == "p1"
    plan = plan_stale(doc, "seed")
    assert plan == ReplayPlan(["s002", "s004"], 2)
    be = FakeBackend([text("One, by s002."), text("One, by s004 again.")])
    assert execute_replay(doc, plan, be) == []
    assert len(be.calls) == 2
    assert latest_run(doc, "s001").name == "002" and latest_run(doc, "s003").name == "002"
    assert latest_run(doc, "s002").name == "003"  # run 002 was the stopped one
    assert latest_run(doc, "s004").name == "002"
    assert plan_stale(doc, "seed") == ReplayPlan([], 0)


def test_review_changed_notice_reapplies_points_and_does_not_block(doc):
    add(doc, "s002", after="s001", action="review", scope="paragraph", target="p1",
        reviewers=["writing-editor"])
    add(doc, "s003", after="s002", action="apply-review", scope="paragraph", target="p1",
        from_review="s002", body="Cut the filler.")
    add(doc, "s004", after="s003", action="revise", scope="paragraph", target="p2", body="q")
    run_ok(doc, "s002", text("1. first point"))
    run_ok(doc, "s003", text("One, applied."))
    run_ok(doc, "s004", text("Two, revised."))

    be = FakeBackend([text("1. a different point"), text("One, applied again."),
                      text("Two, revised again.")])
    stops = execute_replay(doc, plan_replay(doc, "s002"), be)
    assert [(s.step_id, s.reason) for s in stops] == [("s003", "review-changed")]
    assert "s002" in stops[0].detail and "build/s002/runs/002/reviews" in stops[0].detail
    apply_user = be.calls[1][1]
    assert "Cut the filler." in apply_user and "a different point" in apply_user
    assert latest_run(doc, "s003").name == "002"
    assert latest_document(doc, "s003").get("p1").text == "One, applied again."
    assert latest_run(doc, "s004").name == "002"  # notice did not block the child

    # same reviews again: no notice
    be = FakeBackend([text("1. a different point"), text("One."), text("Two.")])
    assert execute_replay(doc, plan_replay(doc, "s002"), be) == []


def test_apply_review_first_run_has_no_notice(doc):
    add(doc, "s002", after="s001", action="review", scope="paragraph", target="p1",
        reviewers=["writing-editor"])
    add(doc, "s003", after="s002", action="apply-review", scope="paragraph", target="p1",
        from_review="s002", body="Do it.")
    stops = execute_replay(doc, plan_replay(doc, "s002"),
                           FakeBackend([text("1. p"), text("Applied.")]))
    assert stops == []


def test_keep_edit_repins_base_so_next_replay_does_not_ask(doc):
    base = edit_base(latest_document(doc, "s001"), "paragraph", "p1")
    add(doc, "s002", after="s001", action="edit", scope="paragraph", target="p1", base=base,
        body="My own words.\n")
    run_ok(doc, "s002")
    stops = execute_replay(doc, plan_replay(doc, "seed"), FakeBackend([REDRAFT_BOTH]))
    assert [(s.step_id, s.reason) for s in stops] == [("s002", "edit-conflict")]
    keep_edit(doc, "s002")
    st = next(s for s in list_steps(doc) if s.id == "s002")
    assert st.base == edit_base(latest_document(doc, "s001"), "paragraph", "p1") != base
    assert plan_stale(doc, "seed").steps == ["s002"]
    assert execute_replay(doc, plan_stale(doc, "seed"), FakeBackend([])) == []
    assert latest_document(doc, "s002").get("p1").text == "My own words."
    # a full replay with the same upstream text does not ask again
    assert execute_replay(doc, plan_replay(doc, "seed"), FakeBackend([REDRAFT_BOTH])) == []


# -- stop decisions -------------------------------------------------------------

def test_drop_step_reparents_children_and_keeps_runs(doc):
    branchy(doc)
    set_current(doc, "s002")
    drop_step(doc, "s002")
    ids = [s.id for s in list_steps(doc)]
    assert ids == ["s001", "s003", "s004"]
    s004 = next(s for s in list_steps(doc) if s.id == "s004")
    assert s004.after == "s001"
    assert Graph.from_steps(list_steps(doc)).children("s001") == ["s003", "s004"]
    assert (doc_paths(doc).build / "s002" / "runs" / "001").is_dir()
    assert get_current(doc) == "s001"
    assert "s004" in plan_stale(doc, "seed").steps  # its parent changed


def test_edit_to_revise_rewrites_step_file(doc):
    base = edit_base(latest_document(doc, "s001"), "paragraph", "p1")
    add(doc, "s002", after="s001", action="edit", scope="paragraph", target="p1", base=base,
        body="My words.\n")
    edit_to_revise(doc, "s002", "Make it shorter.")
    st = next(s for s in list_steps(doc) if s.id == "s002")
    assert (st.action, st.body, st.base, st.target) == ("revise", "Make it shorter.\n", None, "p1")
    assert "base:" not in st.path.read_text()
    assert plan_replay(doc, "s002") == ReplayPlan(["s002"], 1)
    assert execute_replay(doc, plan_replay(doc, "s002"), FakeBackend([text("Short.")])) == []
    assert latest_document(doc, "s002").get("p1").text == "Short."


def test_unexpected_exception_is_an_error_stop_and_other_branch_finishes(doc, monkeypatch):
    import dockitchen.engine.replay as replay_mod
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p1", body="x")
    add(doc, "s003", after="s002", action="revise", scope="paragraph", target="p1", body="y")
    add(doc, "s004", after="s001", action="revise", scope="paragraph", target="p2", body="z")
    real = replay_mod.run_step

    def flaky(d, sid, backend, **kw):
        if sid == "s002":
            raise ValueError("boom")
        return real(d, sid, backend, **kw)

    monkeypatch.setattr(replay_mod, "run_step", flaky)
    plan = ReplayPlan(["s002", "s003", "s004"], 3)
    stops = execute_replay(doc, plan, FakeBackend([text("Two, again.")]))
    assert [(s.step_id, s.reason, s.detail) for s in stops] == [("s002", "error", "ValueError: boom")]
    assert latest_run(doc, "s003") is None
    assert latest_document(doc, "s004").get("p2").text == "Two, again."
