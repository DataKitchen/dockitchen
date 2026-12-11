from dockitchen.engine import rounds
from dockitchen.engine.steps import get_current, list_steps
import pytest
from engine_helpers import REVIEWERS, fake

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)

D = "demo"


def test_review_step_makes_and_runs_a_review(doc):
    st, res = rounds.review_step(D, "s001", REVIEWERS, fake(), "Review it.", {"loop": "l001", "round": 1})
    assert st.action == "review" and st.after == "s001" and st.reviewers == REVIEWERS
    assert res.run_dir is not None and res.stop is None
    assert get_current(D) == st.id
    saved = st.path.read_text()
    assert "loop: l001" in saved and "round: 1" in saved
    assert len(list((res.run_dir / "reviews").glob("*.md"))) == len(REVIEWERS)


def test_meta_apply_returns_none_without_picks(doc, monkeypatch):
    from dockitchen import meta_review
    st, _ = rounds.review_step(D, "s001", REVIEWERS, fake(), "Review it.", {})
    monkeypatch.setattr(meta_review, "pick", lambda d, s, backend=None: ([], "decision.md"))
    seen = []
    before = len(list_steps(D))
    assert rounds.meta_apply(D, st, fake(), {}, on_picks=lambda p, d: seen.append((p, d))) is None
    assert seen == [([], "decision.md")]
    assert len(list_steps(D)) == before and get_current(D) == st.id


def test_meta_apply_makes_apply_step_with_extra(doc, monkeypatch):
    from dockitchen import meta_review
    st, _ = rounds.review_step(D, "s001", REVIEWERS, fake(), "Review it.", {})
    monkeypatch.setattr(meta_review, "pick", lambda d, s, backend=None: (['1. [high] "Setup" is thin.'], "d.md"))
    out = rounds.meta_apply(D, st, fake(), {"loop": "l001"})
    assert out is not None
    ap, res = out
    assert ap.action == "apply-review" and ap.from_review == st.id and get_current(D) == ap.id
    assert "loop: l001" in ap.path.read_text()


def test_high_points_counts_high_only(doc):
    st, res = rounds.review_step(D, "s001", REVIEWERS, fake(reviews={
        "skeptical-data-engineer": '1. [high] "A" is wrong.\n2. [high] "B" is wrong.',
        "data-leader-buyer": '1. [medium] "C" needs cost.',
        "writing-editor": "No changes needed."}), "Review it.", {})
    assert rounds.high_points(D, st.id) == 2
