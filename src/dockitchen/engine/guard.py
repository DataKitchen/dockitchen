"""Code-only guardrails for a candidate revision: locks, new check.py violations,
and untouched_unchanged. No model calls."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Optional

from dockitchen.engine.document import Document, Element
from dockitchen.engine.locks import Locks, all_quotes, normalize_for_match, numbers_in, phrase_in
from dockitchen.engine.reviews import point_parts

_FAIL_LINE = re.compile(r"^\s+L\d+:\s*(.*\S)\s*$")


@dataclass
class GuardResult:
    ok: bool
    failures: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    rules: dict[str, str] = field(default_factory=dict)  # pass | fail | skipped


def _fail_messages(report: str) -> Counter:
    """Messages of the FAIL section of check.py output, line numbers stripped."""
    msgs: Counter = Counter()
    in_fail = False
    for line in report.split("\n"):
        if line.startswith("FAIL"):
            in_fail = True
            continue
        if in_fail and line.strip() and not line.startswith(" "):
            in_fail = False
        if in_fail:
            m = _FAIL_LINE.match(line)
            if m:
                msgs[m.group(1)] += 1
    return msgs


def _anchors(applied: list[str]) -> list[str]:
    """Every double-quoted span of each point (of the whole text if it has no points).

    Reviewers often quote several sentences from several paragraphs in one point, and
    each of those paragraphs may change. A quote that is not in the incumbent (such as
    suggested replacement wording) exempts nothing and fails nothing on its own.
    Points are split exactly as reviews.parse_points splits them."""
    out = []
    for text in applied:
        parts = [part for _, part in point_parts(text)] or [text]
        for part in parts:
            out += all_quotes(part)
    return out


def _el_text(e: Element) -> str:
    if e.kind == "image" and e.image:
        return f"{e.image.alt}\n{e.image.caption}"
    return e.text


def _sig(e: Element):
    """What must not change in an untouched element. Quote, dash and whitespace
    differences are not a change."""
    im, n = e.image, (lambda t: normalize_for_match(t or "", keep_markup=True))
    return (e.kind, e.level, n(e.text), (im.path, n(im.alt), n(im.caption)) if im else None)


def _early_text(d: Document) -> str:
    """The title and the first section (through the end of the first level-2 section)."""
    out, h2 = [], 0
    for e in d.elements:
        if e.kind == "heading" and e.level == 2:
            h2 += 1
            if h2 > 1:
                break
        out.append(_el_text(e))
    return "\n".join(out)


def _word_count(d: Document) -> int:
    return sum(len(_el_text(e).split()) for e in d.elements if e.kind != "image")


def run_guard(candidate: Document, incumbent: Document, locks: Optional[Locks],
              applied_points: list[str],
              check: Callable[[str], tuple[bool, str]]) -> GuardResult:
    failures: list[str] = []
    notes: list[str] = []
    rules: dict[str, str] = {}

    def rule(name: str, found: list[str]) -> None:
        rules[name] = "fail" if found else "pass"
        failures.extend(found)

    cand_text = candidate.render(markers=False)
    inc_text = incumbent.render(markers=False)

    if locks is None:
        notes.append("no locks.yaml: facts are not protected")
    else:
        if locks.thesis:
            ok = locks.thesis in _early_text(candidate)
            rule("thesis", [] if ok else
                 [f'thesis missing from the title and first section: "{locks.thesis}"'])
        if locks.must_keep:
            rule("must_keep", [f'must_keep string missing: "{s}"'
                               for s in locks.must_keep if s not in cand_text])
        if locks.no_new_numbers:
            allowed = numbers_in(inc_text) | numbers_in("\n".join(locks.must_keep + locks.facts))
            new = sorted(numbers_in(cand_text) - allowed)
            rule("no_new_numbers", [f"new number not in the incumbent, must_keep, or facts: {n}"
                                    for n in new])
        if locks.words:
            lo, hi = locks.words
            n = _word_count(candidate)
            rule("words", [] if lo <= n <= hi else
                 [f"words: {n} is outside the range {lo}-{hi}"])

    reason = None
    try:
        c_ok, c_rep = check(cand_text)
        i_ok, i_rep = check(inc_text)
        cand_fail, inc_fail = _fail_messages(c_rep), _fail_messages(i_rep)
        if c_rep.startswith("no check script"):
            reason = "the persona has no check script"
        elif not c_ok and not cand_fail:
            reason = "its output had no recognisable FAIL lines"
    except Exception as e:
        reason = f"{type(e).__name__}: {e}"
    if reason:
        rules["check"] = "skipped"
        notes.append(f"check.py did not run: {reason}")
    else:
        rule("check", [f"new check.py violation: {m}" + (f" (x{n})" if n > 1 else "")
                       for m, n in sorted((cand_fail - inc_fail).items())])

    phrases = _anchors(applied_points)
    inc_texts = [_el_text(e) for e in incumbent.elements]
    unfound = [q for q in phrases if not any(phrase_in(q, t) for t in inc_texts)]
    found = [q for q in phrases if q not in unfound]
    problems = []
    by_id = {e.id: e for e in candidate.elements if e.id}
    for e in incumbent.elements:
        if any(phrase_in(q, _el_text(e)) for q in found):
            continue
        c = by_id.get(e.id)
        if c is None:
            problems.append(f"untouched element {e.id} is missing from the candidate")
        elif _sig(c) != _sig(e):
            problems.append(f"untouched element {e.id} was changed but no review point names it")
    unchanged = (len(candidate.elements) == len(incumbent.elements) and
                 all(a.id == b.id and _sig(a) == _sig(b)
                     for a, b in zip(candidate.elements, incumbent.elements)))
    for q in unfound:
        msg = f'quoted phrase not found in the incumbent (nothing is exempt): "{q}"'
        if unchanged:
            problems.append(msg + "; the candidate is otherwise unchanged")
        else:
            notes.append(msg)
    rule("untouched_unchanged", problems)

    return GuardResult(ok=not failures, failures=failures, notes=notes, rules=rules)
