"""The improve loop's candidate brief (engine/improve.py `_body`)."""
import re


def test_candidate_brief_caps_points_and_states_limits():
    from dockitchen.engine.improve import MAX_POINTS, _body
    from dockitchen.engine.reviews import Point
    pts = [Point("high", f"q{i}", f'"q{i}" is weak.', "r", i) for i in range(1, 9)]
    body = _body(pts, limits="Keep the whole post between 800 and 1250 words.")
    numbered = [l for l in body.splitlines() if re.match(r"\d+\. ", l)]
    assert len(numbered) == MAX_POINTS == 5
    assert body.index("between 800 and 1250 words") < body.index("1. [high]")
