"""The hero's place a failed or cancelled image.make job made is dropped only when nothing the job added on top of it
is kept: a finished image step stands on that place, and dropping the place would orphan it."""
from __future__ import annotations


from dockitchen import jobs


def run_drop(monkeypatch, added, present, finished, places, before=None):
    dropped = []
    monkeypatch.setattr(jobs, "step_ids", lambda root, doc: sorted(present))
    monkeypatch.setattr(jobs, "_run_finished", lambda root, doc, step: step in finished)
    monkeypatch.setattr(jobs, "_drop", lambda root, doc, step: dropped.append(step))
    out = jobs._drop_added(None, "alpha", {"added_steps": added, "steps_before_call": before}, set(places))
    assert out == dropped
    return out


def test_finished_image_step_keeps_its_placeholder(monkeypatch):
    # cancel after the image step finished, or a run that exits 1 after the step ran
    assert run_drop(monkeypatch, ["s002", "s003"], {"s001", "s002", "s003"}, {"s002", "s003"}, {"s002"}) == []


def test_unfinished_image_step_goes_with_its_placeholder(monkeypatch):
    assert run_drop(monkeypatch, ["s002", "s003"], {"s001", "s002", "s003"}, {"s002"}, {"s002"}) == ["s003", "s002"]


def test_a_failed_maker_before_any_step_still_drops_the_placeholder(monkeypatch):
    assert run_drop(monkeypatch, ["s002"], {"s001", "s002"}, {"s002"}, {"s002"}) == ["s002"]


def test_a_step_that_would_not_drop_keeps_the_placeholder(monkeypatch):
    dropped = []
    monkeypatch.setattr(jobs, "step_ids", lambda root, doc: ["s002", "s003"])
    monkeypatch.setattr(jobs, "_run_finished", lambda root, doc, step: step == "s002")
    monkeypatch.setattr(jobs, "_drop", lambda root, doc, step: dropped.append(step) or ("busy" if step == "s003" else None))
    monkeypatch.setattr(jobs.jsonout, "warn", lambda text: None)
    assert jobs._drop_added(None, "alpha", {"added_steps": ["s002", "s003"]}, {"s002"}) == []
