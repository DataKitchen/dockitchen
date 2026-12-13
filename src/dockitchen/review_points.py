"""`dockitchen review-points <doc> <step> [--json]`: the numbered points of a review step's latest run (Step 2.4).

    <reviewer> <number> [<severity>] [picked] <text>

One row per point, in the reviewers' order: who made it, its number in that reviewer's list, its severity (high,
medium or low; medium when untagged), whether the meta-reviewer picked it (when `meta/<step>.apply.txt` exists), and
its text on one line. Read-only. A person or an agent reads this to choose points for `apply-review`, whose body is
the chosen points' text, one per line. With --json: `step`, `doc`, `points: [{reviewer, number, severity, text,
picked}]`, `picked: [<the meta-reviewer's picked lines>]`.
"""
from __future__ import annotations

import argparse
import re

from dockitchen import jsonout


def _flat(text: str) -> str:
    return " ".join(text.split())


def _same(point: str, pick: str) -> bool:
    """The picked line is the point's text (the meta-reviewer numbers it and may shorten it)."""
    pick = re.sub(r"^\d+[.)]\s*", "", _flat(pick)).lower()
    point = point.lower()
    return bool(pick) and (pick in point or point in pick)


def read(doc: str, step: str) -> tuple[list[dict], list[str]]:
    """(points, the meta-reviewer's picked lines) of a review step's latest run."""
    from dockitchen.engine import store
    from dockitchen.engine.cli import BadInput
    from dockitchen.engine.config import doc_paths
    from dockitchen.engine.reviews import parse_points
    from dockitchen.engine.steps import list_steps
    steps = {s.id: s for s in list_steps(doc)}
    if step not in steps:
        raise BadInput(f"{doc} has no step {step}")
    if steps[step].action != "review":
        raise BadInput(f"{step} is a {steps[step].action} step, not a review")
    run = store.latest_run(doc, step)
    if run is None:
        raise BadInput(f"{step} has no run yet: run it first")
    picked = []
    f = doc_paths(doc).root / "meta" / f"{step}.apply.txt"
    if f.exists():
        picked = [ln.strip() for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()]
    points = []
    for r in sorted((run / "reviews").glob("*.md")):
        for p in parse_points(r.read_text(encoding="utf-8"), r.stem):
            text = _flat(p.text)
            points.append({"reviewer": p.reviewer, "number": p.number, "severity": p.severity, "text": text,
                           "picked": any(_same(text, k) for k in picked)})
    return points, picked


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen review-points",
                                 description="List the numbered points of a review step's latest run.")
    ap.add_argument("doc")
    ap.add_argument("step", help="a review step")
    a = ap.parse_args(argv)
    points, picked = read(a.doc, a.step)
    for p in points:
        print(f"{p['reviewer']} {p['number']} [{p['severity']}]{' picked' if p['picked'] else ''} {p['text']}")
    if not points:
        print("no points: the reviewers asked for no changes")
    jsonout.put(doc=a.doc, step=a.step, points=points, picked=picked)
    return 0
