"""The improve loop: review, propose candidates, guard, judge, keep a winner, repeat.

Every review, candidate, guard, judge and score is an ordinary step, created with
save_step and run with run_step. The loop never moves `current` and never publishes;
it ends with a shortlist (the final incumbent and the best runner-up) that the user picks
from with `checkout`. The decisions are recorded in recipe/loops/<id>.yaml and shown
in writing/<doc>/loops/<id>.md.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Optional

import yaml

from dockitchen.engine.config import doc_paths
from dockitchen.engine.content import listing
from dockitchen.engine.locks import load_locks
from dockitchen.engine.replay import model_calls
from dockitchen.engine.reviews import Point, actionable, no_changes, parse_points, web_reviewers
from dockitchen.engine.runner import RunResult, _model, read_scores, read_verdict, run_step
from dockitchen.engine.steps import Step, new_step_path, next_step_id, save_step, validate
from dockitchen.engine.store import latest_document, latest_run

LETTERS = "ABC"
CLOSING = ("Change only the paragraphs these points quote; "
           "every other paragraph must stay word for word.")
FEWEST = "Make the fewest changes possible."
NO_LOCKS = ("no locks.yaml: facts are not protected. "
            "Run `dockitchen locks seed` and confirm it before looping.")
STOPS = ("converged", "no-winner", "small-change", "rounds", "ceiling", "error", "interrupted")
SAME_MODEL = "judge and writer use the same model; independence is reduced"


@dataclass
class ImprovePlan:
    rounds: int
    candidates: int
    reviewers: list[str]
    rubric: str
    ceiling: int
    warnings: list[str] = field(default_factory=list)
    writer_model: str = ""
    judge_model: str = ""


@dataclass
class LoopResult:
    loop_id: str
    rounds: list[dict]
    stopped: str
    incumbent: str
    runner_up: Optional[str]
    calls: int
    error: Optional[str] = None


def default_reviewers() -> list[str]:
    """Prose reviewers only. An image reviewer (`sees-images: true`) runs only when named,
    since the loop rewrites text and cannot act on design points. A web reviewer (`web: true`) too: the loop
    never applies its points (they wait for a person)."""
    from dockitchen.engine.personas import _header
    return sorted(p.stem for p in listing("personas", "reviewers/*.md")
                  if not p.read_text().lstrip().lower().startswith(("sees-images: true", "engine:"))
                  and _header(p.read_text()).get("web", "").lower() != "true")


def calls_per_round(reviewers: int, candidates: int) -> int:
    """1 incumbent score + R reviews + C candidates + 2C judge calls + C winner scores."""
    return 1 + reviewers + candidates + 2 * candidates + candidates


def plan_improve(doc: str, from_step: str, rounds: int = 3, candidates: int = 2,
                 rubric: str = "blog-post", reviewers: Optional[list[str]] = None) -> ImprovePlan:
    if rounds < 1:
        raise ValueError("rounds must be at least 1")
    if not 1 <= candidates <= len(LETTERS):
        raise ValueError(f"candidates must be 1 to {len(LETTERS)}")
    if reviewers:
        revs = list(reviewers)
    else:   # same panel as the review after a draft: audience reviewers only for their audience
        from dockitchen.engine.cli import review_panel
        revs = review_panel(doc)
    if not revs:
        raise ValueError("no reviewers: name some, or add personas/reviewers/*.md")
    if latest_document(doc, from_step) is None:
        raise ValueError(f"step {from_step} has no document yet; run it first")
    warnings = [] if load_locks(doc) is not None else [NO_LOCKS]
    # the models the loop's steps will use: none of them sets its own model
    writer_model = _model(doc, Step(id="", after=from_step, action="apply-review"))
    judge_model = _model(doc, Step(id="", after=from_step, action="judge"))
    if writer_model == judge_model:
        warnings.append(SAME_MODEL)
    return ImprovePlan(rounds=rounds, candidates=candidates, reviewers=revs, rubric=rubric,
                       ceiling=rounds * calls_per_round(len(revs), candidates),
                       warnings=warnings, writer_model=writer_model, judge_model=judge_model)


def words_changed(doc: str, before: str, after: str) -> float:
    """1 - the word-level SequenceMatcher ratio of the two rendered documents."""
    a = latest_document(doc, before).render(markers=False).split()
    b = latest_document(doc, after).render(markers=False).split()
    return round(1 - difflib.SequenceMatcher(None, a, b, autojunk=False).ratio(), 4)


def _next_loop_id(doc: str) -> str:
    d = doc_paths(doc).recipe / "loops"
    nums = [int(m.group(1)) for p in d.glob("l*.yaml") if (m := re.fullmatch(r"l(\d+)", p.stem))] \
        if d.is_dir() else []
    return f"l{max(nums, default=0) + 1:03d}"


MAX_POINTS = 5  # more than this in one pass and the writer rewrites broadly and adds length


def _limits(doc: str) -> Optional[str]:
    """The word budget and any verified facts from locks.yaml, stated up front for the writer."""
    locks = load_locks(doc)
    if locks is None:
        return None
    parts = []
    if locks.words:
        parts.append(f"Keep the whole post between {locks.words[0]} and {locks.words[1]} words.")
    if locks.facts:
        parts.append("Verified facts you may add if a point needs them: "
                     + "; ".join(locks.facts) + ". Add no other numbers or dates.")
    return " ".join(parts) or None


def _body(points: list[Point], extra: Optional[str] = None,
          limits: Optional[str] = None) -> str:
    """Numbered points (guard anchors on each point's first quote), then the closing rule.

    Extra instructions and limits go before the points, so a quote in them is never taken as an anchor.
    """
    points = points[:MAX_POINTS]
    head = [x for x in (limits, extra) if x]
    lines = ["\n".join(head), ""] if head else []
    lines += [f"{i}. [{p.severity}] {p.text}" for i, p in enumerate(points, 1)]
    return "\n".join(lines + ["", CLOSING]) + "\n"


def _lowest(scores: Optional[dict]) -> Optional[str]:
    if not scores or not scores.get("criteria"):
        return None
    name, v = min(scores["criteria"].items(), key=lambda kv: kv[1]["score"])
    why = str(v.get("why") or "").strip().rstrip(".")
    return f"Also improve {name}: {why}." if why else f"Also improve {name}."


class _Ceiling(Exception):
    pass


class _Loop:
    def __init__(self, doc: str, backend, plan: ImprovePlan, loop_id: str):
        self.doc, self.backend, self.plan, self.loop_id = doc, backend, plan, loop_id
        self.planned = 0   # model calls committed to, checked against the ceiling
        self.calls = 0     # model calls actually made

    def run(self, after: str, action: str, slug: str, **kw) -> RunResult:
        """Create a step after `after` and run it, unless its calls would pass the ceiling."""
        st = Step(id="", after=after, action=action, scope="document", **kw)
        need = model_calls(st)
        if self.planned + need > self.plan.ceiling:
            raise _Ceiling()
        errs = validate(st)
        if errs:
            raise ValueError(f"improve built an invalid {action} step: {'; '.join(errs)}")
        st.id = next_step_id(self.doc)
        st.path = new_step_path(self.doc, st.id, f"{self.loop_id}-{slug}")
        save_step(st)
        self.planned += need
        res = run_step(self.doc, st.id, self.backend)
        self.calls += res.calls
        return res


def _stop(res: RunResult) -> Optional[str]:
    return res.stop.reason if res.stop else None


def _detail(res: RunResult) -> Optional[str]:
    return res.stop.detail if res.stop else None


def _stops(cands: dict, part) -> str:
    return "; ".join(f"{k}: {part(c)['stop']}: {part(c)['detail']}" for k, c in cands.items())


def _round(lp: _Loop, n: int, inc: str, rec: dict,
           carried: Optional[dict] = None) -> Optional[str]:
    """One round. Fills `rec`; returns the kept candidate step, or None.

    Hitting the ceiling is not an error: it is recorded in rec["ceiling"] and the round
    is finished with the winners judged so far (an unscored winner ranks last).
    `carried` is the score of the winner kept last round; it is reused as this round's
    incumbent score instead of scoring the same document again. If no reviewer completes,
    every candidate stops, or every judge that ran stops, rec["error"] is set and the round
    ends there."""
    plan, doc = lp.plan, lp.doc
    rubric = {"rubric": plan.rubric}
    cands: dict[str, dict] = {}
    rec["candidates"] = cands
    try:
        if carried and carried.get("total") is not None:
            inc_scores = read_scores(doc, carried["step"])
            rec["score"] = {"step": carried["step"], "total": carried["total"],
                            "stop": None, "reused": True}
        else:
            res = lp.run(inc, "score", f"r{n}-score", extra=dict(rubric))
            inc_scores = read_scores(doc, res.step_id) if not res.stop else None
            rec["score"] = {"step": res.step_id, "total": (inc_scores or {}).get("total"),
                            "stop": _stop(res)}

        rec["reviews"] = []
        points: list[Point] = []
        first_review = None
        for name in plan.reviewers:
            res = lp.run(inc, "review", f"r{n}-review-{name.split('/')[-1]}", reviewers=[name])
            entry = {"reviewer": name, "step": res.step_id, "stop": _stop(res),
                     "detail": _detail(res)}
            if res.stop:
                entry["note"] = f"stopped ({res.stop.reason}); counted as no points"
            else:
                run = latest_run(doc, res.step_id)
                text = "".join(p.read_text() for p in sorted((run / "reviews").glob("*.md")))
                got = parse_points(text, name)
                if web_reviewers(run):    # it read the web: the loop never applies its points; a person picks them
                    entry.update(needs_person=True, points=[{"severity": p.severity, "quote": p.quote} for p in got],
                                 note="read the web: its points wait for a person, the loop does not apply them")
                    rec["reviews"].append(entry)
                    continue
                if not got and not no_changes(text):
                    # prose with no point is a reviewer output error, never convergence
                    entry.update(stop="no-points",
                                 detail="the review has no numbered or bulleted point and "
                                        "does not say No changes needed",
                                 note="stopped (no-points); counted as no points")
                    rec["reviews"].append(entry)
                    continue
                first_review = first_review or res.step_id
                entry["points"] = [{"severity": p.severity, "quote": p.quote} for p in got]
                points += actionable(got)
            rec["reviews"].append(entry)
        rec["actionable"] = len(points)
        if first_review is None:
            rec["error"] = "no reviewer completed: " + "; ".join(
                f"{e['reviewer']}: {e['stop']}: {e['detail']}" for e in rec["reviews"])
            return None
        if not points:
            rec["converged"] = True
            return None

        points.sort(key=lambda p: p.severity != "high")  # high first, stable otherwise
        high = [p for p in points if p.severity == "high"]
        limits = _limits(lp.doc)
        briefs = {"A": _body(points, limits=limits),
                  "B": _body(high or points, _lowest(inc_scores), limits),
                  "C": _body(high or points, FEWEST, limits)}
        if briefs["B"] == briefs["A"]:  # no score and no high points: B must still differ
            briefs["B"] = briefs["C"]
        for letter in LETTERS[:plan.candidates]:
            res = lp.run(inc, "apply-review", f"r{n}-candidate-{letter.lower()}",
                         from_review=first_review, body=briefs[letter])
            cands[letter] = {"step": res.step_id, "stop": _stop(res), "detail": _detail(res)}
        if all(c["stop"] for c in cands.values()):
            rec["error"] = "every candidate stopped: " + _stops(cands, lambda c: c)
            return None

        for letter, c in cands.items():
            if c["stop"]:
                continue
            res = lp.run(c["step"], "guard", f"r{n}-guard-{letter.lower()}", against=inc)
            c["guard"] = {"step": res.step_id, "ok": res.stop is None,
                          "stop": _stop(res), "detail": _detail(res)}

        for letter, c in cands.items():
            if not c.get("guard", {}).get("ok"):
                continue
            res = lp.run(c["guard"]["step"], "judge", f"r{n}-judge-{letter.lower()}",
                         against=inc, extra=dict(rubric))
            v = read_verdict(doc, res.step_id) if not res.stop else None
            c["judge"] = {"step": res.step_id, "stop": _stop(res), "detail": _detail(res)}
            c["verdict"] = "candidate" if v and v.get("candidate_wins") else "incumbent"
        judged = {k: c for k, c in cands.items() if "judge" in c}
        if judged and all(c["judge"]["stop"] for c in judged.values()):
            rec["error"] = "every judge stopped: " + _stops(judged, lambda c: c["judge"])
            return None

        for letter, c in cands.items():
            if c.get("verdict") != "candidate":
                continue
            res = lp.run(c["step"], "score", f"r{n}-score-{letter.lower()}", extra=dict(rubric))
            s = read_scores(doc, res.step_id) if not res.stop else None
            c["score"] = {"step": res.step_id, "total": (s or {}).get("total"),
                          "stop": _stop(res)}
    except _Ceiling:
        rec["ceiling"] = True

    winners = [(letter, c) for letter, c in cands.items() if c.get("verdict") == "candidate"]
    if not winners:
        rec["winner"] = None
        return None
    # highest total first; a winner without a score ranks last; then the candidate letter
    def rank(item):
        total = (item[1].get("score") or {}).get("total")
        return (0 if total is not None else 1, -(total or 0), item[0])
    letter, best = sorted(winners, key=rank)[0]
    rec["winner"] = letter
    rec["kept"] = best["step"]
    for _, c in winners:
        c["words_changed"] = words_changed(doc, inc, c["step"])
    rec["words_changed"] = best["words_changed"]
    return best["step"]


def run_improve(doc: str, from_step: str, backend, rounds: int = 3, candidates: int = 2,
                rubric: str = "blog-post", reviewers: Optional[list[str]] = None,
                min_change: float = 0.02, ceiling: Optional[int] = None) -> LoopResult:
    """Run the loop. `ceiling` overrides the plan's model-call ceiling when given.

    The record and report are always written, even when a step raises: then the loop
    stops with "error", both files name the exception, and the exception is re-raised.
    Ctrl-C (KeyboardInterrupt) is the same, except the loop stops with "interrupted".
    """
    plan = plan_improve(doc, from_step, rounds, candidates, rubric, reviewers)
    if ceiling is not None:
        plan.ceiling = ceiling
    lp = _Loop(doc, backend, plan, _next_loop_id(doc))
    inc, displaced, losers = from_step, [], []
    no_wins, stopped, error = 0, "rounds", None
    carried: Optional[dict] = None
    recs: list[dict] = []
    try:
        for n in range(1, plan.rounds + 1):
            rec: dict = {"round": n, "incumbent": inc}
            recs.append(rec)
            before = lp.calls
            try:
                kept = _round(lp, n, inc, rec, carried)
            finally:
                rec["calls"] = lp.calls - before
            for letter, c in rec["candidates"].items():
                total = (c.get("score") or {}).get("total")
                if c.get("verdict") == "candidate" and c["step"] != kept and total is not None:
                    losers.append((total, n, letter, c["step"]))
            carried = None
            if kept:
                displaced.append(inc)
                inc = kept
                carried = next(c.get("score") for c in rec["candidates"].values()
                               if c["step"] == kept)
            if rec.get("error"):
                stopped, error = "error", rec["error"]
                break
            if rec.get("ceiling"):
                stopped = "ceiling"
                break
            if rec.get("converged"):
                stopped = "converged"
                break
            if kept:
                no_wins = 0
                if rec["words_changed"] < min_change:
                    stopped = "small-change"
                    break
            else:
                no_wins += 1
                if no_wins >= 2:
                    stopped = "no-winner"
                    break
    except BaseException as e:
        if isinstance(e, KeyboardInterrupt):
            stopped, error = "interrupted", "interrupted (KeyboardInterrupt)"
            if recs:
                recs[-1]["interrupted"] = True
        else:
            stopped, error = "error", f"{type(e).__name__}: {e}"
            if recs:
                recs[-1]["error"] = error
        try:
            e.loop_id = lp.loop_id  # for the CLI, which names the report
        except AttributeError:
            pass
        raise
    finally:
        if losers:
            runner_up = sorted(losers, key=lambda x: (-x[0], -x[1], x[2]))[0][3]
        else:
            runner_up = displaced[-1] if displaced else from_step
        result = LoopResult(lp.loop_id, recs, stopped, inc, runner_up, lp.calls, error)
        _write_record(doc, from_step, plan, min_change, result)
        _write_report(doc, from_step, plan, result)
    return result


def _write_record(doc: str, start: str, plan: ImprovePlan, min_change: float,
                  res: LoopResult) -> None:
    d = doc_paths(doc).recipe / "loops"
    d.mkdir(parents=True, exist_ok=True)
    rec = {"loop": res.loop_id, "doc": doc, "start": start,
           "params": {"rounds": plan.rounds, "candidates": plan.candidates,
                      "rubric": plan.rubric, "reviewers": list(plan.reviewers),
                      "min_change": min_change, "ceiling": plan.ceiling},
           "warnings": list(plan.warnings),
           "rounds": res.rounds, "stopped": res.stopped, "incumbent": res.incumbent,
           "runner_up": res.runner_up, "calls": res.calls, "error": res.error}
    (d / f"{res.loop_id}.yaml").write_text(yaml.safe_dump(rec, sort_keys=False))


def _cell(c: dict, part: str) -> str:
    if part == "guard":
        if c.get("stop"):
            return f"stopped ({c['stop']})"
        g = c.get("guard")
        return "not run" if g is None else "pass" if g["ok"] else "fail"
    if part == "judge":
        j = c.get("judge")
        if j is None:
            return "not run"
        if j["stop"]:
            return f"incumbent ({j['stop']})"
        return "candidate wins" if c["verdict"] == "candidate" else "incumbent wins"
    return ""


def _write_report(doc: str, start: str, plan: ImprovePlan, res: LoopResult) -> None:
    d = doc_paths(doc).root / "loops"
    d.mkdir(parents=True, exist_ok=True)
    out = [f"# Loop {res.loop_id}: {doc} from {start}", "",
           f"Rubric {plan.rubric}. Up to {plan.rounds} rounds, {plan.candidates} candidates, "
           f"reviewers {', '.join(plan.reviewers)}.",
           f"Calls: {res.calls} spent of a {plan.ceiling} ceiling. Stopped: {res.stopped}.", ""]
    if res.error:
        out += [f"Error: {res.error}", ""]
    out += [f"Warning: {w}" for w in plan.warnings] + ([""] if plan.warnings else [])
    out += ["| Round | Incumbent | Score | Points | Candidates | Guard | Judge | Winner "
            "| Words changed | Calls |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in res.rounds:
        score = (r.get("score") or {}).get("total")
        cands = r.get("candidates") or {}
        cand_txt = ", ".join(f"{k} {c['step']}" for k, c in cands.items()) or "none"
        guard_txt = ", ".join(f"{k} {_cell(c, 'guard')}" for k, c in cands.items()) or "none"
        judge_txt = ", ".join(f"{k} {_cell(c, 'judge')}" for k, c in cands.items()) or "none"
        if r.get("winner"):
            w = cands[r["winner"]]
            total = (w.get("score") or {}).get("total")
            win_txt = f"{r['winner']} {w['step']} (score {total if total is not None else 'none'})"
            words = f"{r['words_changed']:.1%}"
        else:
            win_txt = ("interrupted" if r.get("interrupted") else
                       "error" if r.get("error") else
                       "converged" if r.get("converged") else "none")
            words = "none"
        if r.get("ceiling"):
            win_txt += ", ceiling reached"
        halted = [e["reviewer"] for e in r.get("reviews", []) if e["stop"]]
        waiting = [e["reviewer"] for e in r.get("reviews", []) if e.get("needs_person") and e.get("points")]
        pts = f"{r.get('actionable', 'none')}" + (
            f" ({', '.join(halted)} stopped)" if halted else "") + (
            f" ({', '.join(waiting)}: read the web, its points wait for a person)" if waiting else "")
        if (r.get("score") or {}).get("reused"):
            score = f"{score} (reused)"
        out.append(f"| {r['round']} | {r['incumbent']} | "
                   f"{score if score is not None else 'none'} | {pts} | "
                   f"{cand_txt} | {guard_txt} | {judge_txt} | {win_txt} | {words} | "
                   f"{r.get('calls', 0)} |")
    out += ["", "## Shortlist", "",
            f"- Final incumbent: {res.incumbent}",
            f"- Runner-up: {res.runner_up}", "",
            "The loop left `current` where it was. Pick one with "
            f"`dockitchen checkout {doc} <step>`.", ""]
    (d / f"{res.loop_id}.md").write_text("\n".join(out))
