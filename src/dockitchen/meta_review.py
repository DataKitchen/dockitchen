"""Meta-review: have the meta-reviewer persona pick which review points to apply.

    dockitchen meta-review <doc> <review-step> [--model M]

Reads the seed, the document the review step saw, and that step's latest reviews.
Writes writing/<doc>/meta/<step>.md (the full decision) and
writing/<doc>/meta/<step>.apply.txt (the picked points, for
`apply-review --body-file`). One model call. A pick that names a point of a
reviewer that read the web (`web: true`) is not applied on its own: it goes to
writing/<doc>/meta/<step>.held.txt and waits for a person.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

from dockitchen import backends  # noqa: E402
from dockitchen.engine import store  # noqa: E402
from dockitchen.engine.config import doc_paths  # noqa: E402
from dockitchen.engine.content import find  # noqa: E402


def review_heading(reviewer: str, web: bool | str = False) -> str:
    """The heading of one reviewer's points in the prompt: its short label (workspace reviewer_labels), then its name;
    a reviewer that read the web (`web` True or "web") or came from a pack (`web` "pack:<name>") is marked untrusted."""
    from dockitchen.library import reviewer_label
    from dockitchen.engine.reviews import mark
    source = "web" if web is True else str(web or "")
    return f"## {reviewer_label(reviewer)} ({reviewer})" + (f" ({mark(source)})" if source else "")


def _persona(ref: str = "judges/meta-reviewer") -> Path:
    return find("personas", f"{ref}.md")


def settings(doc: str) -> dict:
    """persona, model, priorities file, max_picks and auto: the template's review.meta from the document's snapshot
    (writing/<doc>/recipe/template/) over workspace.meta_defaults(). A pack name reads the document's snapshot first
    (packs.reading), so a pack update or remove never changes a document's meta-review."""
    from dockitchen import packs
    with packs.reading(doc):
        return _settings(doc)


def _settings(doc: str) -> dict:
    from dockitchen.workspace import meta_defaults
    out = meta_defaults()
    from dockitchen.engine.templates_lib import read_snapshot
    snap = read_snapshot(doc)
    if snap is not None:
        out.update({k: v for k, v in snap.meta.items() if v is not None})
        out["priorities_text"] = snap.part(out.get("priorities"))
    return out


def system_prompt(doc: str) -> tuple[str, dict]:
    """The meta-reviewer's system prompt: the persona, then the template's priorities and its cap on picks. A pack
    persona is the document's snapshot of it (packs.reading)."""
    from dockitchen import packs
    with packs.reading(doc):
        s = settings(doc)
        text = _persona(s["persona"]).read_text()
    if s.get("priorities_text", "").strip():
        text = text.rstrip() + "\n\n# Priorities for this kind of document (from its template)\n\n" + s["priorities_text"].strip() + "\n"
    if s.get("max_picks"):
        text = text.rstrip() + f"\n\nPick at most {int(s['max_picks'])} points.\n"
    return text, s


def latest_run(doc: str, step: str) -> Path:
    """The step's committed run (build/<step>/latest), never a stopped attempt."""
    run = store.latest_run(doc, step)
    if run is None:
        raise SystemExit(f"no committed run for {step}")
    return run


def parse_picks(block: str) -> list[str]:
    """One line per picked point. A point is a numbered line plus every line after it (continuation
    paragraphs, sub-bullets) up to the next numbered line; all of it is kept, joined with spaces."""
    picks: list[list[str]] = []
    for ln in block.splitlines():
        if re.match(r"\s*\d+\.\s", ln) and not ln.startswith((" ", "\t")):
            picks.append([ln.strip()])
        elif picks and ln.strip():
            bullet = re.match(r"\s*[-*]\s+", ln)
            text = re.sub(r"^[-*]\s+", "", ln.strip())
            picks[-1].append(("; " if bullet and len(picks[-1]) > 1 else " ") + text)
    return ["".join(p) for p in picks]


def pick(doc: str, step: str, model: str | None = None, backend=None):
    """Run the meta-reviewer on a review step's latest reviews. Returns (picked lines, decision path).
    Writes writing/<doc>/meta/<step>.md, <step>.apply.txt and <step>.prompt.md (the prompt, so a meta-review can be
    replayed and checked). One model call. Persona, model, priorities and max picks come from the template; a pack's
    persona and parts are the document's snapshot of them (packs.reading)."""
    from dockitchen import packs
    with packs.reading(doc):
        return _pick(doc, step, model, backend)


def _pick(doc: str, step: str, model: str | None, backend):
    doc_dir = doc_paths(doc).root
    run = latest_run(doc, step)
    reviews = sorted((run / "reviews").glob("*.md"))
    if not reviews:
        raise SystemExit(f"{run} has no reviews")
    from dockitchen.engine import heads
    document = (run / "document.md").read_text() if (run / "document.md").exists() else heads.main_text(doc)
    parts = ["# Brief (seed)\n", (doc_dir / "recipe/seed.md").read_text(),
             "\n\n# Document\n", document, "\n\n# Reviews\n"]
    from dockitchen.engine.reviews import parse_points, untrusted_reviewers, web_reviewers
    untrusted = untrusted_reviewers(run)    # the web's and (0.7) packs' reviewers: marked untrusted in the prompt
    for r in reviews:
        parts.append(f"\n{review_heading(r.stem, untrusted.get(r.stem, False))}\n\n{r.read_text().strip()}\n")
    system, s = system_prompt(doc)
    model = model or s["model"]
    user = "".join(parts)
    meta = doc_dir / "meta"
    meta.mkdir(exist_ok=True)
    (meta / f"{step}.prompt.md").write_text(f"---\nmodel: {model}\npersona: {s['persona']}\n---\n# System\n\n{system}\n\n# User\n\n{user}")
    if backend is None:          # no CLI backend handed in: the one the model string names
        backend, call_model = backends.backend_for(model)
    else:
        call_model = model
    from dockitchen.engine import progress      # a job's phase and progress lines on stderr; recorded nowhere
    progress.phase("meta", "Choosing points")
    began = time.monotonic()
    out = backend.complete(system, user, call_model)
    progress.model_call_done(getattr(out, "duration_s", 0) or (time.monotonic() - began))
    (meta / f"{step}.md").write_text(out.text.strip() + "\n")
    m = re.search(r"##\s*Apply\s*\n(.*?)(?:\n##\s*Rejected|\Z)", out.text, re.S)
    picks = parse_picks(m.group(1) if m else "")
    # A web reviewer's points are never applied on their own: a pick that names one waits in
    # <step>.held.txt for a person; apply.txt, which every automatic path applies, keeps only the rest. A pack
    # reviewer's points are suggestions (marked untrusted in the prompt and in review_points), not held.
    from dockitchen.review_points import _flat, needs_person
    web = web_reviewers(run)
    points = [(r.stem, _flat(p.text)) for r in reviews for p in parse_points(r.read_text(), r.stem)]
    waiting = [p for p in picks if needs_person(p, web, points)]
    picks = [p for p in picks if p not in waiting]
    (meta / f"{step}.apply.txt").write_text("\n".join(picks) + ("\n" if picks else ""))
    held = meta / f"{step}.held.txt"
    if waiting:
        held.write_text("\n".join(waiting) + "\n")
    else:
        held.unlink(missing_ok=True)
    return picks, meta / f"{step}.md"


def print_held(doc: str, step: str) -> int:
    """Say how many of the meta-reviewer's picks wait for a person (a web reviewer's points); returns that number."""
    from dockitchen.review_points import held
    n = len(held(doc, step))
    if n:
        print(f"{n} picked point{'s' if n != 1 else ''} from a reviewer that read the web wait{'s' if n == 1 else ''} "
              f"for a person: review-points {doc} {step}, then apply-review with the ones you choose")
    return n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("doc")
    ap.add_argument("step")
    ap.add_argument("--model", default=None, help="default: the template's meta-review model, else the meta-review role's")
    a = ap.parse_args(argv)
    picks, path = pick(a.doc, a.step, a.model)
    print(f"{len(picks)} points picked -> {path.with_suffix('').as_posix()}.apply.txt")
    print_held(a.doc, a.step)
    from dockitchen import jsonout
    from dockitchen.review_points import held
    jsonout.put(picks=picks, path=f"{path.with_suffix('').as_posix()}.apply.txt", held=held(a.doc, a.step))
    return 0


if __name__ == "__main__":
    sys.exit(main())
