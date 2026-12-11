"""The loop engine (engine/loops.py): the `until` target forms."""
import pytest

from dockitchen.engine import loops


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
