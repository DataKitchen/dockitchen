"""writer.py loop: the plan without --yes, a run with --yes, bad input."""
import yaml

from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import get_current
import pytest
from engine_helpers import REVIEWERS, backend, fake, run, two, use

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)

D = "demo"
PANEL = ",".join(REVIEWERS)


def test_loop_without_yes_prints_plan_runs_nothing(doc, capsys, monkeypatch):
    use(monkeypatch, None)  # would blow up if a backend were built
    code, out = run(capsys, "loop", D, "s001", "--until", "score>=30", "--panel", PANEL)
    assert code == 0
    assert "start: s001" in out and "target: score>=30" in out and "max rounds: 3" in out
    assert "ceiling: " in out and " model calls" in out
    assert "nothing run; rerun with --yes" in out
    assert len(list(doc_paths(D).steps_dir.glob("*.md"))) == 1
    assert not (doc_paths(D).recipe / "loops").exists()


def test_loop_plan_shows_sapling_calls(doc, sap, capsys):
    code, out = run(capsys, "loop", D, "s001", "--until", "ai_score<0.3", "--panel", PANEL, "--max-rounds", "2")
    assert code == 0 and "Sapling calls: 3" in out and "sapling" in out


def test_loop_yes_runs_and_reports(doc, sap, picks, capsys, monkeypatch):
    use(monkeypatch, fake())
    code, out = run(capsys, "loop", D, "s001", "--until", "ai_score<0.6", "--panel", PANEL, "--yes")
    assert code == 0, out
    assert "round 1: " in out and " -> " in out and "round 2: " in out
    assert "stopped: target" in out
    lines = out.splitlines()
    best = next(l for l in lines if l.startswith("best: ")).split()[1]
    assert best == get_current(D)
    path = doc_paths(D).root / "loops" / "l001.md"
    assert f"report: {path}" in out and path.exists()
    rec = yaml.safe_load((doc_paths(D).recipe / "loops" / "l001.yaml").read_text())
    assert rec["stopped"] == "target"


def test_loop_bad_until_exits_2(doc, capsys):
    code, out = run(capsys, "loop", D, "s001", "--until", "make it good")
    assert code == 2 and "unknown target" in out


def test_loop_bad_max_rounds_exits_2(doc, capsys):
    code, out = run(capsys, "loop", D, "s001", "--until", "no_high_points", "--panel", PANEL, "--max-rounds", "9")
    assert code == 2


def test_loop_error_exits_1(doc, sap, picks, capsys, monkeypatch):
    from dockitchen.backends.fake import FakeBackend
    def boom(system, user, model):
        raise RuntimeError("boom")
    use(monkeypatch, FakeBackend(boom))
    code, out = run(capsys, "loop", D, "s001", "--until", "no_high_points", "--panel", PANEL, "--yes")
    assert code == 1 and "stopped: error" in out and "error: " in out and "report: " in out


def test_loop_from_a_head_that_stops_worse_leaves_the_head_on_best(doc, sap, picks, capsys, monkeypatch):
    """Final fix wave, item 2: the head follows the version the loop ended on, not the last step it ran."""
    from dockitchen.engine import branches
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none"), backend())
    ph = out["versions"]["health"]
    sap["scores"] = [0.9, 0.6, 0.8, 0.1]                  # round 1 improves, round 2 goes the wrong way
    use(monkeypatch, backend())
    code, text = run(capsys, "loop", D, ph, "--until", "ai_score<0.3", "--panel", PANEL, "--yes")
    assert code == 0, text
    assert "stopped: worse" in text
    rec = yaml.safe_load((doc_paths(D).recipe / "loops" / "l001.yaml").read_text())
    assert rec["stopped"] == "worse" and rec["best"] == rec["rounds"][0]["apply"]
    h = branches.heads(D)["health"]
    assert h["step"] == rec["best"] == get_current(D) and h["trail"][-1] == rec["best"] and h["trail"][0] == ph
    assert branches.head_step(D, "acme") == out["versions"]["acme"]
