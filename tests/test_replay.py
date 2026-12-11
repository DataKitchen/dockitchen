"""Replay plans (engine/replay.py `plan_replay`): which steps rerun and how many model calls they cost."""
import pytest

from dockitchen.engine.replay import ReplayPlan, plan_replay
from dockitchen.engine.steps import Step, new_step_path, save_step


def add(doc, id, body="", **kw):
    st = Step(id=id, body=body, path=new_step_path(doc, id, kw["action"]), **kw)
    save_step(st)
    return st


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
