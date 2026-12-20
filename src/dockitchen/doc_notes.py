"""A document's notes as its Notes view and the canvas's Notes card show them (Step 2.6, plan B17, Task 48c).

The notes are the document's template inputs (`recipe/inputs.yaml`), mapped onto two fields by
`app.notes_inputs.title_and_notes_keys`: the first input is the title, `brief` (or the first other text input) the
notes. Everything here reads; `dockitchen set-inputs` is what writes them.

`changed`: the seed's sha differs from the one the first draft step recorded, the same test `flow_canvas` uses for
`stale_from` (it dashes the steps "made with the earlier brief"), so the card, the Notes view and the canvas agree.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from dockitchen.engine import memo

EXCERPT = 140
_ANGLE = re.compile(r"^\s*Angle:\s*(.+?)\s*$", re.M)
_RUN_NAME = re.compile(r"\d+-([a-z0-9]{1,16})-(\d{12})")


def _root(doc: str) -> Path:
    from dockitchen.engine.config import doc_paths
    return doc_paths(doc).root


def fields(doc: str) -> dict:
    """{title, notes, template, template_label, template_detail, notes_key, title_key} from the document's inputs and
    its template snapshot. A document with no snapshot or no inputs gives empty strings and None keys."""
    from dockitchen.app.notes_inputs import title_and_notes_keys
    from dockitchen.engine import templates_lib as tl
    snap = tl.read_snapshot(doc)
    f = _root(doc) / "recipe" / "inputs.yaml"
    inputs = (memo.safe_load(f.read_text(encoding="utf-8")) or {}) if f.is_file() else {}
    inputs = inputs if isinstance(inputs, dict) else {}
    template = snap.template if snap is not None else {}
    title_key, notes_key = title_and_notes_keys(template)
    text = lambda k: "" if k is None else _text(inputs.get(k))      # noqa: E731
    return {"title": text(title_key), "notes": text(notes_key), "title_key": title_key, "notes_key": notes_key,
            "template": snap.name if snap is not None else None,
            "template_label": snap.label if snap is not None else None,
            "template_detail": str(template.get("description") or "") if snap is not None else ""}


def _text(v) -> str:
    if isinstance(v, list):
        return "\n".join(str(x) for x in v)
    return "" if v is None else str(v)


def _first_draft(doc: str) -> tuple[dict | None, Path | None, dict]:
    """(the first step on today's path that reads the seed, its committed run, the inputs that run recorded)."""
    from dockitchen import flow_canvas
    from dockitchen.engine import store
    steps, _cfg = flow_canvas.steps_in_order(_root(doc))
    for st in steps:
        if st.get("after") != "seed":
            continue
        run = store.latest_run(doc, st["id"])
        if run is None:
            return st, None, {}
        f = run / "inputs.yaml"
        recorded = (memo.safe_load(f.read_text()) or {}) if f.is_file() else {}
        return st, run, recorded if isinstance(recorded, dict) else {}
    return None, None, {}


def changed(doc: str) -> bool:
    """Has the seed changed since the first draft was made from it? (flow_canvas's `stale_from` test.)"""
    from dockitchen import flow_canvas
    _st, run, recorded = _first_draft(doc)
    seed = _root(doc) / "recipe" / "seed.md"
    return bool(run is not None and recorded.get("seed") and seed.is_file()
                and recorded["seed"] != flow_canvas.sha(seed))


def stale_steps(doc: str) -> int:
    """How many steps a seed replay would rerun because they are out of date now."""
    from dockitchen.engine.replay import plan_stale
    try:
        return len(plan_stale(doc, "seed").steps)
    except Exception:  # noqa: BLE001 - a graph that cannot be read has nothing to count
        return 0


def _when(run: Path) -> str:
    m = _RUN_NAME.fullmatch(run.name)
    t = (dt.datetime.strptime(m.group(2), "%y%m%d%H%M%S").replace(tzinfo=dt.timezone.utc) if m
         else dt.datetime.fromtimestamp(run.stat().st_mtime, dt.timezone.utc))
    return t.astimezone().isoformat(timespec="minutes")


def _line_counts(doc: str) -> tuple[int, int]:
    """(versions of the document on today's path: steps whose run made a draft, the last review's reviewer count)."""
    from dockitchen import flow_canvas
    from dockitchen.engine import store
    steps, _cfg = flow_canvas.steps_in_order(_root(doc))
    versions, reviewers = 0, 0
    for st in steps:
        run = store.latest_run(doc, st["id"])
        if run is None:
            break
        if (run / "document.md").is_file():
            versions += 1
        if st.get("action") == "review" and (run / "reviews").is_dir():
            reviewers = len(list((run / "reviews").glob("*.md")))
    return versions, reviewers


def summary(doc: str) -> dict:
    """The Notes view's data (`GET /api/docs/{doc}/notes`)."""
    f = fields(doc)
    _st, run, _rec = _first_draft(doc)
    versions, reviewers = _line_counts(doc)
    return {"title": f["title"], "notes": f["notes"], "template": f["template"], "template_label": f["template_label"],
            "template_detail": f["template_detail"], "drafted": run is not None,
            "drafted_at": _when(run) if run is not None else None, "reviewers": reviewers, "version": versions,
            "changed": changed(doc), "stale_steps": stale_steps(doc)}


def card(doc: str) -> dict:
    """The canvas's Notes card (data.json `notes`): the title, the notes' first ~140 characters, the template, the
    picked angle (an "Angle:" line in the notes), and whether they changed since the first draft."""
    f = fields(doc)
    flat = " ".join(_ANGLE.sub("", f["notes"]).split())
    excerpt = flat if len(flat) <= EXCERPT else flat[:EXCERPT].rsplit(" ", 1)[0].rstrip(",.;:") + "…"
    angle = _ANGLE.search(f["notes"])
    is_changed = changed(doc)
    return {"title": f["title"], "excerpt": excerpt, "template": f["template"], "template_label": f["template_label"],
            "angle": angle.group(1) if angle else "", "changed": is_changed,
            "stale_steps": stale_steps(doc) if is_changed else 0}
