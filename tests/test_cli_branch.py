"""`branch --then`: how the flag's value parses."""
from dockitchen.engine.cli import _parse_then


def test_parse_then():
    assert _parse_then(None) is None
    assert _parse_then("review") == "review"
    assert _parse_then("none") == "none"
    assert _parse_then("loop:ai_score<0.4") == {"action": "loop", "until": "ai_score<0.4"}
    assert _parse_then("loop:score>=30:blog-post:2") == {"action": "loop", "until": "score>=30:blog-post", "max_rounds": 2}
    assert _parse_then("loop:ai_score<0.4:2") == {"action": "loop", "until": "ai_score<0.4", "max_rounds": 2}
