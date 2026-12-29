"""Branches: two to four named versions made from one step, each with its own head, and an optional pick.

Each version is a `revise` step with `after: <start>` and the version's instruction, written in the version's voice
(else the document's writer). Then each version runs the branch's `then`, one version after another:
- `{action: review}` (the default): one review round, the version's panel then the meta-reviewer and its apply step;
- `{action: loop, until, max_rounds}`: a loop (engine.loops) from the version step with the version's panel;
- `{action: none}` (or `then: none`): nothing more.

A version's panel is its own, else the document's; a version whose destination is for a workspace audience gets
that audience's reviewers (dockitchen.audiences). Every step a branch makes carries `extra: {branch: <start>, version: <name>}`.

Heads live in heads.yaml (engine/heads.py, beside the shared `main`) under `heads: {<name>: {step, label, destination,
slug, trail[, picked]}}`. `picked` is there only after a pick (`pick_head`: true on the picked version, false on the
others of its branch; the pick also moves `main` to it). `trail` is the head's
chain of steps from the version step down to the head, so `repair_heads` can move a head to its nearest surviving
ancestor after a prune. The heads invariant: a head is on the newest step of its version that has run, never a side
step, never a deleted step. So `runner.run_step` calls `advance_heads` on a step's first good run (saving or
re-saving a step moves nothing), a loop pins the heads it moved to the version it ended on (loops._finish), and a
drop takes the dropped step out of every head (`drop_from_heads`). A side step (judge, score, publish, a Sapling-only
review) is looked through: the step after a version's publish step still moves that version's head.

After the branch `current` is the first version's last step; `pick: judge` runs a knockout of pairwise `judge`
steps (N-1 judges, 2 model calls each), makes the winner current and records the pick; `pick: human` runs nothing
(the canvas or `checkout <head>` decides, and records it). Nothing here prints and nothing touches git.

A branch that stopped is finished by running it again with `resume` (2026-12-10). What is left to do is read from the
branch's own steps and loop records, never from where a head sits: a version is finished when its review round has
its apply step run (or the meta-reviewer picked nothing), or when its loop's record ended by the loop's own rules. A
step that is there is reused (run now if it never ran), the calls of the steps that already ran count against the
ceiling, and a resume that stops again leaves each head on a step holding text, never on a review.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Optional

from dockitchen.engine import heads as headfile
from dockitchen.engine import rounds
from dockitchen.engine.config import doc_paths
from dockitchen.engine.runner import RunResult, read_verdict
from dockitchen.engine.ids import STEP_RE
from dockitchen.engine.steps import (Step, get_current, list_steps, new_step_path, next_step_id, save_step, set_current,
                          validate)
from dockitchen.engine.store import latest_document, latest_run
from dockitchen.engine import memo

MIN_VERSIONS, MAX_VERSIONS = 2, 4
NAME_RE = re.compile(r"^[a-z0-9-]+\Z")      # \Z: `$` would let a trailing newline in
MAX_NAME = 24       # a version name is a short handle (its slug is <doc>-<name>); the label can be long (2026-12-10)
STEP_LIKE = re.compile(rf"^({STEP_RE}|seed)$")      # a version name must not read as a step id (checkout takes both)
PICKS = (None, "human", "judge")
LEGACY_PICKS = {"chris": "human"}      # the first name of `human`: read forever, never written (old recipes)
JUDGE_RUBRIC = "blog-post"
JUDGE_CALLS = 2
REVIEW_BODY = "Review this version (branch from {start}, version {name})."
JUDGE_BODY = "Which version is better: {cand} or {inc}? (branch from {start})\n"


@dataclass
class Version:
    name: str
    label: str
    body: str
    voice: Optional[str] = None
    panel: Optional[list[str]] = None
    destination: Optional[str] = None
    body_from: Optional[str] = None     # `pack:<name>`: the body is a pack template's text (marked in the prompt)


@dataclass
class BranchPlan:
    start: str
    versions: list[Version]
    then: Optional[dict]
    pick: Optional[str]
    ceiling: int
    slugs: dict = field(default_factory=dict)      # version name -> its slug (the first takes the doc's, if free)
    attribution_calls: int = 0      # paid attribution (0.6.2): matching calls after the branch, beside its ceiling

    @property
    def total(self) -> int:
        """The most model calls the branch makes: its ceiling and the matching calls after it."""
        return self.ceiling + self.attribution_calls


# ---- heads ---------------------------------------------------------------------------------------------------

def heads(doc: str) -> dict:
    return headfile.heads(doc)


def head_step(doc: str, name: str) -> str:
    h = heads(doc).get(name)
    if not h:
        raise ValueError(f"no head {name!r} in {doc}")
    return str(h["step"])


def pin_head(doc: str, name: str, step: str) -> None:
    """Move head `name` to `step` (its trail rebuilt from the version step down to `step`): a template's steps after a
    branch end each version's head on its last step, also when a loop ended on an earlier, better step."""
    hs = heads(doc)
    h = hs.get(name)
    if not h:
        raise ValueError(f"no head {name!r} in {doc}")
    root = str((h.get("trail") or [h["step"]])[0])
    chain = _chain(doc, root, step)
    if chain[-1] != step:
        raise ValueError(f"cannot pin head {name!r} to {step}: it is not {root} or a step after it")
    hs[name] = {**h, "step": step, "trail": chain}
    _write_heads(doc, hs)


def _write_heads(doc: str, hs: dict) -> None:
    headfile.set_heads(doc, hs)       # `main` stays as it is


def advance_heads(doc: str, step: Step) -> None:
    """A step that ran (for the first time) after a head's step moves that head (and extends its trail). Side steps (judge, score, a
    Sapling-only review, a publish) never do, and they are looked through: a step that hangs off a version's publish
    step (`add` makes a new publish step current) still continues that version, so the head on the text step above
    the publish moves to it. A branch's version step (its
    `extra.version` set, `after` the branch point) moves no head: a head at the branch point stays there."""
    if step.extra.get("version") and step.after == str(step.extra.get("branch")):
        return
    if _side_step(step):
        return
    by = {s.id: s for s in list_steps(doc)}
    at, seen = step.after, set()
    while at in by and _side_step(by[at]) and at not in seen:     # the nearest step above that holds text
        seen.add(at)
        at = by[at].after
    hs = heads(doc)
    moved = False
    for h in hs.values():
        if str(h.get("step")) == at and step.id != at:
            h["step"] = step.id
            h["trail"] = list(h.get("trail") or []) + [step.id]
            moved = True
    if moved:
        _write_heads(doc, hs)


def version_of(doc: str, step_id: str, steps: Optional[dict] = None, hs: Optional[dict] = None) -> Optional[str]:
    """The named version a step belongs to: the nearest step at or above it that a branch made (extra.version) or
    that is on a head's trail (so a version whose first step was dropped is still that version). One rule for the
    delete lock, a publish step's head and slug, and a publish request's head. `steps`: {id: Step}."""
    steps = steps if steps is not None else {s.id: s for s in list_steps(doc)}
    hs = heads(doc) if hs is None else hs
    on = {str(x): str(n) for n, h in hs.items() for x in [*(h.get("trail") or []), h.get("step")] if x}
    seen = set()
    while step_id in steps and step_id not in seen:
        seen.add(step_id)
        if steps[step_id].extra.get("version"):
            return str(steps[step_id].extra["version"])
        if step_id in on:
            return on[step_id]
        step_id = steps[step_id].after
    return None


def slug_owner(doc: str, name: str, slug: str) -> Optional[str]:
    """Who else publishes as `slug`, for version `name`: another version's label, "the document" (its own name,
    when that is not this version's slug), or None when the version may use it."""
    hs = heads(doc)
    if not slug or str(slug) == str((hs.get(name) or {}).get("slug") or doc):
        return None
    for n, h in hs.items():
        if n != name and str(h.get("slug") or "") == str(slug):
            return f"the {h.get('label') or n} version"
    return "the document" if str(slug) == doc else None


def _side_step(step: Step) -> bool:
    """A step that measures or publishes a version and does not continue it: a judge, a score, a Sapling-only review
    (a loop's measure), a publish (so the head stays on its last text and a second publish pins the same step).
    It never moves a head, so re-saving one cannot pull a pinned head."""
    return (step.action in ("judge", "score", "publish", "human-review")
            or (step.action == "review" and list(step.reviewers) == ["sapling"]))


def repair_heads(doc: str) -> None:
    """After a prune: a head whose step is gone moves to its nearest surviving ancestor below the branch point (from
    its trail); a head with none left is dropped."""
    alive = {s.id for s in list_steps(doc)}
    hs = heads(doc)
    out = {}
    for name, h in hs.items():
        if str(h.get("step")) in alive:
            out[name] = h
            continue
        trail = [str(x) for x in (h.get("trail") or [])]
        keep = []
        for sid in trail:            # the trail is a chain: everything after the first gone step is gone too
            if sid not in alive:
                break
            keep.append(sid)
        if keep:
            out[name] = {**h, "step": keep[-1], "trail": keep}
    out = _clear_orphan_picks(doc, out)
    if out != hs:
        _write_heads(doc, out)


def drop_from_heads(doc: str, step_id: str) -> None:
    """Before a drop (its children move up to its parent): take `step_id` out of every head's trail; a head on it
    moves to the step before it on its trail (its parent). A head with no step of its own left is dropped."""
    hs = heads(doc)
    out = {}
    for name, h in hs.items():
        trail = [str(x) for x in (h.get("trail") or [h["step"]])]
        if step_id not in trail and str(h.get("step")) != step_id:
            out[name] = h
            continue
        trail = [x for x in trail if x != step_id]
        if not trail:
            continue
        out[name] = {**h, "step": trail[-1] if str(h.get("step")) == step_id else str(h["step"]), "trail": trail}
    if len(out) != len(hs):
        out = _clear_orphan_picks(doc, out)
    if out != hs:
        _write_heads(doc, out)


def _chain(doc: str, root: str, last: str) -> list[str]:
    """The steps from `root` down to `last`, following `after`."""
    by = {s.id: s for s in list_steps(doc)}
    out = [last]
    while out[-1] != root and out[-1] in by:
        out.append(by[out[-1]].after)
    return list(reversed(out)) if out[-1] == root else [root]


def _set_head(doc: str, plan: BranchPlan, i: int, root: str, last: str) -> None:
    v = plan.versions[i]
    hs = heads(doc)
    slug = (hs.get(v.name) or {}).get("slug") or plan.slugs.get(v.name) or _slugs(doc, plan.versions)[v.name]
    was = hs.get(v.name) or {}
    hs[v.name] = {"step": last, "label": v.label, "destination": v.destination,
                  "slug": slug, "trail": _chain(doc, root, last)}
    if "picked" in was:              # a pick made before a resume stays
        hs[v.name]["picked"] = was["picked"]
    _write_heads(doc, hs)


# ---- the pick ------------------------------------------------------------------------------------------------

def _branch_points(doc: str, hs: dict) -> dict:
    """Each head's branch point: the step its version step comes after. Heads with the same one are one branch."""
    by = {s.id: s for s in list_steps(doc)}
    out = {}
    for name, h in hs.items():
        root = by.get(str((h.get("trail") or [h.get("step")])[0]))
        out[name] = root.after if root is not None else None
    return out


def pick_head(doc: str, name: str) -> str:
    """Record the pick (the canvas's "Pick this version", `checkout <doc> <head>`, a judge's pick): head `name` gets
    `picked: true` and the other versions of its branch `picked: false` ("not picked" on the canvas). Versions of
    another branch are untouched. Nothing is deleted. The pick moves the shared `main` to the head's step and puts this
    person back on main (engine/heads.py). Returns the head's step."""
    hs = heads(doc)
    if name not in hs:
        raise ValueError(f"no head {name!r} in {doc}")
    at = _branch_points(doc, hs)
    for n, h in hs.items():
        if at[n] == at[name]:
            h["picked"] = n == name
    _write_heads(doc, hs)
    headfile.pick(doc, str(hs[name]["step"]))
    return str(hs[name]["step"])


def _clear_orphan_picks(doc: str, hs: dict) -> dict:
    """A branch whose picked version is gone has no pick: its remaining versions lose "not picked"."""
    at = _branch_points(doc, hs)
    with_pick = {at[n] for n, h in hs.items() if h.get("picked") is True}
    return {n: ({k: v for k, v in h.items() if k != "picked"} if "picked" in h and at[n] not in with_pick else h)
            for n, h in hs.items()}


# ---- plan ----------------------------------------------------------------------------------------------------

def _slugs(doc: str, versions: list, own: dict = None) -> dict:
    """Each version's slug: the first keeps the document's slug unless a head already has it; the others (and the
    first then) get <doc>-<name>. `own`: this branch's heads from an earlier run (a resume) keep their slugs."""
    own = own or {}
    taken = {str(h.get("slug")) for n, h in heads(doc).items() if h.get("slug") and n not in own}
    if own:
        return {v.name: str(own[v.name].get("slug")) if v.name in own and own[v.name].get("slug")
                else (doc if i == 0 and doc not in taken else f"{doc}-{v.name}") for i, v in enumerate(versions)}
    return {v.name: doc if i == 0 and doc not in taken else f"{doc}-{v.name}" for i, v in enumerate(versions)}


def _then(then) -> Optional[dict]:
    """None (the default) is one review round; "none" / {action: none} is nothing; a loop needs `until`."""
    if then is None:
        return {"action": "review"}
    if then == "none":
        return None
    if isinstance(then, str):
        then = {"action": then}
    if not isinstance(then, dict):
        raise ValueError(f"then must be none, review or a loop, got {then!r}")
    action = then.get("action")
    if action == "none":
        return None
    if action == "review":
        return {"action": "review"}
    if action == "loop":
        if not then.get("until"):
            raise ValueError("a loop then needs `until` (ai_score < X, score >= N[:rubric] or no_high_points)")
        return {"action": "loop", "until": str(then["until"]), "max_rounds": int(then.get("max_rounds") or 3)}
    raise ValueError(f"then action {action!r} is not none, review or loop")


def _panel(doc: str, v: Version) -> list[str]:
    if v.panel:
        panel = list(v.panel)
    else:
        from dockitchen.engine.cli import review_panel     # late: cli imports engine modules
        panel = list(review_panel(doc))
    if v.destination:
        from dockitchen import audiences
        panel = audiences.add_reviewers(panel, audiences.for_destination(v.destination))
    return panel


def _model_reviewers(panel: list[str], doc: Optional[str] = None) -> int:
    from dockitchen.engine.personas import engine_of
    return sum(1 for r in panel if not engine_of(r, doc))


def _own_heads(doc: str, start: str, names) -> dict:
    """This branch's heads from an earlier run: a head named like one of `names` whose first step is that version's
    step from `start`."""
    by = {s.id: s for s in list_steps(doc)}
    out = {}
    for n, h in heads(doc).items():
        root = by.get(str((h.get("trail") or [h.get("step")])[0]))
        if n in names and root is not None and str(root.extra.get("branch")) == start \
                and root.extra.get("version") == n and root.after == start:
            out[n] = h
    return out


def _stuck_steps(doc: str, start: str, names) -> dict:
    """Version steps from `start` with no head (their run stopped before the head was set): {name: step}."""
    hs = heads(doc)
    return {str(s.extra["version"]): s for s in list_steps(doc)
            if s.after == start and str(s.extra.get("branch")) == start and s.extra.get("version") in names
            and s.extra["version"] not in hs and s.action == "revise"}


def _check_voices(doc: str, versions: list[Version]) -> None:
    """A template that locks its voice takes no other voice for a version either (0.6.2): ValueError naming it."""
    from dockitchen.engine.cli import BadInput, _check_pick, _locked_voice, _template_of     # late: cli imports this
    tmpl = _template_of(doc)
    locked = _locked_voice(tmpl)
    for v in versions:
        if locked and v.voice and v.voice != locked:
            try:
                _check_pick(v.voice, tmpl)
            except BadInput as e:
                raise ValueError(f"version {v.name!r}: {e}") from None


def plan_branch(doc: str, start: str, versions: list[Version], then=None, pick: Optional[str] = None,
                resume: bool = False) -> BranchPlan:
    """`resume`: finish an earlier run of this same branch that stopped (its versions made so far keep their heads
    and slugs and are not made again)."""
    if not MIN_VERSIONS <= len(versions) <= MAX_VERSIONS:
        raise ValueError(f"a branch makes {MIN_VERSIONS} to {MAX_VERSIONS} versions, got {len(versions)}")
    seen = set()
    for v in versions:
        if not NAME_RE.match(v.name or ""):
            raise ValueError(f"version name {v.name!r} must be lowercase letters, digits and dashes")
        if STEP_LIKE.match(v.name):
            raise ValueError(f"version name {v.name!r} reads as a step id (s001, seed); name it something else")
        if v.name in seen:
            raise ValueError(f"two versions are named {v.name!r}")
        seen.add(v.name)
        if not (v.body or "").strip():
            raise ValueError(f"version {v.name!r} has no instruction")
    own = _own_heads(doc, start, seen) if resume else {}
    for v in versions:      # a resumed version made before this cap keeps its name
        if len(v.name) > MAX_NAME and v.name not in own:
            raise ValueError(f"version name {v.name!r} is {len(v.name)} characters: version names are short handles, "
                             f"at most {MAX_NAME} characters; the label can be long")
    taken = sorted((seen & set(heads(doc))) - set(own))
    if taken:
        raise ValueError(f"{', '.join(taken)} {'is' if len(taken) == 1 else 'are'} already a head in {doc}; "
                         f"name the version something else")
    slugs = _slugs(doc, versions, own)
    owners = {str(h.get("slug")): n for n, h in heads(doc).items() if h.get("slug") and n not in own}
    for v in versions:
        if slugs[v.name] in owners:
            raise ValueError(f"version {v.name!r} would publish as slug {slugs[v.name]}, which head "
                             f"{owners[slugs[v.name]]!r} already has; name the version something else")
    pick = LEGACY_PICKS.get(pick, pick)
    if pick not in PICKS:
        raise ValueError(f"pick must be human or judge, got {pick!r}")
    _check_voices(doc, versions)
    if latest_document(doc, start) is None:
        raise ValueError(f"step {start} has no document yet; run it first")
    from dockitchen.engine.templates_lib import TemplateError
    resolved = []
    for v in versions:
        try:
            panel = _panel(doc, v)
        except TemplateError as e:
            raise ValueError(f"version {v.name!r}: {e}")
        if not panel:
            raise ValueError(f"version {v.name!r} has no reviewers: name some, or add personas/reviewers/*.md")
        resolved.append(replace(v, label=v.label or v.name, panel=panel))
    th = _then(then)
    plan = BranchPlan(start=start, versions=resolved, then=th, pick=pick, ceiling=0, slugs=slugs)
    plan.ceiling = sum(_version_cost(doc, plan, v) for v in resolved) + _judge_cost(plan)
    plan.attribution_calls = _attribution_calls(plan)
    return plan


def _attribution_calls(plan: BranchPlan) -> int:
    """Paid attribution (attribution.py) after the branch: one matching call per apply step its `then` makes (a
    review's, or each loop round's). A version's own revise applies no point or comment, so it gets none."""
    from dockitchen import attribution
    th = plan.then
    if not attribution.enabled() or not th:
        return 0
    per = 1 if th["action"] == "review" else int(th.get("max_rounds") or 0) if th["action"] == "loop" else 0
    return per * len(plan.versions)


def _version_cost(doc: str, plan: BranchPlan, v: Version) -> int:
    """Worst-case model calls of one version: its revise step plus its then."""
    th = plan.then
    if th and th["action"] == "review":
        return 1 + _model_reviewers(v.panel, doc) + 2         # revise, panel, meta-reviewer, apply
    if th and th["action"] == "loop":
        from dockitchen.engine.loops import plan_loop
        return 1 + plan_loop(doc, plan.start, th["until"], th["max_rounds"], v.panel).ceiling
    return 1


def _judge_cost(plan: BranchPlan) -> int:
    return (len(plan.versions) - 1) * JUDGE_CALLS if plan.pick == "judge" else 0


class _Ceiling(Exception):
    pass


# ---- run -----------------------------------------------------------------------------------------------------

def _run(doc: str, step_id: str, backend) -> RunResult:
    from dockitchen.engine import cli     # late, and through cli.run_step so tests can patch it there
    res = cli.run_step(doc, step_id, backend)
    if res.stop is not None:
        raise RuntimeError(f"{step_id} stopped ({res.stop.reason}): {res.stop.detail}")
    return res


def _save(st: Step) -> Step:
    errs = validate(st)
    if errs:
        raise rounds.StepInvalid(errs)
    save_step(st)
    return st


def _version_step(doc: str, plan: BranchPlan, v: Version, backend, tag: dict, spent: list) -> Step:
    from dockitchen.engine.cli import writer_for     # late: cli imports engine modules
    step_id = next_step_id(doc)
    st = Step(id=step_id, after=plan.start, action="revise", scope="document", model=rounds._model(doc),
              persona=v.voice or writer_for(doc), body=v.body.strip() + "\n",
              extra={**tag, **({"body_from": v.body_from} if v.body_from else {})},
              path=new_step_path(doc, step_id, f"branch-{v.name}"))
    _save(st)
    spent[0] += _run(doc, step_id, backend).calls
    return st


def _then_run(doc: str, plan: BranchPlan, v: Version, root: str, backend, tag: dict, spent: list) -> str:
    """The version's then; returns the version's last step (the step holding its text)."""
    th = plan.then
    if th is None:
        return root
    if th["action"] == "review":
        review, res = rounds.review_step(doc, root, v.panel, backend,
                                         REVIEW_BODY.format(start=plan.start, name=v.name), tag)
        spent[0] += res.calls
        if res.stop is not None:
            raise RuntimeError(f"{review.id} stopped ({res.stop.reason}): {res.stop.detail}")
        return _meta_apply(doc, v, root, review, backend, tag, spent)
    return _loop_run(doc, v, root, th["until"], th["max_rounds"], backend, tag, spent)


def _meta_apply(doc: str, v: Version, root: str, review: Step, backend, tag: dict, spent: list) -> str:
    def meta_called(picks, decision):
        spent[0] += 1
    out = rounds.meta_apply(doc, review, backend, tag, on_picks=meta_called, persona=v.voice)
    if out is None:
        return root
    ap, res = out
    spent[0] += res.calls
    if res.stop is not None:
        raise RuntimeError(f"{ap.id} stopped ({res.stop.reason}): {res.stop.detail}")
    return ap.id


def _loop_run(doc: str, v: Version, start: str, until: str, max_rounds: int, backend, tag: dict, spent: list,
              resume: Optional[str] = None) -> str:
    from dockitchen.engine.loops import plan_loop, run_loop
    lp = plan_loop(doc, start, until, max_rounds, v.panel)
    outcome = run_loop(doc, lp, backend, tag, persona=v.voice, resume=resume)
    spent[0] += outcome.calls - outcome.reused
    if outcome.error:
        raise RuntimeError(f"loop {outcome.loop_id}: {outcome.error}")
    return outcome.best


def _tagged(doc: str, plan: BranchPlan, name: Optional[str] = None) -> list[Step]:
    """The steps this branch made (extra.branch is its start), of one version when `name` is given."""
    return [s for s in list_steps(doc) if str(s.extra.get("branch")) == plan.start
            and (name is None or s.extra.get("version") == name)]


def _then_review(doc: str, plan: BranchPlan, v: Version, root: str) -> Optional[Step]:
    """The review step of a version's one review round (`then: review`), if it was made."""
    return next((s for s in reversed(_tagged(doc, plan, v.name)) if s.after == root and s.action == "review"
                 and not _side_step(s) and not s.extra.get("loop")), None)


def _apply_of(doc: str, review: Step) -> Optional[Step]:
    return next((s for s in reversed(list_steps(doc)) if s.after == review.id and s.action == "apply-review"
                 and s.from_review == review.id), None)


def _no_picks(doc: str, review: Step) -> bool:
    """The meta-reviewer ran on `review` and picked nothing."""
    picks = doc_paths(doc).root / "meta" / f"{review.id}.apply.txt"
    return picks.exists() and not picks.read_text().strip()


def _loop_rec(doc: str, plan: BranchPlan, v: Version, root: str) -> Optional[dict]:
    """The record of a version's `then` loop (the newest loop this branch started from the version step)."""
    d = doc_paths(doc).recipe / "loops"
    for f in sorted(d.glob("*.yaml"), reverse=True) if d.is_dir() else []:
        rec = memo.safe_load(f.read_text()) or {}
        ex = rec.get("extra") or {}
        if str(rec.get("start")) == root and str(ex.get("branch")) == plan.start and ex.get("version") == v.name:
            return rec
    return None


def _then_last(doc: str, plan: BranchPlan, v: Version, root: str) -> Optional[str]:
    """The step a version's `then` ended on, or None while the `then` is unfinished. Read from the version's steps and
    its loop record, never from its head: a review round is finished when its apply step has run or the
    meta-reviewer picked nothing; a loop when its record ended by the loop's own rules (not in an error)."""
    th = plan.then
    if th is None:
        return root
    if th["action"] == "loop":
        rec = _loop_rec(doc, plan, v, root)
        if rec is None or rec.get("stopped") == "error" or rec.get("error"):
            return None
        best = str(rec.get("best") or root)
        return best if latest_document(doc, best) is not None else None
    review = _then_review(doc, plan, v, root)
    if review is None or latest_run(doc, review.id) is None:
        return None
    ap = _apply_of(doc, review)
    if ap is not None:
        return ap.id if latest_document(doc, ap.id) is not None else None
    return root if _no_picks(doc, review) else None


def _calls_ran(doc: str, steps: list[Step]) -> int:
    """Model calls already spent on `steps`: each step that has a run, and one meta-reviewer call for each apply
    step it made and each review it picked nothing from."""
    from dockitchen.engine.replay import model_calls
    n = sum(model_calls(s) for s in steps if latest_run(doc, s.id) is not None)
    n += sum(1 for s in steps if s.action == "apply-review")
    made_from = {s.from_review for s in steps if s.action == "apply-review"}
    return n + sum(1 for s in steps if s.action == "review" and s.id not in made_from and _no_picks(doc, s))


def unfinished(doc: str, plan: BranchPlan) -> bool:
    """Whether the branch of `plan` (a resume plan) stopped before its end: a version has no head yet, a version's
    `then` is not finished, or its judge pick was not made."""
    own = _own_heads(doc, plan.start, [v.name for v in plan.versions])
    for v in plan.versions:
        if v.name not in own:
            return True
        h = own[v.name]
        if _then_last(doc, plan, v, str((h.get("trail") or [h["step"]])[0])) is None:
            return True
    return plan.pick == "judge" and not any(h.get("picked") is True for h in own.values())


def _then_resume(doc: str, plan: BranchPlan, v: Version, root: str, backend, tag: dict, spent: list, need) -> str:
    """Resume, for a version that was made and whose `then` is unfinished (`_then_last` is None): finish it. Returns
    the version's last step. What is there is reused: a review step that did not run is run (not made again), a
    review with no meta-review gets one, an apply step that did not run is run; a loop that ended in an error is
    finished under its own id (loops.run_loop(resume=...)), so a round, a measure or a closing check that did not run
    runs now. A step that fails again raises, so the branch never reports success with a step of a version not run.
    `need` is asked for the worst case of what is left only: what already ran is in `spent`."""
    th = plan.then
    if th["action"] == "loop":
        from dockitchen.engine.loops import plan_loop
        rec = _loop_rec(doc, plan, v, root)
        ceiling = plan_loop(doc, root, th["until"], th["max_rounds"], v.panel).ceiling
        if rec is None:
            need(ceiling)
            return _loop_run(doc, v, root, th["until"], th["max_rounds"], backend, tag, spent)
        ran = _calls_ran(doc, [s for s in _tagged(doc, plan, v.name) if s.extra.get("loop") == rec.get("id")])
        need(max(0, ceiling - ran))
        return _loop_run(doc, v, root, th["until"], th["max_rounds"], backend, tag, spent, resume=str(rec["id"]))
    review = _then_review(doc, plan, v, root)
    if review is None:
        need(_model_reviewers(v.panel, doc) + 2)
        return _then_run(doc, plan, v, root, backend, tag, spent)
    if latest_run(doc, review.id) is None:
        need(_model_reviewers(v.panel, doc) + 2)
        spent[0] += _run(doc, review.id, backend).calls
    ap = _apply_of(doc, review)
    if ap is not None:
        if latest_document(doc, ap.id) is None:
            need(1)
            spent[0] += _run(doc, ap.id, backend).calls
        return ap.id
    if _no_picks(doc, review):
        return root
    need(2)
    return _meta_apply(doc, v, root, review, backend, tag, spent)


def _judge(doc: str, plan: BranchPlan, made: dict, backend, spent: list, resume: bool = False) -> str:
    """Knockout: the first version holds; each next version is judged against the holder (2 calls, both orders);
    it takes over only when it wins both. Returns the winner's name. `resume`: a judge step of this same pair that
    is there is reused (run now if it never ran), not made again."""
    names = [v.name for v in plan.versions]
    holder = names[0]
    for name in names[1:]:
        st = next((s for s in _tagged(doc, plan, name) if s.action == "judge" and s.after == made[name]
                   and s.against == made[holder] and s.extra.get("against_version") == holder), None) \
            if resume else None
        if st is None:
            step_id = next_step_id(doc)
            st = Step(id=step_id, after=made[name], action="judge", scope="document", against=made[holder],
                      body=JUDGE_BODY.format(cand=name, inc=holder, start=plan.start),
                      extra={"branch": plan.start, "version": name, "against_version": holder,
                             "rubric": JUDGE_RUBRIC},
                      path=new_step_path(doc, step_id, f"branch-judge-{name}"))
            _save(st)
        if latest_run(doc, st.id) is None:
            spent[0] += _run(doc, st.id, backend).calls
        if (read_verdict(doc, st.id) or {}).get("candidate_wins"):
            holder = name
    return holder


def run_branch(doc: str, plan: BranchPlan, backend, extra: Optional[dict] = None, resume: bool = False) -> dict:
    """Make every version, then pick. Returns {versions: {name: last step}, picked, error}. An error stops the
    branch: the versions made so far keep their heads and `error` says what went wrong. Before each version and
    before the judge pick, the calls spent plus that part's worst case are checked against plan.ceiling; if they
    would pass it, the branch stops there with error "ceiling" and that part does not run.
    `resume` (after a stop): a version that has its head is kept, and its `then` is finished if its steps show it
    is not (`_then_last`; where the head sits does not matter); a version step that stopped is reused (run now if it
    has no run yet) instead of making a second one; the calls of the branch's steps that already ran count against
    the ceiling; a pick that is there stays. When it stops again, a version whose `then` is still unfinished has its
    head on its version step (or on a later step added by hand), never on a review."""
    made: dict[str, str] = {}
    roots: dict[str, str] = {}
    names = [v.name for v in plan.versions]
    own = _own_heads(doc, plan.start, names) if resume else {}
    stuck = _stuck_steps(doc, plan.start, names) if resume else {}
    picked: Optional[str] = None
    kept = next((n for n in names if (own.get(n) or {}).get("picked") is True), None)     # a pick made before
    error: Optional[str] = None
    was_current = get_current(doc)
    spent = [_calls_ran(doc, _tagged(doc, plan)) if resume else 0]

    def need(calls: int) -> None:
        if spent[0] + calls > plan.ceiling:
            raise _Ceiling()

    try:
        for i, v in enumerate(plan.versions):
            tag = {**(extra or {}), "branch": plan.start, "version": v.name}
            if v.name in own:          # made by the run that stopped: kept; its `then` is finished if it stopped
                h = own[v.name]
                root = roots[v.name] = str((h.get("trail") or [h["step"]])[0])
                at = str(h["step"])
                ours = at in {s.id for s in _tagged(doc, plan, v.name)}     # the head is on a step the branch made
                last = _then_last(doc, plan, v, root)
                if last is None:
                    made[v.name] = root if ours else at     # where the head rests if this stops again
                    made[v.name] = _then_resume(doc, plan, v, root, backend, tag, spent, need)
                    _set_head(doc, plan, i, root, made[v.name])
                else:                  # finished: its head is the `then`'s last step, or a later step added to it
                    made[v.name] = last if ours else at
                continue
            if v.name in stuck:
                root = stuck[v.name].id
                if latest_document(doc, root) is None:
                    need(_version_cost(doc, plan, v))
                    spent[0] += _run(doc, root, backend).calls
                else:
                    need(_version_cost(doc, plan, v) - 1)
            else:
                need(_version_cost(doc, plan, v))
                root = _version_step(doc, plan, v, backend, tag, spent).id
            made[v.name] = roots[v.name] = root
            _set_head(doc, plan, i, root, root)
            last = _then_run(doc, plan, v, root, backend, tag, spent)
            made[v.name] = last
            _set_head(doc, plan, i, root, last)
        if plan.pick == "judge" and kept is None:
            ran = sum(JUDGE_CALLS for s in _tagged(doc, plan) if s.action == "judge"
                      and latest_run(doc, s.id) is not None) if resume else 0
            need(max(0, _judge_cost(plan) - ran))
            picked = _judge(doc, plan, made, backend, spent, resume)
    except _Ceiling:
        error = "ceiling"
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
    finally:
        for i, v in enumerate(plan.versions):     # judge and measure steps may have moved heads: pin them back
            if v.name in made:
                _set_head(doc, plan, i, roots[v.name], made[v.name])
    first = plan.versions[0].name
    if picked:
        pick_head(doc, picked)
        set_current(doc, made[picked])
    elif kept in made:
        picked = kept
        set_current(doc, made[kept])
    elif first in made:
        set_current(doc, made[first])
    else:
        set_current(doc, was_current)
    return {"versions": made, "picked": picked, "error": error}
