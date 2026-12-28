"""Replay: rerun a step and everything below it, in graph order.

A step that stops skips its whole subtree; sibling branches keep running. The
open stops come back as a list, and Claude Code records the user's decision on each
with retarget / keep_edit / drop_step / edit_to_revise, then replays again.

Which planner the CLI uses:
- `replay <step>` (an explicit replay) uses plan_replay: the step and every
  descendant, stale or not.
- After the stops are resolved, Claude Code runs `replay <step> --stale-only`,
  which uses plan_stale: the same steps, keeping only the stale ones.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional


from dockitchen.engine.config import doc_paths
from dockitchen.engine.graph import SEED, Graph
from dockitchen.engine.runner import WRITING, Stop, _is_image_making, edit_base, plugin_answers, run_step, step_inputs
from dockitchen.engine.steps import NO_REPLAY, Step, delete_step, get_current, list_steps, save_step, set_current
from dockitchen.engine.store import latest_document, latest_run, stale_steps
from dockitchen.engine import memo


@dataclass
class ReplayPlan:
    steps: list[str]
    model_calls: int            # with attribution_calls in it
    attribution_calls: int = 0  # paid attribution (0.6.2): at most one matching call per writing step after it runs


def _graph(doc: str) -> Graph:
    return Graph.from_steps(list_steps(doc))


def _load(doc: str, step_id: str) -> Step:
    for s in list_steps(doc):
        if s.id == step_id:
            return s
    raise KeyError(f"no step {step_id} in {doc}")


def model_calls(step: Step) -> int:
    """Model calls one run of this step makes (image-backend calls are not model calls). A plugin step: the calls its
    latest run recorded (0 before it ran)."""
    if step.action in ("edit", "revert", "python", "publish", "guard", "human-review") or _is_image_making(step):
        return 0
    if step.action == "score":
        return 1
    if step.action == "judge":
        return 2
    if step.action == "review":
        from dockitchen.engine.personas import engine_of
        doc = _doc_of(step)          # a pack reviewer: the document's snapshot first, never the installed pack alone
        return sum(1 for r in step.reviewers if not engine_of(r, doc))   # an engine reviewer (Sapling) is no model call
    if step.action in WRITING:
        return 1
    if step.action == "plugin":
        return len(plugin_answers(run)) if (run := _recorded_run(step)) is not None else 0
    return 0


def _doc_of(step: Step) -> Optional[str]:
    """The document a step loaded from its file belongs to (writing/<doc>/recipe/steps/<file>), else None."""
    if step.path is None:
        return None
    return Path(step.path).resolve().parent.parent.parent.name


def _recorded_run(step: Step):
    """The latest run of a step loaded from its file (recipe/steps/ of a document), or None. A plugin step's model
    calls are known only from what its last run recorded."""
    if step.path is None or not step.id:
        return None
    root = Path(step.path).resolve().parent.parent.parent
    latest = root / "build" / step.id / "latest"
    if not latest.is_file():
        return None
    run = root / "build" / step.id / "runs" / latest.read_text().strip()
    return run if run.is_dir() else None


def _plan(graph: Graph, ids: list[str], doc: Optional[str] = None) -> ReplayPlan:
    steps = [i for i in ids if graph.steps[i].action not in NO_REPLAY]
    matching = attribution_calls(doc, [graph.steps[i] for i in steps]) if doc else 0
    return ReplayPlan(steps, sum(model_calls(graph.steps[i]) for i in steps) + matching, matching)


def attribution_calls(doc: str, steps: list[Step]) -> int:
    """The paid attribution calls (attribution.py) after these steps run: one per writing step that gets matching."""
    from dockitchen import attribution
    if not attribution.enabled():
        return 0
    return sum(attribution.calls(doc, s) for s in steps)


def _subtree(graph: Graph, from_step: str) -> list[str]:
    if from_step == SEED:
        return graph.order()
    if from_step not in graph.steps:
        raise KeyError(f"no step {from_step}")
    return [from_step] + graph.descendants(from_step)


def plan_replay(doc: str, from_step: str) -> ReplayPlan:
    """The step plus every descendant in graph order (all steps for `seed`); publish excluded."""
    g = _graph(doc)
    return _plan(g, _subtree(g, from_step), doc)


def plan_stale(doc: str, from_step: str) -> ReplayPlan:
    """plan_replay, keeping only the steps that are stale now."""
    g = _graph(doc)
    current = {i: step_inputs(doc, i) for i in g.order() if g.steps[i].action not in NO_REPLAY}
    stale = stale_steps(doc, g, current)
    return _plan(g, [i for i in _subtree(g, from_step) if i in stale], doc)


def _recorded_inputs(doc: str, step_id: str) -> Optional[dict]:
    run = latest_run(doc, step_id)
    if run is None or not (run / "inputs.yaml").exists():
        return None
    return memo.safe_load((run / "inputs.yaml").read_text()) or {}


def _review_changed(doc: str, step: Step) -> Optional[Stop]:
    """A notice when the from_review's reviews differ from those the last apply-review run used."""
    if step.action != "apply-review" or not step.from_review:
        return None
    prev = _recorded_inputs(doc, step.id)
    if prev is None:
        return None
    key = f"reviews:{step.from_review}"
    now = step_inputs(doc, step.id).get(key)
    if prev.get(key) == now:
        return None
    rr = latest_run(doc, step.from_review)
    where = (rr / "reviews").relative_to(doc_paths(doc).root).as_posix() if rr else "(none)"
    return Stop(step.id, "review-changed",
                f"the reviews of {step.from_review} changed since the points in {step.id} were "
                f"picked; the picked points were applied again. New reviews: {where}")


def execute_replay(doc: str, plan: ReplayPlan, backend) -> list[Stop]:
    """Run the plan in order. A stopped step skips its descendants; other branches go on.

    A review-changed notice is returned with the stops but does not block anything.
    """
    g = _graph(doc)
    skipped: set[str] = set()
    stops: list[Stop] = []
    for sid in plan.steps:
        if sid not in g.steps:
            continue
        if g.parent(sid) in skipped:
            skipped.add(sid)
            continue
        notice = _review_changed(doc, g.steps[sid])
        try:
            res = run_step(doc, sid, backend)
        except Exception as e:  # one broken step must not abort the other branches
            stops.append(Stop(sid, "error", f"{type(e).__name__}: {e}"))
            skipped.add(sid)
            continue
        if res.stop is not None:
            stops.append(res.stop)
            skipped.add(sid)
            continue
        if notice is not None:
            stops.append(notice)
    return stops


# -- stop decisions: each rewrites the step file; build/ is never touched ------

def retarget(doc: str, step_id: str, new_target: str) -> None:
    """Re-point a step whose target is gone at another element or section."""
    st = _load(doc, step_id)
    if st.scope == "paragraphs":
        raise ValueError(f"{step_id} is a batch edit of {st.target}: it cannot be re-pointed at one target; keep it "
                         f"(keep-edit), drop it, or add a new edit")
    st.target = new_target
    save_step(st)


def keep_edit(doc: str, step_id: str, drop_missing: bool = False) -> list[str]:
    """Keep a hand edit: re-pin `base` to the target as its parent produces it now. `drop_missing` (a batch edit only,
    0.7.1): the entries whose target is gone from the parent's document are dropped, named in the step's `dropped:`,
    and the rest re-pinned. The targets dropped come back (none without `drop_missing`)."""
    st = _load(doc, step_id)
    if drop_missing and st.scope != "paragraphs":
        raise ValueError(f"{step_id} is not a batch edit: --drop-missing is for a batch edit (scope paragraphs)")
    parent = latest_document(doc, st.after)
    if parent is None:
        raise RuntimeError(f"parent {st.after} has not run")
    dropped: list[str] = []
    if st.scope == "paragraphs":        # a batch edit (0.7): every entry re-pinned, then the step's own base
        from dockitchen.engine import edits
        items = edits.entries(st.body)
        known = set(parent.ids())
        gone = [e["target"] for e in items if edits.element_key(e["target"]) not in known]
        if gone and len(gone) == len(items):
            raise ValueError(f"{step_id} is a batch edit and every one of its targets ({', '.join(gone)}) is gone "
                             f"from the document of {st.after}: turn the step into a revise (edit-to-revise), or drop "
                             f"the step")
        if gone and not drop_missing:
            raise ValueError(f"{step_id} is a batch edit and {', '.join(gone)} {'is' if len(gone) == 1 else 'are'} "
                             f"gone from the document of {st.after}, so there is nothing to keep "
                             f"{'it' if len(gone) == 1 else 'them'} on: keep the other entries without "
                             f"{'it' if len(gone) == 1 else 'them'} (keep-edit --drop-missing), turn the step into a "
                             f"revise (edit-to-revise), or drop the step")
        if gone:
            items = [e for e in items if e["target"] not in gone]
            dropped = gone
            st.extra["dropped"] = [*(st.extra.get("dropped") or []), *gone]
            st.target = ",".join(e["target"] for e in items)
        for e in items:
            e["base"] = edit_base(parent, e.get("scope") or edits.scope_of(e["target"]), e["target"])
        st.body, st.base = edits.dump(items), edits.batch_base(items)
    else:
        st.base = edit_base(parent, st.scope, st.target)
    save_step(st)
    return dropped


def drop_step(doc: str, step_id: str) -> None:
    """Delete the step file; its children move up to its parent. Runs in build/ are kept. Every head that holds
    the step loses it (a head on it moves to its parent), so no head is left on a deleted step."""
    from dockitchen.engine import branches     # late: branches imports the runner, which imports this module's imports
    st = _load(doc, step_id)
    branches.drop_from_heads(doc, step_id)
    for child in list_steps(doc):
        if child.after == step_id:
            child.after = st.after
            save_step(child)
    delete_step(doc, step_id)
    branches.repair_heads(doc)
    from dockitchen.engine import heads
    if heads.main(doc) == step_id:      # the shared version was dropped: it moves up, for everyone
        heads.set_main(doc, st.after)
    if get_current(doc) == step_id:
        set_current(doc, st.after)


def edit_to_revise(doc: str, step_id: str, comments: str) -> None:
    """Turn a hand edit into a revise step whose body is the user's comments."""
    st = _load(doc, step_id)
    st.action = "revise"
    st.body = comments if comments.endswith("\n") else comments + "\n"
    st.base = None
    if st.scope == "paragraphs":        # a batch edit becomes a revise of the whole document
        st.scope, st.target = "document", None
    save_step(st)
