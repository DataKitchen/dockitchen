"""The judge step: its call count and how a verdict line reads (engine/runner.py `_side`)."""
from pathlib import Path

from dockitchen.engine.replay import model_calls
from dockitchen.engine.steps import Step


def test_judge_counts_two_calls():
    assert model_calls(Step(id="s9", after="s8", action="judge", path=Path("x"))) == 2


def test_winner_a_tie_is_a_tie():
    from dockitchen.engine.runner import _side
    assert _side("a tie") == "tie" and _side("It is a tie.") == "tie"
    assert _side("Version A") == "A" and _side("Neither") is None
