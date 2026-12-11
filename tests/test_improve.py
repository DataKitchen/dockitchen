import re

import pytest
import yaml

from dockitchen.backends import BackendError
from dockitchen.backends.fake import FakeBackend
from dockitchen.engine.config import doc_paths
from dockitchen.engine.improve import plan_improve, run_improve
from dockitchen.engine.runner import read_verdict
from dockitchen.engine.steps import get_current, list_steps
from dockitchen.engine.store import latest_document
from engine_helpers import DEFAULT_REVIEWS, REVIEWERS, fake

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)


def step(doc, sid):
    return next(s for s in list_steps(doc) if s.id == sid)


def cand(rnd, letter):
    return rnd["candidates"][letter]


def test_plan_ceiling_matches_formula(doc):
    p = plan_improve(doc, "s001", 3, 2)
    assert p.ceiling == 36 and p.rounds == 3 and p.candidates == 2
    assert p.reviewers == REVIEWERS and p.rubric == "blog-post"
    assert plan_improve(doc, "s001", 2, 3, reviewers=["writing-editor"]).ceiling == 2 * (1 + 1 + 12)


def test_plan_adds_health_reviewer_only_on_health_posts(doc):
    assert "commercial-health-reviewer" not in plan_improve(doc, "s001").reviewers
    (doc_paths(doc).recipe / "seed.md").write_text("# A post\n\nA Acme blog post for health.acme.io only (`audience: health`).\n")
    p = plan_improve(doc, "s001", 3, 2)
    assert p.reviewers == sorted(REVIEWERS + ["commercial-health-reviewer"]) and p.ceiling == 39


def test_plan_warns_without_locks(doc):
    w = plan_improve(doc, "s001").warnings
    assert any("no locks.yaml: facts are not protected" in x and "dockitchen locks seed" in x for x in w)
    (doc_paths(doc).recipe / "locks.yaml").write_text("must_keep: []\n")
    assert plan_improve(doc, "s001").warnings == []


def test_converges_when_reviewers_have_nothing_actionable(doc):
    be = fake(reviews={})
    res = run_improve(doc, "s001", be)
    assert res.stopped == "converged" and res.calls == 4 and len(be.calls) == 4
    assert res.incumbent == "s001" and res.runner_up == "s001"
    assert len(res.rounds) == 1 and res.rounds[0]["converged"] is True
    actions = [s.action for s in list_steps(doc)]
    assert actions == ["draft", "score", "review", "review", "review"]


def test_low_points_only_also_converge(doc):
    be = fake(reviews={"writing-editor": '1. [low] "Setup" could be sharper.'})
    assert run_improve(doc, "s001", be).stopped == "converged"


def test_winning_candidate_becomes_incumbent_and_loop_continues(doc):
    be = fake(winners=("FixA",))
    res = run_improve(doc, "s001", be, rounds=2)
    assert res.stopped == "rounds" and len(res.rounds) == 2
    r1, r2 = res.rounds
    a1, a2 = cand(r1, "A")["step"], cand(r2, "A")["step"]
    assert r1["winner"] == "A" and r1["kept"] == a1
    assert r2["incumbent"] == a1 and r2["winner"] == "A" and r2["kept"] == a2
    assert res.incumbent == a2
    assert res.runner_up == a1  # B never won, so the runner-up is the incumbent A beat last
    # round 2 reuses the score of round 1's kept winner instead of scoring it again
    assert r2["score"]["reused"] is True and r2["score"]["step"] == cand(r1, "A")["score"]["step"]
    assert not any(s.action == "score" and s.after == a1 and s.id != r2["score"]["step"]
                   for s in list_steps(doc))
    assert step(doc, a2).after == a1 and step(doc, cand(r2, "B")["step"]).after == a1
    assert latest_document(doc, a2).render(markers=False).count("FixA") == 2
    assert cand(r1, "B")["verdict"] == "incumbent"
    # round 1: 1 score + 3 reviews + 2 candidates + 2 judges x2 + 1 winner score = 11;
    # round 2 is the same less the reused incumbent score = 10
    assert [r["calls"] for r in res.rounds] == [11, 10]
    assert res.calls == 21 == len(be.calls)
    scorer_calls = [c for c in be.calls if c[0].startswith("# Scorer")]
    assert len(scorer_calls) == 3
    assert 0 < r1["words_changed"] < 1


def test_candidate_steps_carry_the_points_and_briefs(doc):
    res = run_improve(doc, "s001", fake(winners=("FixA",)), rounds=1, candidates=3)
    r = res.rounds[0]
    a, b, c = (step(doc, cand(r, x)["step"]) for x in "ABC")
    first_review = r["reviews"][0]["step"]
    for s in (a, b, c):
        assert s.action == "apply-review" and s.scope == "document" and s.after == "s001"
        assert s.from_review == first_review
        assert s.body.rstrip().endswith("Change only the paragraphs these points quote; "
                                         "every other paragraph must stay word for word.")
    assert '1. [high] "CSV arrived broken"' in a.body and '[medium] "CSV arrived broken"' in a.body
    assert "[low]" not in a.body
    assert "[medium]" not in b.body and "Also improve Hook: The opening is slow." in b.body
    assert "[medium]" not in c.body and "Make the fewest changes possible." in c.body
    g = step(doc, cand(r, "A")["guard"]["step"])
    j = step(doc, cand(r, "A")["judge"]["step"])
    assert g.action == "guard" and g.against == "s001" and g.after == a.id
    assert j.action == "judge" and j.against == "s001" and j.after == g.id
    assert j.extra == {"rubric": "blog-post"}
    assert step(doc, r["score"]["step"]).extra == {"rubric": "blog-post"}


def test_guard_failure_excludes_candidate(doc):
    be = fake(winners=("FixA", "FixB"), touch_p2=("A",))
    res = run_improve(doc, "s001", be, rounds=1)
    r = res.rounds[0]
    assert cand(r, "A")["guard"]["ok"] is False and "p2" in cand(r, "A")["guard"]["detail"]
    assert "judge" not in cand(r, "A")
    assert cand(r, "B")["guard"]["ok"] is True and cand(r, "B")["verdict"] == "candidate"
    assert r["winner"] == "B" and res.incumbent == cand(r, "B")["step"]
    # one judge (2 calls) and one winner score: 1 + 3 + 2 + 2 + 1
    assert res.calls == 9


def test_no_winner_two_rounds_stops(doc):
    be = fake(winners=())
    res = run_improve(doc, "s001", be, rounds=3)
    assert res.stopped == "no-winner" and len(res.rounds) == 2
    assert all(r["winner"] is None for r in res.rounds)
    assert res.incumbent == "s001" and res.runner_up == "s001"
    assert res.rounds[1]["incumbent"] == "s001"


def test_small_change_stops(doc):
    be = fake(winners=("FixA",))
    res = run_improve(doc, "s001", be, rounds=3, min_change=0.5)
    assert res.stopped == "small-change" and len(res.rounds) == 1
    assert res.incumbent == cand(res.rounds[0], "A")["step"]  # the winner is still kept
    assert res.rounds[0]["words_changed"] < 0.5


def test_ceiling_stops_before_exceeding(doc):
    be = fake(winners=("FixA",))
    res = run_improve(doc, "s001", be, rounds=3, ceiling=9)
    # score 1 + reviews 3 + candidates 2 + judge A 2 = 8; judge B (2 more) would make 10
    assert res.stopped == "ceiling" and res.calls == 8 == len(be.calls)
    r = res.rounds[0]
    assert "judge" in cand(r, "A") and "judge" not in cand(r, "B")
    assert not any(s.action == "judge" and s.after == cand(r, "B")["guard"]["step"]
                   for s in list_steps(doc))
    assert r["winner"] == "A" and r["ceiling"] is True
    lid = res.loop_id
    rec = yaml.safe_load((doc_paths(doc).recipe / "loops" / f"{lid}.yaml").read_text())
    assert rec["stopped"] == "ceiling" and rec["calls"] == 8 and rec["params"]["ceiling"] == 9
    md = (doc_paths(doc).root / "loops" / f"{lid}.md").read_text()
    assert "ceiling" in md and "Shortlist" in md


def test_tied_winners_broken_by_score_then_letter(doc):
    # both win; B scores higher, so B is kept
    res = run_improve(doc, "s001", fake(winners=("FixA", "FixB"), bonus={"FixB": 1}), rounds=1)
    r = res.rounds[0]
    assert cand(r, "A")["verdict"] == cand(r, "B")["verdict"] == "candidate"
    assert cand(r, "B")["score"]["total"] == cand(r, "A")["score"]["total"] + 1
    assert r["winner"] == "B" and res.runner_up == cand(r, "A")["step"]
    # both make the same edit: both are judged on their own, equal scores, A wins by letter
    same = "The same fix landed in both."
    res2 = run_improve(doc, "s001", fake(edits={"A": same, "B": same}, winners=("same fix",)),
                       rounds=1)
    r2 = res2.rounds[0]
    va = read_verdict(doc, cand(r2, "A")["judge"]["step"])
    vb = read_verdict(doc, cand(r2, "B")["judge"]["step"])
    assert va["candidate_wins"] is True and vb["candidate_wins"] is True
    assert cand(r2, "A")["score"]["total"] == cand(r2, "B")["score"]["total"]
    assert r2["winner"] == "A" and res2.incumbent == cand(r2, "A")["step"]
    assert res2.loop_id == "l002"


def test_every_judge_failing_is_an_error_not_no_winner(doc):
    # ruling (final review): when every judge in a round stops, the loop stops "error"
    # (it used to count each as an incumbent win and carry on to "no-winner").
    be = fake(judge_fails=True)
    res = run_improve(doc, "s001", be, rounds=3)
    assert res.stopped == "error" and len(res.rounds) == 1
    r = res.rounds[0]
    for letter in "AB":
        c = cand(r, letter)
        assert c["verdict"] == "incumbent" and c["judge"]["stop"] == "output-error"
    assert res.error.startswith("every judge stopped:") and "output-error" in res.error
    assert res.incumbent == "s001"
    md = (doc_paths(doc).root / "loops" / f"{res.loop_id}.md").read_text()
    assert "Stopped: error" in md


def test_one_failed_judge_counts_as_incumbent_win(doc):
    base = fake(winners=("FixB",))

    def answer(system, user, model):
        if system.startswith("# Judge") and "FixA" in user:
            return "Both are good."
        return base._responses(system, user, model)

    res = run_improve(doc, "s001", FakeBackend(answer), rounds=1)
    r = res.rounds[0]
    assert cand(r, "A")["judge"]["stop"] == "output-error" and cand(r, "A")["verdict"] == "incumbent"
    assert r["winner"] == "B" and res.stopped == "rounds"


def test_every_candidate_failing_is_an_error(doc):
    base = fake()

    def answer(system, user, model):
        if "The points the author picked" in user:
            return "I could not do it."
        return base._responses(system, user, model)

    res = run_improve(doc, "s001", FakeBackend(answer), rounds=3)
    assert res.stopped == "error" and len(res.rounds) == 1
    assert res.error.startswith("every candidate stopped:")
    assert not any(s.action in ("guard", "judge") for s in list_steps(doc))


def test_judge_winner_markdown_shapes_parse_in_the_loop(doc):
    base = fake(winners=("FixA",))

    def answer(system, user, model):
        out = base._responses(system, user, model)
        if system.startswith("# Judge"):
            return out.replace("Winner: A", "**Winner:** Version A.").replace(
                "Winner: B", "## Winner: B").replace("Winner: tie", "**Winner**: tie")
        return out

    res = run_improve(doc, "s001", FakeBackend(answer), rounds=1)
    assert res.rounds[0]["winner"] == "A" and res.stopped == "rounds"


def test_prose_review_is_a_reviewer_error_not_convergence(doc):
    prose = "This reads well overall, though the middle drags a little."
    res = run_improve(doc, "s001", fake(reviews={n: prose for n in REVIEWERS}), rounds=3)
    assert res.stopped == "error" and res.error.startswith("no reviewer completed:")
    assert "no-points" in res.error
    r = res.rounds[0]
    assert "converged" not in r
    assert all(e["stop"] == "no-points" and "note" in e for e in r["reviews"])
    md = (doc_paths(doc).root / "loops" / f"{res.loop_id}.md").read_text()
    assert "converged" not in md and "Stopped: error" in md


def test_prose_review_from_one_reviewer_is_a_stopped_reviewer(doc):
    reviews = dict(DEFAULT_REVIEWS, **{"writing-editor": "Nice piece."})
    res = run_improve(doc, "s001", fake(reviews=reviews, winners=("FixA",)), rounds=1)
    r = res.rounds[0]
    stopped = [e["reviewer"] for e in r["reviews"] if e["stop"]]
    assert stopped == ["writing-editor"] and r["winner"] == "A"


def test_bulleted_bold_review_points_drive_the_loop(doc):
    reviews = {"skeptical-data-engineer":
               '- **[high]** "CSV arrived broken" never says when it was caught.',
               "data-leader-buyer": '**1.** **[medium]** "CSV arrived broken" needs a cost.'}
    res = run_improve(doc, "s001", fake(reviews=reviews, winners=("FixA",)), rounds=1)
    r = res.rounds[0]
    assert r["actionable"] == 2 and r["winner"] == "A"
    a = step(doc, cand(r, "A")["step"])
    assert '1. [high] "CSV arrived broken"' in a.body


def test_keyboard_interrupt_writes_record_and_report_then_reraises(doc):
    base = fake(winners=("FixA",))

    def answer(system, user, model):
        if system.startswith("# Judge"):
            raise KeyboardInterrupt
        return base._responses(system, user, model)

    with pytest.raises(KeyboardInterrupt) as ei:
        run_improve(doc, "s001", FakeBackend(answer), rounds=2)
    assert ei.value.loop_id == "l001"
    rec = yaml.safe_load((doc_paths(doc).recipe / "loops" / "l001.yaml").read_text())
    assert rec["stopped"] == "interrupted" and "KeyboardInterrupt" in rec["error"]
    assert rec["rounds"][0]["interrupted"] is True and rec["rounds"][0]["calls"] == 6
    md = (doc_paths(doc).root / "loops" / "l001.md").read_text()
    assert "Stopped: interrupted" in md and "## Shortlist" in md


def test_plan_names_models_and_warns_when_they_match(doc):
    p = plan_improve(doc, "s001")
    assert (p.writer_model, p.judge_model) == ("claude-sonnet-5-5", "claude-opus-5-5")
    assert not any("same model" in w for w in p.warnings)
    doc_paths(doc).state_file.write_text("default_model: m1\n")  # judge falls back to m1
    p = plan_improve(doc, "s001")
    assert p.writer_model == p.judge_model == "m1"
    assert "judge and writer use the same model; independence is reduced" in p.warnings


def test_failed_winner_score_leaves_it_unranked(doc):
    base = fake(winners=("FixA", "FixB"))

    def answer(system, user, model):
        if system.startswith("# Scorer") and "FixA" in user:
            return "Looks great."
        return base._responses(system, user, model)

    res = run_improve(doc, "s001", FakeBackend(answer), rounds=1)
    r = res.rounds[0]
    assert cand(r, "A")["score"]["stop"] == "output-error"
    assert r["winner"] == "B"


def test_review_stop_counts_as_no_points(doc):
    base = fake(reviews={"writing-editor": "x"})

    def answer(system, user, model):
        if system.startswith("# Reviewer: writing editor"):
            return "no tags here"
        return base._responses(system, user, model)

    res = run_improve(doc, "s001", FakeBackend(answer), rounds=1)
    r = res.rounds[0]
    stopped = [x for x in r["reviews"] if x["stop"]]
    assert [x["reviewer"] for x in stopped] == ["writing-editor"]
    assert res.stopped == "converged"


def test_loop_record_and_report_written(doc):
    res = run_improve(doc, "s001", fake(winners=("FixA",)), rounds=2)
    assert res.loop_id == "l001"
    rec = yaml.safe_load((doc_paths(doc).recipe / "loops" / "l001.yaml").read_text())
    assert rec["start"] == "s001" and rec["doc"] == doc
    assert rec["params"] == {"rounds": 2, "candidates": 2, "rubric": "blog-post",
                             "reviewers": REVIEWERS, "min_change": 0.02, "ceiling": 24}
    assert rec["stopped"] == "rounds" and rec["incumbent"] == res.incumbent
    assert len(rec["rounds"]) == 2
    r1 = rec["rounds"][0]
    assert r1["score"]["total"] == 20 and len(r1["reviews"]) == 3
    assert r1["candidates"]["A"]["guard"]["ok"] is True
    assert r1["candidates"]["A"]["verdict"] == "candidate"
    assert r1["candidates"]["A"]["score"]["total"] == 20
    assert r1["words_changed"] > 0
    md = (doc_paths(doc).root / "loops" / "l001.md").read_text()
    rows = [ln for ln in md.splitlines() if re.match(r"^\| \d+ \|", ln)]
    assert len(rows) == 2
    assert "## Shortlist" in md and res.incumbent in md and res.runner_up in md


def test_loop_leaves_current_unchanged_and_never_publishes(doc):
    before = get_current(doc)
    res = run_improve(doc, "s001", fake(winners=("FixA",)), rounds=2)
    assert get_current(doc) == before == "s001"
    assert res.incumbent != "s001"
    assert not any(s.action == "publish" for s in list_steps(doc))


def test_every_reviewer_failing_is_an_error_not_convergence(doc):
    def answer(system, user, model):
        raise BackendError("expired key")

    res = run_improve(doc, "s001", FakeBackend(answer), rounds=3)
    assert res.stopped == "error" and len(res.rounds) == 1
    assert res.error.startswith("no reviewer completed:") and "expired key" in res.error
    assert "converged" not in res.rounds[0]
    assert not any(s.action == "apply-review" for s in list_steps(doc))
    md = (doc_paths(doc).root / "loops" / f"{res.loop_id}.md").read_text()
    assert "converged" not in md and "Stopped: error" in md and "expired key" in md
    assert "writing-editor stopped" in md


def test_stopped_reviewer_is_shown_in_the_report_row(doc):
    base = fake(winners=("FixA",))

    def answer(system, user, model):
        if system.startswith("# Reviewer: writing editor"):
            raise BackendError("timeout")
        return base._responses(system, user, model)

    res = run_improve(doc, "s001", FakeBackend(answer), rounds=1)
    assert res.stopped == "rounds" and res.rounds[0]["winner"] == "A"
    md = (doc_paths(doc).root / "loops" / f"{res.loop_id}.md").read_text()
    assert "| 2 (writing-editor stopped) |" in md


def test_exception_still_writes_record_and_report(doc):
    base = fake(winners=("FixA",))

    def answer(system, user, model):
        if system.startswith("# Judge"):
            raise ValueError("judge exploded")
        return base._responses(system, user, model)

    with pytest.raises(ValueError, match="judge exploded"):
        run_improve(doc, "s001", FakeBackend(answer), rounds=2)
    rec = yaml.safe_load((doc_paths(doc).recipe / "loops" / "l001.yaml").read_text())
    assert rec["stopped"] == "error" and "judge exploded" in rec["error"]
    assert rec["rounds"][0]["calls"] == 6  # score + 3 reviews + 2 candidates
    md = (doc_paths(doc).root / "loops" / "l001.md").read_text()
    assert "Stopped: error" in md and "judge exploded" in md and "## Shortlist" in md
    assert run_improve(doc, "s001", fake(reviews={})).loop_id == "l002"


def test_candidate_b_never_duplicates_a(doc):
    base = fake(reviews={"data-leader-buyer": '1. [medium] "CSV arrived broken" needs a cost.'})

    def answer(system, user, model):
        if system.startswith("# Scorer"):
            return "no scores"
        return base._responses(system, user, model)

    res = run_improve(doc, "s001", FakeBackend(answer), rounds=1)
    r = res.rounds[0]
    assert r["score"]["stop"] == "output-error"
    a, b = (step(doc, cand(r, x)["step"]) for x in "AB")
    assert a.body != b.body and "Make the fewest changes possible." in b.body
    assert '[medium] "CSV arrived broken"' in b.body


def test_candidate_brief_caps_points_and_states_limits():
    from dockitchen.engine.improve import MAX_POINTS, _body
    from dockitchen.engine.reviews import Point
    pts = [Point("high", f"q{i}", f'"q{i}" is weak.', "r", i) for i in range(1, 9)]
    body = _body(pts, limits="Keep the whole post between 800 and 1250 words.")
    numbered = [l for l in body.splitlines() if re.match(r"\d+\. ", l)]
    assert len(numbered) == MAX_POINTS == 5
    assert body.index("between 800 and 1250 words") < body.index("1. [high]")


def test_limits_read_word_range_and_facts_from_locks(doc):
    from dockitchen.engine.improve import _limits
    (doc_paths(doc).recipe / "locks.yaml").write_text(
        yaml.safe_dump({"words": [800, 1250], "facts": ["December 9, 2021"]}))
    text = _limits(doc)
    assert "between 800 and 1250 words" in text and "December 9, 2021" in text
