"""One review round as functions: a review step, the meta-reviewer's apply step, and the high-point count.

cli._review_after_draft and cli._meta_and_apply call these and keep the printing and exit codes; loops and branches
call them too. Nothing here prints."""
from __future__ import annotations

from typing import Optional

from dockitchen.engine import store
from dockitchen.engine.reviews import parse_points
from dockitchen.engine.runner import DEFAULT_MODEL, RunResult
from dockitchen.engine.steps import Step, new_step_path, next_step_id, save_step, set_current, validate


class StepInvalid(ValueError):
    """A step the round built did not validate; `errors` holds the messages."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def _model(doc: str) -> str:
    from dockitchen.engine.cli import _state     # late: cli imports this module
    return str(_state(doc).get("default_model") or DEFAULT_MODEL)


def _run(doc: str, step_id: str, backend) -> RunResult:
    """run_step; a failure is re-raised as it is, with `step_id` set on it so callers can name the saved step."""
    from dockitchen.engine import cli     # late: cli imports this module; it runs through cli.run_step so tests can patch it there
    try:
        return cli.run_step(doc, step_id, backend)
    except Exception as e:
        e.step_id = step_id
        raise


def review_step(doc: str, after: str, panel: list[str], backend, body: str, extra: dict) -> tuple[Step, RunResult]:
    """Save a document review step after `after`, run it, and make it current. Raises StepInvalid if the step does
    not validate and whatever run_step raises when the run fails (the saved step stays; current does not move)."""
    step_id = next_step_id(doc)
    st = Step(id=step_id, after=after, action="review", scope="document", target=None, model=_model(doc),
              reviewers=list(panel), from_review=None, run=None, position=None, publisher=None, body=body,
              extra=dict(extra), reproducible=True, path=new_step_path(doc, step_id, "review"))
    errs = validate(st)
    if errs:
        raise StepInvalid(errs)
    save_step(st)
    res = _run(doc, step_id, backend)
    set_current(doc, step_id)
    return st, res


def meta_apply(doc: str, review: Step, backend, extra: dict,
               on_picks=None, persona: Optional[str] = None) -> Optional[tuple[Step, RunResult]]:
    """Run the meta-reviewer on `review`; if it picked points, save an apply-review step after it, make it current
    and run it. None when nothing was picked. `on_picks(picks, decision)` is called as soon as the picks are known
    (before the apply step is built), so a caller can report them. Errors from the meta-reviewer propagate as they
    are; StepInvalid and run errors come after on_picks. `persona` writes the apply step (a branch version's
    voice); without it, the document's writer."""
    from dockitchen import meta_review
    from dockitchen.engine.cli import writer_choice
    picks, decision = meta_review.pick(doc, review.id, backend=backend)
    if on_picks:
        on_picks(picks, decision)
    if not picks:
        return None
    step_id = next_step_id(doc)
    body = ("Points the meta-reviewer picked from " + review.id + " (writing/" + doc + "/meta/" + review.id
            + ".md):\n\n" + "\n".join(picks))
    st = Step(id=step_id, after=review.id, action="apply-review", scope="document", target=None, model=_model(doc),
              reviewers=[], from_review=review.id, run=None, position=None, publisher=None, body=body,
              extra=dict(extra), reproducible=True, path=new_step_path(doc, step_id, "apply-review-meta"))
    if persona:
        st.persona = persona
    else:
        st.persona, st.extra["voice_from"] = writer_choice(doc)
    errs = validate(st)
    if errs:
        raise StepInvalid(errs)
    save_step(st)
    set_current(doc, step_id)
    return st, _run(doc, step_id, backend)


def high_points(doc: str, review_id: str) -> int:
    """How many [high] points the review step's latest run holds, across all its reviewers."""
    run = store.latest_run(doc, review_id)
    if run is None:
        return 0
    n = 0
    for f in sorted((run / "reviews").glob("*.md")):
        n += sum(1 for p in parse_points(f.read_text(), f.stem) if p.severity == "high")
    return n
