"""Loops: the normal review round (panel review → meta-reviewer picks → apply-review) repeated until a target.

A round reads version v(n-1): a review step with the panel, the meta-reviewer's picks, an apply-review step that
makes v(n), then a measure of v(n):
- `ai_score < X`: a Sapling-only review step on v(n); its overall score is the round's value (no model call). The
  next round's panel review reads the same text and reuses that answer, so Sapling is called once per version.
- `score >= N[:rubric]`: a `score` step on v(n); the scorer's total is the value (1 model call).
- `no_high_points`: the round's own panel review is the measure of the version it read: no `[high]` point stops the
  loop before meta and apply. After the last round a closing check review reads the last version.

Stops (in this order of precedence within a round) are in STOPS. Every step a loop makes carries
`extra: {loop: <id>, round: <n>}` (round 0 is the measure of the start). The loop's record is
`recipe/loops/<id>.yaml` and its report `loops/<id>.md`. Nothing here prints; the CLI does.

A loop that ended in an error can be run again under its own id (`run_loop(resume=<id>)`, used by a resumed branch):
the loop is walked from its start again, every step it already made is taken as it is (its calls count as spent, no
new call) or run now if it never ran, and the first thing missing is made. So the record ends as if the loop had
never stopped: no round, measure or closing check is skipped, and a worse last round is still rolled back.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

import yaml

from dockitchen.engine import rounds, sapling
from dockitchen.engine.config import doc_paths
from dockitchen.engine.improve import _next_loop_id, words_changed
from dockitchen.engine.runner import RunResult, condition_met, read_scores
from dockitchen.engine.ids import sort_ids
from dockitchen.engine.steps import Step, get_current, new_step_path, next_step_id, save_step, set_current, validate
from dockitchen.engine.store import latest_document
from dockitchen.engine import memo

ROLL_BACK = ("worse", "shape")      # stops that end on the best measured version, not the last one
STOPS = ("target", "rounds", "worse", "small-change", "no-picks", "shape", "ceiling", "error")
MAX_ROUNDS = 5
MIN_CHANGE = 0.02
DEFAULT_RUBRIC = "blog-post"
REVIEW_BODY = "Review this version (loop {loop}, round {round})."
MEASURE_BODY = "Measure the AI score of this version (loop {loop}, round {round})."
CHECK_BODY = "Closing check: review the loop's last version (loop {loop})."


@dataclass
class Target:
    kind: str                 # ai_score | score | no_high_points
    op: str                   # "<" for ai_score, ">=" for score, "" for no_high_points
    value: Optional[float]
    rubric: Optional[str]

    def met(self, v: Optional[float]) -> bool:
        if v is None:
            return False
        if self.kind == "ai_score":
            return v < self.value
        if self.kind == "score":
            return v >= self.value
        return v == 0

    def worse(self, v: Optional[float], best: Optional[float]) -> bool:
        """The measure went the wrong way against the best so far: higher for ai_score and no_high_points, lower
        for score."""
        if v is None or best is None:
            return False
        return v < best if self.kind == "score" else v > best


_AI = re.compile(r"ai_score\s*<\s*(\d+(?:\.\d+)?|\.\d+)")
_SCORE = re.compile(r"score\s*>=\s*(\d+(?:\.\d+)?)(?::((?:[a-z][a-z0-9-]{0,38}[a-z0-9]:)?[a-z0-9-]+))?")   # a pack's rubric: seo:clarity


def parse_until(text: str) -> Target:
    """`ai_score<0.3`, `ai_score < 0.3`, `score>=30`, `score>=30:blog-post`, `no_high_points`; ValueError otherwise."""
    t = (text or "").strip()
    if m := _AI.fullmatch(t):
        x = float(m.group(1))
        if not 0 < x <= 1:
            raise ValueError(f"ai_score target {x:g} must be above 0 and at most 1 (Sapling scores 0 to 1)")
        return Target("ai_score", "<", x, None)
    if m := _SCORE.fullmatch(t):
        n = float(m.group(1))
        return Target("score", ">=", int(n) if n.is_integer() else n, m.group(2) or DEFAULT_RUBRIC)
    if t == "no_high_points":
        return Target("no_high_points", "", None, None)
    raise ValueError(f"unknown target {text!r}: use ai_score < X, score >= N[:rubric] or no_high_points")


@dataclass
class LoopPlan:
    start: str
    target: Target
    max_rounds: int
    panel: list[str]
    ceiling: int
    sapling_calls: int
    warnings: list[str] = field(default_factory=list)
    until: str = ""
    attribution_calls: int = 0      # paid attribution (0.6.2): one matching call per round's apply step, after it

    @property
    def total(self) -> int:
        """The most model calls the loop makes: its ceiling and the matching calls after its apply steps."""
        return self.ceiling + self.attribution_calls


@dataclass
class LoopOutcome:
    loop_id: str
    rounds: list[dict]
    stopped: str
    best: str
    before: Optional[float]
    calls: int
    error: Optional[str] = None
    reused: int = 0           # of `calls`, those made before a resume (their steps were reused, not run again)


def _model_reviewers(panel: list[str], doc: Optional[str] = None) -> int:
    from dockitchen.engine.personas import engine_of
    return sum(1 for r in panel if not engine_of(r, doc))


def _round_cost(plan: LoopPlan, doc: Optional[str] = None) -> int:
    """Model calls of one round: the panel's model reviewers, the meta-reviewer, the apply, and a rubric score."""
    return _model_reviewers(plan.panel, doc) + 2 + (1 if plan.target.kind == "score" else 0)


def loop_ceiling(model_reviewers: int, max_rounds: int, kind: str) -> int:
    """A loop's worst-case model calls: each round the panel's model reviewers, the meta-reviewer, the apply and (for
    a score target) a rubric score; plus the start's score for a score target and the closing panel review for
    no_high_points. plan_loop and the template cost line (templates_lib.loop_cost) both use it."""
    rubric = 1 if kind == "score" else 0
    return (max_rounds * (model_reviewers + 2 + rubric) + rubric
            + (model_reviewers if kind == "no_high_points" else 0))


def attribution_calls(max_rounds: int) -> int:
    """Paid attribution (attribution.py): a loop's apply steps, one a round, each get one matching call when it is
    on. They run after the loop's job, outside its ceiling, so they are counted beside it."""
    from dockitchen import attribution
    return max_rounds if attribution.enabled() else 0


def plan_loop(doc: str, start: str, until: str, max_rounds: int = 3,
              panel: Optional[list[str]] = None) -> LoopPlan:
    target = parse_until(until)
    if not 1 <= max_rounds <= MAX_ROUNDS:
        raise ValueError(f"max_rounds must be 1 to {MAX_ROUNDS}")
    if latest_document(doc, start) is None:
        raise ValueError(f"step {start} has no document yet; run it first")
    if panel:
        revs = list(panel)
    else:
        from dockitchen.engine.cli import review_panel
        revs = list(review_panel(doc))
    if target.kind == "ai_score":
        if not sapling.api_key():
            raise ValueError("the ai_score target needs Sapling: set SAPLING_API_KEY in the environment or the "
                             "repo's .env")
        if "sapling" not in revs:
            revs.append("sapling")
    if not revs:
        raise ValueError("no reviewers: name some, or add personas/reviewers/*.md")
    if target.kind != "ai_score" and not _model_reviewers(revs, doc):
        raise ValueError(f"the {target.kind} target needs at least one model reviewer on the panel "
                         f"({', '.join(revs)} makes no model call)")
    plan = LoopPlan(start=start, target=target, max_rounds=max_rounds, panel=revs, ceiling=0, sapling_calls=0,
                    until=until.strip())
    plan.ceiling = loop_ceiling(_model_reviewers(revs, doc), max_rounds, target.kind)
    plan.attribution_calls = attribution_calls(max_rounds)
    if target.kind == "ai_score":
        plan.sapling_calls = max_rounds + 1        # the start, then each new version (reviews reuse the answer)
    elif "sapling" in revs:
        plan.sapling_calls = max_rounds + (1 if target.kind == "no_high_points" else 0)
    return plan


class _Ceiling(Exception):
    pass


class _Run:
    """One loop's state: the step-making helpers and the model calls made."""

    def __init__(self, doc: str, plan: LoopPlan, backend, loop_id: str, extra: Optional[dict],
                 persona: Optional[str] = None):
        self.doc, self.plan, self.backend, self.loop_id = doc, plan, backend, loop_id
        self.persona = persona          # the writer of the loop's apply steps; None is the document's writer
        self.extra = dict(extra or {})
        self.calls = 0
        self.recs: list[dict] = []
        self.cur = self.best = plan.start          # the latest version, and the best one with its measure
        self.best_v: Optional[float] = None
        self.before: Optional[float] = None
        self.before_step: Optional[str] = None
        self.check: Optional[dict] = None
        self.stopped = "rounds"
        self.error: Optional[str] = None
        self.was_current: Optional[str] = None
        self.resume = False       # run_loop(resume=<id>): reuse the steps this loop already made
        self.reused = 0

    def tag(self, n: int) -> dict:
        return {**self.extra, "loop": self.loop_id, "round": n}

    def need(self, calls: int) -> None:
        if self.calls + calls > self.plan.ceiling:
            raise _Ceiling()

    def made(self, after: str, action: str, n: int, body: Optional[str] = None) -> Optional[Step]:
        """On a resume: the step this loop already made at this place (same parent, kind and round), else None."""
        if not self.resume:
            return None
        from dockitchen.engine.steps import list_steps
        return next((s for s in list_steps(self.doc)
                     if s.after == after and s.action == action and s.extra.get("loop") == self.loop_id
                     and s.extra.get("round") == n and (body is None or (s.body or "").strip() == body.strip())),
                    None)

    def again(self, st: Step) -> RunResult:
        """A step from before the stop: its run as it is (its calls count as spent then; no new call), or, if it
        never ran, run now. A measure whose run holds no value (Sapling did not answer, the scorer wrote no total)
        is run again too: that missing value is what stopped the loop."""
        from dockitchen.engine.replay import model_calls
        from dockitchen.engine.store import latest_run
        run = latest_run(self.doc, st.id)
        if run is not None and list(st.reviewers) == ["sapling"] and sapling.score_of(run) is None:
            run = None
        if run is not None and st.action == "score" and (read_scores(self.doc, st.id) or {}).get("total") is None:
            run = None
        if run is not None:
            self.calls += model_calls(st)
            self.reused += model_calls(st)
            return RunResult(st.id, run, None, 0)
        res = rounds._run(self.doc, st.id, self.backend)
        self.calls += res.calls
        return res

    def review(self, after: str, panel: list[str], body: str, n: int) -> tuple[Step, RunResult]:
        body = body.format(loop=self.loop_id, round=n)
        st = self.made(after, "review", n, body)
        if st is not None:
            res = self.again(st)
            _check(res)
            return st, res
        st, res = rounds.review_step(self.doc, after, panel, self.backend, body, self.tag(n))
        self.calls += res.calls
        _check(res)
        return st, res

    def meta_apply(self, review: Step, n: int) -> Optional[tuple[Step, RunResult]]:
        """The meta-reviewer's picks from `review` and their apply step, run; None when it picked nothing. On a resume
        an apply step that is there is reused (run now if it never ran) and an empty pick stays empty."""
        if self.resume:
            from dockitchen.engine.steps import list_steps
            ap = next((s for s in list_steps(self.doc) if s.after == review.id and s.action == "apply-review"
                       and s.from_review == review.id and s.extra.get("loop") == self.loop_id), None)
            picks = doc_paths(self.doc).root / "meta" / f"{review.id}.apply.txt"
            if ap is not None or (picks.exists() and not picks.read_text().strip()):
                self.calls += 1          # the meta-reviewer's call, made before the stop
                self.reused += 1
                return (ap, self.again(ap)) if ap is not None else None
        picked = []
        try:
            out = rounds.meta_apply(self.doc, review, self.backend, self.tag(n),
                                    on_picks=lambda p, d: picked.append(1), persona=self.persona)
        finally:
            self.calls += len(picked)    # the meta-reviewer was called, also when its apply step then failed
        if out is None:
            return None
        self.calls += out[1].calls
        return out

    def score(self, after: str, n: int) -> tuple[Step, float]:
        from dockitchen.engine import cli     # late, and through cli.run_step so tests can patch it there
        st = self.made(after, "score", n)
        if st is not None:
            res = self.again(st)
            _check(res)
            return st, self._total(st.id)
        step_id = next_step_id(self.doc)
        st = Step(id=step_id, after=after, action="score", scope="document", target=None, model=None,
                  reviewers=[], from_review=None, run=None, position=None, publisher=None,
                  body=f"Score this version (loop {self.loop_id}, round {n}).\n",
                  extra={**self.tag(n), "rubric": self.plan.target.rubric}, reproducible=True,
                  path=new_step_path(self.doc, step_id, f"{self.loop_id}-r{n}-score"))
        errs = validate(st)
        if errs:
            raise rounds.StepInvalid(errs)
        save_step(st)
        try:
            res = cli.run_step(self.doc, step_id, self.backend)
        except Exception as e:
            e.step_id = step_id
            raise
        self.calls += res.calls
        _check(res)
        return st, self._total(step_id)

    def _total(self, step_id: str) -> float:
        total = (read_scores(self.doc, step_id) or {}).get("total")
        if total is None:
            raise RuntimeError(f"{step_id} (score) wrote no total")
        return total


class _StepStopped(Exception):
    pass


def _check(res: RunResult) -> None:
    if res.stop is not None:
        raise _StepStopped(f"{res.step_id} stopped ({res.stop.reason}): {res.stop.detail}")


def run_loop(doc: str, plan: LoopPlan, backend, extra: Optional[dict] = None,
             persona: Optional[str] = None, resume: Optional[str] = None) -> LoopOutcome:
    """Run the loop. The record and report are always written; an error ends the loop with `error` (a Ctrl-C is
    recorded the same way and re-raised). At the end `current` is the loop's last version, or on `worse` and
    `shape` the best measured one (the start when no round improved). A loop that made no version leaves `current`
    where it was before the loop, even when that is not `start`. `persona` writes every apply step (a branch
    version's voice); without it, the document's writer. `resume`: the id of a loop from `plan.start` that ended in
    an error; it is finished under that id with the steps it already made (see the module text), and its record and
    report are written again. The outcome's `calls` then counts the whole loop and `reused` the part spent before."""
    lp = _Run(doc, plan, backend, resume or _next_loop_id(doc), extra, persona)
    lp.resume = resume is not None
    lp.was_current = get_current(doc)
    t = plan.target
    try:
        if t.kind == "ai_score":
            st, res = lp.review(plan.start, ["sapling"], MEASURE_BODY, 0)
            lp.before_step, lp.before = st.id, sapling.score_of(res.run_dir)
            if lp.before is None:
                raise RuntimeError(f"{st.id}: Sapling did not score the start (see its reviews/sapling.md)")
        elif t.kind == "score":
            lp.need(1)
            st, lp.before = lp.score(plan.start, 0)
            lp.before_step = st.id
        lp.best_v = lp.before
        lp.stopped = "target" if t.met(lp.before) else _rounds(lp)
        if lp.stopped == "rounds" and t.kind == "no_high_points":
            _closing_check(lp)
    except _Ceiling:
        lp.stopped = "ceiling"
    except BaseException as e:
        lp.stopped = "error"
        lp.error = str(e) if isinstance(e, _StepStopped) else f"{type(e).__name__}: {e}"
        if lp.recs:
            lp.recs[-1]["error"] = lp.error
        if not isinstance(e, Exception):     # Ctrl-C: record, then stop the command
            _finish(lp)
            raise
    return _finish(lp)


def _rounds(lp: _Run) -> str:
    """The rounds, each appending its record to lp.recs; returns the stop reason."""
    doc, plan, t = lp.doc, lp.plan, lp.plan.target
    for n in range(1, plan.max_rounds + 1):
        rec: dict = {"round": n, "review": None, "apply": None, "value": None, "words_changed": None}
        if t.kind != "no_high_points":
            rec["measure"] = None
        lp.need(_round_cost(plan, doc))
        lp.recs.append(rec)
        review, res = lp.review(lp.cur, plan.panel, REVIEW_BODY, n)
        rec["review"] = review.id
        if t.kind == "no_high_points":        # the panel's review is the measure of the version it read
            h = rounds.high_points(doc, review.id)
            rec["value"] = h
            if lp.before is None:
                lp.before = h
            if t.worse(h, lp.best_v):
                return "worse"
            lp.best, lp.best_v = lp.cur, h
            if t.met(h):
                return "target"
        elif t.kind == "ai_score":
            # a guard: this is the text the last measure scored (its answer reused, no new call), so it can only
            # meet the target here if that measure was missing or the loop was resumed
            v = sapling.score_of(res.run_dir)
            if t.met(v):
                rec["value"] = v
                return "target"
        out = lp.meta_apply(review, n)
        from dockitchen.review_points import held
        if held(doc, review.id):      # a web reviewer's points: a loop never applies them; they wait for a person
            rec["needs_person"] = len(held(doc, review.id))
        if out is None:
            return "no-picks"
        ap, res = out
        rec["apply"] = ap.id
        _check(res)
        rec["words_changed"] = words_changed(doc, lp.cur, ap.id)
        lp.cur = ap.id
        if condition_met("shape-fails", latest_document(doc, ap.id), doc)[0]:
            return "shape"
        if t.kind == "no_high_points":
            v = None
        elif t.kind == "ai_score":
            st, mres = lp.review(ap.id, ["sapling"], MEASURE_BODY, n)
            rec["measure"], v = st.id, sapling.score_of(mres.run_dir)
            if v is None:
                raise RuntimeError(f"{st.id}: Sapling did not score round {n}'s version")
        else:
            st, v = lp.score(ap.id, n)
            rec["measure"] = st.id
        if t.kind != "no_high_points":
            rec["value"] = v
            if t.worse(v, lp.best_v):
                return "worse"
            lp.best, lp.best_v = lp.cur, v
            if t.met(v):
                return "target"
        if rec["words_changed"] < MIN_CHANGE:
            return "small-change"
    return "rounds"


def _closing_check(lp: _Run) -> None:
    """no_high_points after the last round: one more panel review reads the last version (no meta, no apply)."""
    lp.need(_model_reviewers(lp.plan.panel, lp.doc))
    st, _ = lp.review(lp.cur, lp.plan.panel, CHECK_BODY, lp.plan.max_rounds)
    h = rounds.high_points(lp.doc, st.id)
    lp.check = {"review": st.id, "value": h}
    if lp.plan.target.worse(h, lp.best_v):
        lp.stopped = "worse"
        return
    lp.best, lp.best_v = lp.cur, h
    if lp.plan.target.met(h):
        lp.stopped = "target"


def _after(lp: _Run) -> Optional[float]:
    """The measure of the version the loop ended on."""
    if lp.stopped in ROLL_BACK:
        return lp.best_v
    if lp.check is not None:
        return lp.check["value"]
    for r in reversed(lp.recs):
        if r.get("value") is not None:
            return r["value"]
    return lp.before


def _finish(lp: _Run) -> LoopOutcome:
    final = lp.best if lp.stopped in ROLL_BACK else lp.cur
    if any(r.get("apply") for r in lp.recs):
        set_current(lp.doc, final)
    elif lp.was_current is not None:     # no version made: the loop's review steps must not move current
        set_current(lp.doc, lp.was_current)
    _pin_heads(lp, final)
    out = LoopOutcome(lp.loop_id, lp.recs, lp.stopped, final, lp.before, lp.calls, lp.error, lp.reused)
    _write_record(lp, out)
    _write_report(lp, out)
    return out


def _pin_heads(lp: _Run, final: str) -> None:
    """A head the loop's steps moved (its trail holds the start, its step is one of the loop's) ends on the version the
    loop ended on: after a `worse` or `shape` stop that is the best round, not the last step that ran. The CLI, the
    canvas and chat all run loops through here."""
    from dockitchen.engine import branches
    from dockitchen.engine.steps import list_steps
    mine = {s.id for s in list_steps(lp.doc) if s.extra.get("loop") == lp.loop_id}
    for name, h in branches.heads(lp.doc).items():
        trail = [str(x) for x in h.get("trail") or [h.get("step")]]
        if lp.plan.start in trail and str(h.get("step")) in mine and str(h.get("step")) != final:
            branches.pin_head(lp.doc, name, final)


def _write_record(lp: _Run, out: LoopOutcome) -> None:
    d = doc_paths(lp.doc).recipe / "loops"
    d.mkdir(parents=True, exist_ok=True)
    plan = lp.plan
    rec = {"id": out.loop_id, "kind": "loop", "start": plan.start, "until": plan.until,
           "max_rounds": plan.max_rounds, "panel": list(plan.panel), "ceiling": plan.ceiling,
           "before": out.before, "before_step": lp.before_step, "rounds": out.rounds}
    if lp.check is not None:
        rec["check"] = lp.check
    rec.update({"after": _after(lp), "stopped": out.stopped, "best": out.best, "calls": out.calls,
                "error": out.error})
    if lp.extra:
        rec["extra"] = dict(lp.extra)
    (d / f"{out.loop_id}.yaml").write_text(yaml.safe_dump(rec, sort_keys=False, allow_unicode=True))


def _fmt(v) -> str:
    return "none" if v is None else f"{v:g}"


def _write_report(lp: _Run, out: LoopOutcome) -> None:
    d = doc_paths(lp.doc).root / "loops"
    d.mkdir(parents=True, exist_ok=True)
    plan = lp.plan
    lines = [f"# Loop {out.loop_id}: {lp.doc} from {plan.start}", "",
             f"Until {plan.until}. Up to {plan.max_rounds} rounds, panel {', '.join(plan.panel)}.",
             f"{_LABEL[plan.target.kind]}: {_fmt(out.before)} → {_fmt(_after(lp))}.",
             f"Calls: {out.calls} model calls spent of a {plan.ceiling} ceiling. Stopped: {out.stopped}.", ""]
    if out.error:
        lines += [f"Error: {out.error}", ""]
    lines += ["| Round | Review | Apply | Measure | Value | Words changed |",
              "| --- | --- | --- | --- | --- | --- |"]
    for r in out.rounds:
        wc = "none" if r.get("words_changed") is None else f"{r['words_changed']:.1%}"
        lines.append(f"| {r['round']} | {r['review'] or 'none'} | {r['apply'] or 'none'} | "
                     f"{r.get('measure') or 'none'} | {_fmt(r['value'])} | {wc} |")
    if lp.check is not None:
        lines += ["", f"Closing check {lp.check['review']}: {lp.check['value']} high points."]
    for r in out.rounds:
        if r.get("needs_person"):
            lines += ["", f"Round {r['round']}: {r['needs_person']} of the meta-reviewer's picks from {r['review']} come "
                          "from a reviewer that read the web. The loop did not apply them; they wait for a person "
                          f"(review-points {lp.doc} {r['review']})."]
    if out.stopped == "shape":
        r = out.rounds[-1]
        lines += ["", f"Round {r['round']}'s version {r['apply']} failed the shape check, so the loop ended on "
                      f"{out.best}, the best measured version."]
    tail = {"worse": " (the best round's version; the last round went the wrong way).",
            "shape": " (the best measured version)."}.get(out.stopped, ".")
    lines += ["", f"The loop ended on {out.best}{tail}", ""]
    (d / f"{out.loop_id}.md").write_text("\n".join(lines))


_LABEL = {"ai_score": "AI score", "score": "Score", "no_high_points": "High points"}


def _loop_steps(rec: dict) -> set:
    out = {str(rec[k]) for k in ("best",) if rec.get(k)}
    for r in rec.get("rounds") or []:
        out |= {str(r[k]) for k in ("review", "apply", "measure") if r.get(k)}
    if (rec.get("check") or {}).get("review"):
        out.add(str(rec["check"]["review"]))
    return out


def mark_cut(doc: str, step: str, deleted: Optional[list] = None) -> None:
    """After a prune from `step`: every loop record that lost steps gets `cut_at: <step>`, and its report a line
    saying so. `deleted` is the steps the prune removed; without it, a loop step that no longer exists counts. The
    loop's rounds stay as recorded."""
    from dockitchen.engine.steps import list_steps
    d = doc_paths(doc).recipe / "loops"
    if not d.is_dir():
        return
    gone = set(deleted) if deleted is not None else None
    alive = {s.id for s in list_steps(doc)} if gone is None else set()
    for f in sorted(d.glob("*.yaml")):
        rec = memo.safe_load(f.read_text()) or {}
        if rec.get("kind") != "loop":
            continue
        mine = _loop_steps(rec)
        lost = sort_ids(mine & gone) if gone is not None else sort_ids(mine - alive)
        if not lost:
            continue
        rec["cut_at"] = step
        f.write_text(yaml.safe_dump(rec, sort_keys=False, allow_unicode=True))
        report = doc_paths(doc).root / "loops" / f"{f.stem}.md"
        if report.exists():
            text = report.read_text().rstrip("\n")
            report.write_text(f"{text}\n\nThe loop was cut at {step}: deleting from {step} removed "
                              f"{', '.join(lost)}.\n")
