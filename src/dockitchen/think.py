"""Help me think: one model call on a writer's notes, before there is a document (Step 2.6, plan B17).

    dockitchen think <kind> --notes-file=<f> [--template=<t>] [--json]

`kind` is one of KINDS. The notes (the working title and the notes the New document page holds) are read from a file,
never from argv. Exactly one model call, through the workspace's default backend for the writer role (as `meta-review`
makes its one), with the kind's short prompt from the package (`data/think/<kind>.md`). `--template` adds what the
template is and who it is for (the reader the `reader` helper speaks as); `suggest-template` lists every template that
loads instead. Nothing is written to the workspace.

Prints one item per line; `--json` puts `kind` and `items`:
- `suggest-template`: at most two `{template, reason}`, only templates that exist;
- `angles`: four `{title, why}`;
- `questions`: four questions; `reader`: one paragraph; `outline`: five to seven headings.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

KINDS = ("suggest-template", "angles", "questions", "reader", "outline")
PROMPTS = Path(__file__).resolve().parent / "data" / "think"
MAX_NOTES = 60_000          # characters of notes sent to the model
LIMITS = {"suggest-template": 2, "angles": 4, "questions": 4, "reader": 1, "outline": 7}
MAX_ITEM = 600


def _template_text(name: str) -> str:
    """What a template is, for the prompt: its label, description, category and audiences."""
    from dockitchen.engine import templates_lib as tl
    try:
        t = tl.load(name)
    except tl.TemplateError as e:
        raise SystemExit(f"the template {name} does not load: {e}") from None
    lines = [f"Template: {t['label']} ({name})"]
    if t.get("description"):
        lines.append(f"What it makes: {t['description']}")
    if tl.category(t):
        lines.append(f"Category: {tl.category(t)}")
    try:
        from dockitchen import audiences
        who = audiences.for_kind(t.get("kind") or {})
    except Exception:  # noqa: BLE001 - a workspace without audiences: the reader is the template's own
        who = []
    lines.append("Its reader: " + (", ".join(who) if who else f"the reader of a {t['label'].lower()}"))
    return "\n".join(lines)


def _catalog() -> tuple[list[str], str]:
    """(every template that loads, the list for the prompt: one line each)."""
    from dockitchen.engine import templates_lib as tl
    names, lines = [], []
    for n in tl.list_templates():
        try:
            t = tl.load(n)
        except tl.TemplateError:
            continue
        names.append(n)
        cat = tl.category(t)
        lines.append(f"- {n}: {t['label']}" + (f" [{cat}]" if cat else "") +
                     (f". {t['description']}" if t.get("description") else ""))
    return names, "\n".join(lines)


def _parse(text: str):
    """The `items` of the model's JSON answer (an object, or a bare list); None when nothing parses."""
    for candidate in (text, *re.findall(r"\{.*\}|\[.*\]", text, re.S)):
        try:
            obj = json.loads(candidate.strip())
        except ValueError:
            continue
        if isinstance(obj, dict):
            obj = obj.get("items")
        if isinstance(obj, list):
            return obj
        if isinstance(obj, str):
            return [obj]
    return None


def _clip(v) -> str:
    s = " ".join(str(v).split()) if v is not None else ""
    return s if len(s) <= MAX_ITEM else s[:MAX_ITEM].rsplit(" ", 1)[0] + "…"


def _items(kind: str, raw: list, names: list[str]) -> list:
    out: list = []
    for it in raw:
        if kind == "suggest-template":
            if isinstance(it, dict) and it.get("template") in names and it["template"] not in [o["template"] for o in out]:
                out.append({"template": it["template"], "reason": _clip(it.get("reason"))})
        elif kind == "angles":
            if isinstance(it, dict) and _clip(it.get("title")):
                out.append({"title": _clip(it.get("title")), "why": _clip(it.get("why"))})
        elif isinstance(it, str) and _clip(it):
            out.append(re.sub(r"^(\d+[.)]|[-*])\s+", "", _clip(it)) if kind == "outline" else _clip(it))
    return out[:LIMITS[kind]]


def think(kind: str, notes: str, template: str | None = None) -> list:
    """The items of one model call of `kind` on `notes`. SystemExit (a one-line refusal) on a bad kind, a template
    that does not load, empty notes or an answer that does not read."""
    if kind not in KINDS:
        raise SystemExit(f"unknown kind {kind!r}; one of {', '.join(KINDS)}")
    if not notes.strip():
        raise SystemExit("there are no notes to think about: write a title or some notes first")
    from dockitchen import backends
    system = (PROMPTS / f"{kind}.md").read_text(encoding="utf-8")
    parts = [f"# The writer's notes\n\n{notes[:MAX_NOTES].strip()}\n"]
    names: list[str] = []
    if kind == "suggest-template":
        names, catalog = _catalog()
        if not names:
            raise SystemExit("this workspace has no template that loads")
        parts.append(f"\n# The templates\n\n{catalog}\n")
    elif template:
        parts.append(f"\n# What it will be\n\n{_template_text(template)}\n")
    model = backends.resolve_model("writer")
    backend, call_model = backends.backend_for(model)
    began = time.monotonic()
    out = backend.complete(system, "".join(parts), call_model)
    from dockitchen.engine import progress
    progress.model_call_done(time.monotonic() - began)
    _record_cost(out)
    raw = _parse(out.text)
    items = _items(kind, raw or [], names)
    if not items:
        raise SystemExit(f"the model's answer for {kind} could not be read; try again")
    return items


def _record_cost(out) -> None:
    """In a job (`$DOCKITCHEN_JOB_DIR`, set by the job worker), write the call's dollar cost where the worker's spend
    reads it (`<job folder>/call.md`: the same `cost:` line the runner writes), so a think job counts toward the
    monthly cap. Nothing when the backend prices no call or this is not a job; never raised."""
    import os
    folder, cost = os.environ.get("DOCKITCHEN_JOB_DIR"), getattr(out, "cost_usd", None)
    if not folder or cost is None:
        return
    try:
        from dockitchen.engine.runner import cost_line
        with (Path(folder) / "call.md").open("w", encoding="utf-8") as f:       # this run's call only
            f.write(cost_line(out) + "\n")
    except OSError:
        pass


def _line(kind: str, it) -> str:
    if kind == "suggest-template":
        return f"{it['template']}: {it['reason']}"
    if kind == "angles":
        return f"{it['title']}: {it['why']}"
    return str(it)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen think", description="One model call on your notes.")
    ap.add_argument("kind", choices=KINDS)
    ap.add_argument("--notes-file", required=True, help="the working title and notes, as text")
    ap.add_argument("--template", default=None, help="the template the document will use")
    a = ap.parse_args(argv)
    if a.template:
        from dockitchen.engine import templates_lib as tl
        if a.template not in tl.list_templates():
            raise SystemExit(f"there is no template {a.template}")
    try:
        notes = Path(a.notes_file).read_text(encoding="utf-8")
    except OSError as e:
        raise SystemExit(f"cannot read the notes file: {e.strerror or e}") from None
    items = think(a.kind, notes, a.template if a.kind != "suggest-template" else None)
    for it in items:
        print(_line(a.kind, it))
    from dockitchen import jsonout
    jsonout.put(kind=a.kind, items=items)
    return 0


if __name__ == "__main__":
    sys.exit(main())
