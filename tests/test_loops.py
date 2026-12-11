"""The loop engine (engine/loops.py): review rounds until a target, with the fake backend and a fake Sapling."""
from pathlib import Path

import pytest
import yaml

from dockitchen.engine import loops, sapling
from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import get_current, list_steps
from engine_helpers import FIX, REVIEWERS, fake

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)

D = "demo"


def steps_by_id():
    return {s.id: s for s in list_steps(D)}


def test_parse_until_forms():
    assert loops.parse_until("ai_score<0.3") == loops.Target("ai_score", "<", 0.3, None)
    assert loops.parse_until("ai_score < 0.3") == loops.Target("ai_score", "<", 0.3, None)
    assert loops.parse_until("score>=30") == loops.Target("score", ">=", 30, "blog-post")
    assert loops.parse_until("score>=30:blog-post") == loops.Target("score", ">=", 30, "blog-post")
    assert loops.parse_until("no_high_points").kind == "no_high_points"
    assert loops.parse_until("score>=30.5").value == 30.5
    for bad in ("ai<0.3", "score<30", "ai_score>0.3", "", "no_high", "ai_score<0", "ai_score<1.5"):
        with pytest.raises(ValueError):
            loops.parse_until(bad)


def test_plan_cost(doc):
    p = loops.plan_loop(D, "s001", "score>=30", 3, REVIEWERS)
    assert p.ceiling == 3 * (3 + 1 + 1 + 1) + 1 == 19 and p.sapling_calls == 0
    p = loops.plan_loop(D, "s001", "no_high_points", 2, REVIEWERS)
    assert p.ceiling == 2 * (3 + 1 + 1) + 3 == 13
    assert p.start == "s001" and p.max_rounds == 2 and p.panel == REVIEWERS


def test_plan_needs_a_model_reviewer_for_score_and_no_high_points(doc, sap):
    """A Sapling-only panel has nobody to score against a rubric or to raise [high] points."""
    for until in ("score>=30", "no_high_points"):
        with pytest.raises(ValueError, match="at least one model reviewer"):
            loops.plan_loop(D, "s001", until, 2, ["sapling"])
    assert loops.plan_loop(D, "s001", "ai_score<0.3", 2, ["sapling"]).ceiling == 2 * (0 + 1 + 1)   # Sapling's own target
    assert loops.plan_loop(D, "s001", "no_high_points", 2, ["writing-editor", "sapling"]).panel == ["writing-editor", "sapling"]


def test_max_rounds_bounds(doc):
    for n in (0, 6):
        with pytest.raises(ValueError):
            loops.plan_loop(D, "s001", "no_high_points", n, REVIEWERS)
    assert loops.plan_loop(D, "s001", "no_high_points", 5, REVIEWERS).max_rounds == 5


def test_ai_target_adds_sapling(doc, sap):
    p = loops.plan_loop(D, "s001", "ai_score<0.3", 3, REVIEWERS)
    assert p.panel == REVIEWERS + ["sapling"] and p.sapling_calls == 4
    assert p.ceiling == 3 * (3 + 1 + 1)        # Sapling is no model call


def test_ai_target_without_key_refuses(doc, monkeypatch):
    monkeypatch.delenv("SAPLING_API_KEY", raising=False)
    monkeypatch.setattr(sapling, "_env_file", lambda: Path("/nonexistent/.env"))
    with pytest.raises(ValueError, match="SAPLING_API_KEY"):
        loops.plan_loop(D, "s001", "ai_score<0.3", 3, REVIEWERS)


def run(until, rounds=3, backend=None, extra=None, **plan_kw):
    plan = loops.plan_loop(D, "s001", until, rounds, REVIEWERS)
    for k, v in plan_kw.items():
        setattr(plan, k, v)
    return loops.run_loop(D, plan, backend or fake(), extra)


def test_stops_on_target(doc, sap, picks):
    out = run("ai_score<0.6")                 # 0.9 -> 0.7 -> 0.5
    assert out.stopped == "target" and len(out.rounds) == 2 and out.before == 0.9
    assert [r["value"] for r in out.rounds] == [0.7, 0.5]
    assert get_current(D) == out.best == out.rounds[-1]["apply"]
    # every loop step carries {loop, round}; the before-measure is round 0
    by = steps_by_id()
    made = [s for s in by.values() if s.extra.get("loop") == out.loop_id]
    assert {s.extra["round"] for s in made} == {0, 1, 2}
    assert by[out.rounds[0]["measure"]].reviewers == ["sapling"]
    assert by[out.rounds[0]["measure"]].after == out.rounds[0]["apply"]
    assert by[out.rounds[1]["review"]].after == out.rounds[0]["apply"]
    # real Sapling calls: the start, then one per new version (the panel review reuses the measure's answer)
    assert len(sap["calls"]) == 3


def test_loop_moves_main_only_when_on_main(doc, sap, picks, monkeypatch):
    """Task 8 (plan review I9): a loop ending moves `main` for someone on main, and only the person otherwise."""
    from dockitchen.engine import heads
    monkeypatch.setenv("DOCKITCHEN_USER", "gil")             # on main
    out = run("ai_score<0.1", rounds=1)
    assert heads.read(D)["main"] == out.best == get_current(D)
    monkeypatch.setenv("DOCKITCHEN_USER", "chris")
    heads.set_user_current(D, "s001")                         # chris checks out the start
    out2 = run("ai_score<0.1", rounds=1)
    assert get_current(D) == out2.best != out.best
    assert heads.read(D)["main"] == out.best                  # main stayed where gil's loop left it


def test_stops_on_rounds(doc, sap, picks):
    out = run("ai_score<0.1", rounds=2, extra={"by": "chris"})
    assert out.stopped == "rounds" and len(out.rounds) == 2
    assert get_current(D) == out.best == out.rounds[-1]["apply"]
    assert all(s.extra.get("by") == "chris" for s in list_steps(D) if s.extra.get("loop"))
    assert len(sap["calls"]) == 3 == loops.plan_loop(D, "s001", "ai_score<0.1", 2, REVIEWERS).sapling_calls


def test_stops_on_worse_keeps_best(doc, sap, picks):
    sap["scores"] = [0.9, 0.6, 0.8, 0.1]
    out = run("ai_score<0.3")
    assert out.stopped == "worse" and len(out.rounds) == 2
    assert out.best == out.rounds[0]["apply"] and get_current(D) == out.best


def test_stops_on_worse_score_target(doc, picks):
    # the scorer gives 20; a version with the bonus token gets 22, so round 1 improves and round 2 is worse
    backend = fake(bonus={"Thesis-bonus": 2}, edits={"A": "Thesis-bonus " + FIX})
    calls = {"n": 0}
    real = backend._responses

    def answer(system, user, model):
        if not system.startswith("# Reviewer") and not system.startswith("# Scorer"):
            calls["n"] += 1
            if calls["n"] == 2:     # round 2's apply drops the bonus token
                doc_text = user.split("<document>\n", 1)[1].split("</document>", 1)[0]
                return "<text>\n" + doc_text.replace("Thesis-bonus ", "") + "</text>\nApplied."
        return real(system, user, model)

    backend._responses = answer
    out = run("score>=30", backend=backend)
    assert out.before == 20 and [r["value"] for r in out.rounds] == [22, 20]
    assert out.stopped == "worse" and out.best == out.rounds[0]["apply"] == get_current(D)


def test_stops_on_small_change(doc, sap, picks):
    out = run("ai_score<0.1", backend=fake(edits={"A": "ok"}))
    assert out.stopped == "small-change" and len(out.rounds) == 1
    assert out.rounds[0]["words_changed"] < 0.02


def test_stops_on_no_picks(doc, sap, picks):
    picks["empty"] = True
    out = run("ai_score<0.1")
    assert out.stopped == "no-picks" and len(out.rounds) == 1 and out.rounds[0]["apply"] is None
    assert get_current(D) == out.best == "s001"
    assert not any(s.action == "apply-review" for s in list_steps(D))


def test_stops_on_shape(doc, sap, picks, monkeypatch):
    monkeypatch.setattr(loops, "condition_met", lambda c, d, doc: (c == "shape-fails", "missing faq"))
    out = run("ai_score<0.1")
    assert out.stopped == "shape" and len(out.rounds) == 1
    assert out.rounds[0]["measure"] is None and len(sap["calls"]) == 1
    # the unmeasured version that fails the shape check is not kept: the loop ends on the best measured one
    assert out.best == "s001" == get_current(D)
    report = (doc_paths(D).root / "loops" / f"{out.loop_id}.md").read_text()
    assert f"{out.rounds[0]['apply']} failed the shape check" in report


def test_shape_after_a_good_round_keeps_that_round(doc, sap, picks, monkeypatch):
    seen = {"n": 0}

    def shape(c, d, doc):
        seen["n"] += 1
        return seen["n"] == 2, "missing faq"
    monkeypatch.setattr(loops, "condition_met", shape)
    out = run("ai_score<0.1")
    assert out.stopped == "shape" and len(out.rounds) == 2
    assert out.best == out.rounds[0]["apply"] == get_current(D)


def test_stops_on_ceiling(doc, sap, picks):
    out = run("ai_score<0.1", ceiling=6)       # one round is 3 reviewers + meta + apply = 5
    assert out.stopped == "ceiling" and len(out.rounds) == 1 and out.calls == 5


def test_error_stops_and_records(doc, sap, picks):
    from dockitchen.backends import BackendError
    from dockitchen.backends.fake import FakeBackend

    def boom(system, user, model):
        raise BackendError("model down")
    out = run("no_high_points", backend=FakeBackend(boom))
    assert out.stopped == "error" and "model down" in out.error
    rec = yaml.safe_load((doc_paths(D).recipe / "loops" / f"{out.loop_id}.yaml").read_text())
    assert rec["stopped"] == "error" and get_current(D) == "s001"


def test_target_met_at_start(doc, sap, picks):
    sap["start"] = 0.2
    out = run("ai_score<0.3")
    assert out.stopped == "target" and out.rounds == [] and out.before == 0.2
    assert get_current(D) == "s001" == out.best and out.calls == 0 and picks["n"] == 0


def test_no_high_points_round(doc, picks):
    out = run("no_high_points", backend=fake(reviews={"writing-editor": '1. [low] "Setup" could be sharper.'}))
    assert out.stopped == "target" and len(out.rounds) == 1
    assert out.rounds[0]["value"] == 0 and out.rounds[0]["apply"] is None
    assert picks["n"] == 0 and not any(s.action == "apply-review" for s in list_steps(D))
    assert get_current(D) == "s001" == out.best


def test_no_high_points_closing_check(doc, picks):
    out = run("no_high_points", rounds=2)
    assert out.stopped == "rounds" and len(out.rounds) == 2
    assert all(r["value"] == 1 and "measure" not in r for r in out.rounds)
    rec = yaml.safe_load((doc_paths(D).recipe / "loops" / f"{out.loop_id}.yaml").read_text())
    assert rec["check"]["value"] == 1 and steps_by_id()[rec["check"]["review"]].after == out.rounds[-1]["apply"]
    assert out.calls == 2 * (3 + 1 + 1) + 3 and get_current(D) == out.best == out.rounds[-1]["apply"]


def test_record_and_report(doc, sap, picks):
    out = run("ai_score<0.6")
    rec = yaml.safe_load((doc_paths(D).recipe / "loops" / f"{out.loop_id}.yaml").read_text())
    assert out.loop_id == "l001"
    for k in ("id", "kind", "start", "until", "max_rounds", "panel", "before", "rounds", "stopped", "best", "calls"):
        assert k in rec, k
    assert rec["kind"] == "loop" and rec["id"] == "l001" and rec["until"] == "ai_score<0.6"
    assert set(rec["rounds"][0]) >= {"round", "review", "apply", "value", "words_changed", "measure"}
    report = (doc_paths(D).root / "loops" / "l001.md").read_text()
    assert "0.9 → 0.5" in report and "Stopped: target" in report
    assert run("ai_score<0.6").loop_id == "l002"


def test_sapling_replay_no_second_call(doc, sap, picks, monkeypatch):
    from dockitchen.engine.runner import run_step
    out = run("ai_score<0.1", rounds=1)

    def fail(*a, **k):
        raise AssertionError("Sapling called on replay")
    monkeypatch.setattr(sapling, "_post", fail)
    res = run_step(D, out.rounds[0]["review"], fake(), fresh=True)
    assert res.stop is None and sapling.score_of(res.run_dir) == 0.9


@pytest.mark.parametrize("case", ["target-at-start", "no-picks", "no-high-points", "error"])
def test_current_unchanged_when_no_version_made(doc, sap, picks, case):
    """A loop from a step that is not current, which makes no new version, leaves current where it was."""
    from dockitchen.backends import BackendError
    from dockitchen.backends.fake import FakeBackend
    from dockitchen.engine import rounds
    other, _ = rounds.review_step(D, "s001", REVIEWERS, fake(), "Another branch.", {})
    assert get_current(D) == other.id
    backend = fake()
    if case == "target-at-start":
        sap["start"] = 0.2
        until = "ai_score<0.3"
    elif case == "no-picks":
        picks["empty"] = True
        until = "ai_score<0.1"
    elif case == "no-high-points":
        backend = fake(reviews={"writing-editor": '1. [low] "Setup" could be sharper.'})
        until = "no_high_points"
    else:
        def boom(system, user, model):
            raise BackendError("model down")
        backend, until = FakeBackend(boom), "no_high_points"
    out = run(until, backend=backend)
    assert get_current(D) == other.id and out.best == "s001"
