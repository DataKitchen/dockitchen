"""writer.py branch and checkout <head>: the plan without --yes, a run with --yes, bad input."""
from dockitchen.engine import branches
from dockitchen.engine.cli import _parse_then
from dockitchen.engine.steps import get_current
import pytest
from engine_helpers import add, backend, run, use

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)

D = "demo"
VERS = ("--version", "acme: Cut for data teams.", "--version", "health: Cut for health: commercial leaders.")


def test_branch_pick_judge_prints_picked(doc, picks, capsys, monkeypatch):
    use(monkeypatch, backend())
    code, out = run(capsys, "branch", D, "s001", *VERS, "--then", "none", "--pick", "judge", "--yes")
    assert code == 0, out
    assert "picked: " in out


def test_branch_bad_input_exits_2(doc, capsys):
    assert run(capsys, "branch", D, "s001", "--version", "only: one")[0] == 2
    assert run(capsys, "branch", D, "s001", "--version", "no colon", "--version", "b: x")[0] == 2
    assert run(capsys, "branch", D, "s001", *VERS, "--version-set", "ghost.label=x")[0] == 2
    assert run(capsys, "branch", D, "s001", *VERS, "--version-set", "health.color=x")[0] == 2
    assert run(capsys, "branch", D, "s001", *VERS, "--then", "bogus")[0] == 2


def test_branch_error_exits_1(doc, capsys, monkeypatch):
    from dockitchen.backends.fake import FakeBackend
    def boom(system, user, model):
        raise RuntimeError("boom")
    use(monkeypatch, FakeBackend(boom))
    code, out = run(capsys, "branch", D, "s001", *VERS, "--then", "none", "--yes")
    assert code == 1 and "error: " in out


def test_parse_then():
    assert _parse_then(None) is None
    assert _parse_then("review") == "review"
    assert _parse_then("none") == "none"
    assert _parse_then("loop:ai_score<0.4") == {"action": "loop", "until": "ai_score<0.4"}
    assert _parse_then("loop:score>=30:blog-post:2") == {"action": "loop", "until": "score>=30:blog-post", "max_rounds": 2}
    assert _parse_then("loop:ai_score<0.4:2") == {"action": "loop", "until": "ai_score<0.4", "max_rounds": 2}


def test_checkout_head_sets_current(doc, capsys, monkeypatch):
    use(monkeypatch, backend())
    run(capsys, "branch", D, "s001", *VERS, "--then", "none", "--yes")
    step = branches.heads(D)["health"]["step"]
    code, out = run(capsys, "checkout", D, "health")
    assert code == 0 and f"current: {step}" in out
    assert get_current(D) == step


def test_checkout_unknown_exits_2(doc, capsys):
    assert run(capsys, "checkout", D, "nonesuch")[0] == 2


def test_deleting_the_current_version_makes_the_next_version_current(doc, capsys, monkeypatch):
    """Approved in the mockup (2026-12-09): delete the whole current version and the next remaining one is current."""
    use(monkeypatch, backend())
    assert run(capsys, "branch", D, "s001", *VERS, "--then", "none", "--yes")[0] == 0
    hs = branches.heads(D)
    dk, ph = hs["acme"]["step"], hs["health"]["step"]
    assert get_current(D) == dk
    code, out = run(capsys, "prune", D, dk, "--yes")
    assert code == 0, out
    assert "acme" not in branches.heads(D)
    assert get_current(D) == ph and f"current: {ph}" in out


def test_deleting_part_of_a_version_keeps_it_current(doc, picks, capsys, monkeypatch):
    use(monkeypatch, backend())
    assert run(capsys, "branch", D, "s001", *VERS, "--yes")[0] == 0     # then: one review round per version
    hs = branches.heads(D)
    trail = hs["acme"]["trail"]
    assert get_current(D) == trail[-1] and len(trail) == 3
    assert run(capsys, "prune", D, trail[1], "--yes")[0] == 0
    assert get_current(D) == trail[0] == branches.head_step(D, "acme")


def test_deleting_a_step_after_the_branch_point_that_is_no_version_goes_to_its_parent(doc, capsys, monkeypatch):
    use(monkeypatch, backend())
    assert run(capsys, "branch", D, "s001", *VERS, "--then", "none", "--yes")[0] == 0
    add(D, "s009", after="s001", action="revise", scope="document", body="Not a version.")
    from dockitchen.engine.steps import set_current
    set_current(D, "s009")
    assert run(capsys, "prune", D, "s009", "--yes")[0] == 0
    assert get_current(D) == "s001"


def test_a_stopped_branch_prints_a_command_that_finishes_it(doc, picks, capsys, monkeypatch):
    """Fix 2026-12-10: `branch` (no template) names the same command with --resume; it runs the review that stopped,
    then the meta-review and its apply, and makes nothing twice."""
    import re
    import shlex
    from dockitchen.engine.steps import list_steps
    from dockitchen.engine.store import latest_run
    from test_branches import _reviewer_down_once
    use(monkeypatch, _reviewer_down_once())
    code, out = run(capsys, "branch", D, "s001", "--version", "acme: Cut for data teams.",
                    "--version", "health: Cut for health commercial leaders; don't pad.",
                    "--version-set", "health.label=Health cut", "--yes")
    assert code == 1 and "reviewer down" in out, out
    m = re.search(r"to finish the branch: fix what stopped (s\d{3}), then `([^`]+)`", out)
    assert m and "--resume" in m.group(2), out
    root = branches.heads(D)["health"]["step"]
    use(monkeypatch, backend())
    code, out = run(capsys, *shlex.split(m.group(2)))
    assert code == 0, out
    steps = {s.id: s for s in list_steps(D)}
    h = branches.heads(D)["health"]
    assert h["label"] == "Health cut" and h["trail"][:2] == [root, m.group(1)]
    assert steps[h["step"]].action == "apply-review"
    assert len([s for s in steps.values() if s.after == "s001"]) == 2
    assert [s.id for s in steps.values() if latest_run(D, s.id) is None] == []
    code, out = run(capsys, *shlex.split(m.group(2)))        # finished: the same command does nothing more
    assert code == 0 and "nothing to finish" in out and len(list_steps(D)) == len(steps), out
