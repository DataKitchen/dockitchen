import pytest

from dockitchen.engine.graph import Graph, GraphError, render_mermaid
from dockitchen.engine.steps import Step
from pathlib import Path


def steps_after(mapping):
    return [Step(id=i, after=a, action="revise", scope="paragraph", target="p1",
                 path=Path(f"/x/{i}-revise-p1.md")) for i, a in mapping.items()]


G = {"s001": "seed", "s002": "s001", "s003": "s001", "s004": "s002"}


def test_branch_and_order():
    g = Graph.from_steps(steps_after(G))
    assert g.children("s001") == ["s002", "s003"]
    assert g.descendants("s001") == ["s002", "s004", "s003"]
    assert g.parent("s004") == "s002"
    assert g.order() == ["s001", "s002", "s004", "s003"]
    assert g.children("seed") == ["s001"]


def test_missing_parent_names_file():
    with pytest.raises(GraphError, match=r"s002-revise-p1.md.*after: s009"):
        Graph.from_steps(steps_after({"s001": "seed", "s002": "s009"}))


def test_cycle_rejected():
    with pytest.raises(GraphError, match="cycle"):
        Graph.from_steps(steps_after({"s001": "s002", "s002": "s001"}))


def test_mermaid_marks_current_and_stale():
    g = Graph.from_steps(steps_after(G))
    out = render_mermaid(g, current="s002", stale={"s004"}, unreproducible={"s003"})
    assert out.startswith("graph TD")
    assert "s002" in out and ":::current" in out and ":::stale" in out and ":::unreproducible" in out
    assert "seed --> s001" in out and "s001 --> s002" in out
    assert "classDef current" in out


def test_duplicate_step_id_names_both_files():
    steps = steps_after({"s001": "seed", "s002": "s001"})
    steps.append(Step(id="s002", after="s001", action="rewrite", path=Path("/x/s002-rewrite.md")))
    with pytest.raises(GraphError, match=r"s002.*s002-revise-p1.md.*s002-rewrite.md"):
        Graph.from_steps(steps)
