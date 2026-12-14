"""A document's state (Step 2.5, Design call 7): one function, so the Documents status, the top bar's status and action
and the panel the canvas opens on always agree.

`state(doc)` reads, in memory, `flow_canvas.build(doc)`, `heads.yaml`, `published.json`, `recipe/lock.yaml` and the
live jobs, and writes nothing. Precedence and copy (the mockup's):

    key        word                         tone  guide
    running    by job tool (WORDS)          run   Running now. Progress is in Jobs.
    published  Published                    ok    Published. Change a paragraph and rebuild to update the page.
    changed    Changed since publish        wait  Publish again to update the page.
    picks      Waiting for your picks       wait  Next: pick review points, then rebuild.
                                                  (on a named version: Next: check the picks on the <Label> version...)
    brief      Brief only                   idle  Next: write the first draft. One model call.
    versions   <n> versions                 idle  <Label> is the picked version.
    draft      Draft ready                  ok    Next: run a review.

`picks`: `main` is a document-scope review with a finished run and no apply-review names it in `from_review`.
`changed`: the text `main` shows (for a version's publish: the version's step) is not the text the newest publish
carried (the same rendered-text hash a publish request pins). A document saved with a newer dockitchen (`lock.yaml` `saved_with`) is read-only:
no action, and the guide says to upgrade. A document that does not read is `broken` ("Can't read", `problem` says
why); `state` never raises.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

from dockitchen import __version__

WORDS = {"draft": "Drafting", "review": "Review running", "publish": "Publishing", "rebuild": "Rebuilding",
         "apply_points": "Rebuilding"}
RUNNING_WORD = "Running"
GUIDE = {
    "running": "Running now. Progress is in Jobs.",
    "published": "Published. Change a paragraph and rebuild to update the page.",
    "changed": "Publish again to update the page.",
    "picks": "Next: pick review points, then rebuild.",
    "picks_version": "Next: check the picks on the {label} version, then rebuild.",
    "brief": "Next: write the first draft. One model call.",
    "versions": "{label} is the picked version.",
    "versions_none": "Next: pick a version.",
    "draft": "Next: run a review.",
}
REBUILD_IDLE = "Edit the text, comment or switch a point first"
READ_ONLY = "Saved with dockitchen {version}. Upgrade to edit."
_RUN_NAME = re.compile(r"\d+-([a-z0-9]{1,16})-(\d{12})")
_SAVED_WITH = re.compile(r"dockitchen (\d+(?:\.\d+)*)")


@dataclass
class Action:
    key: str            # what the page runs: draft, rebuild
    label: str
    enabled: bool
    primary: bool
    title: str = ""     # the tooltip (why it is disabled)


@dataclass
class DocState:
    doc: str
    title: str
    template: str | None
    key: str
    word: str
    tone: str
    guide: str
    action: Action | None
    last_step: dict | None          # {id, label}
    words: int | None
    published: dict | None          # {target, label, url, at, path}
    changed_by: str | None
    changed_at: str | None
    saved_with: str | None
    read_only: bool
    versions: list[dict] = field(default_factory=list)     # {name, label, step, picked}
    open_on: dict = field(default_factory=lambda: {"step": None, "panel": "diagram"})
    job: dict | None = None
    problem: str | None = None


def as_json(s: DocState) -> dict:
    return asdict(s)


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


class _Unreadable(Exception):
    """A file of the document does not read: one line naming it."""


def _version(text: str) -> tuple[int, ...] | None:
    m = _SAVED_WITH.fullmatch(str(text).strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def newer_than_this(saved_with: str | None) -> bool:
    """Was the document saved by a newer dockitchen than this one? (`writer-phase1` and other old marks: no.)"""
    saved = _version(saved_with or "")
    mine = _version(f"dockitchen {re.match(r'[0-9.]*', __version__).group(0).rstrip('.')}")
    return saved is not None and mine is not None and saved > mine


def _load_yaml(p: Path, name: str):
    if not p.is_file():
        return None
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise _Unreadable(f"{name} does not parse: {' '.join(str(e).split())[:200]}") from None


def _load_json(p: Path, name: str):
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise _Unreadable(f"{name} does not parse: {' '.join(str(e).split())[:200]}") from None


def _live_jobs(live_jobs: list[dict] | None) -> list[dict]:
    if live_jobs is not None:
        return live_jobs
    from dockitchen import jobs
    from dockitchen.workspace import settings
    return [j for j in jobs.list_jobs(settings().root) if j.get("status") == "running"]


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).astimezone().isoformat(timespec="minutes")


def _last_change(root: Path) -> tuple[str | None, str | None]:
    """(who, when) of the newest run of any step; the brief's time when nothing has run."""
    best: tuple[float, str | None] | None = None
    for run in (root / "build").glob("*/runs/*"):
        if not run.is_dir():
            continue
        m = _RUN_NAME.fullmatch(run.name)
        if m:
            when = dt.datetime.strptime(m.group(2), "%y%m%d%H%M%S").replace(tzinfo=dt.timezone.utc).timestamp()
            who = m.group(1)
        else:
            when, who = run.stat().st_mtime, None
        if best is None or when > best[0]:
            best = (when, who)
    if best is None:
        seed = root / "recipe" / "seed.md"
        return None, _iso(seed.stat().st_mtime) if seed.is_file() else None
    return best[1], _iso(best[0])


def _published(recs) -> tuple[str, dict] | None:
    """The newest published.json entry: (key, record)."""
    if not isinstance(recs, dict):
        return None
    rows = [(str(k), v) for k, v in recs.items() if isinstance(v, dict)]
    return max(rows, key=lambda kv: str(kv[1].get("at", ""))) if rows else None


def _text_hash(doc: str, step: str) -> str | None:
    """The sha of the text `step`'s latest run shows (what a publish of it would carry); None without one."""
    from dockitchen.engine import store
    d = store.latest_document(doc, step)
    return store.sha(d.render()) if d is not None else None


def _picked_head(hs: dict, main: str) -> str | None:
    """The picked version: the head marked `picked: true`, else the one whose step or trail holds `main`."""
    for name, h in hs.items():
        if (h or {}).get("picked") is True:
            return str(name)
    for name, h in hs.items():
        h = h or {}
        if str(h.get("step")) == main or main in [str(x) for x in h.get("trail") or []]:
            return str(name)
    return None


def _label(hs: dict, name: str | None) -> str | None:
    return str((hs.get(name) or {}).get("label") or name) if name else None


def _broken(doc: str, problem: str) -> DocState:
    return DocState(doc=doc, title=doc, template=None, key="broken", word="Can't read", tone="wait",
                    guide=f"Can't read this document: {problem}", action=None, last_step=None, words=None,
                    published=None, changed_by=None, changed_at=None, saved_with=None, read_only=True,
                    problem=problem)


def state(doc: str, live_jobs: list[dict] | None = None, step: str | None = None) -> DocState:
    """The document's state (`step`: the step a step link names, which the canvas opens on). Never raises: a
    document that does not read is `broken`."""
    try:
        return _state(doc, live_jobs, step)
    except _Unreadable as e:
        return _broken(doc, str(e))
    except Exception as e:  # noqa: BLE001 - one broken document must not break a page
        return _broken(doc, f"{type(e).__name__}: {' '.join(str(e).split())[:200]}")


def _state(doc: str, live_jobs: list[dict] | None, step: str | None) -> DocState:
    from dockitchen import flow_canvas
    from dockitchen.engine import heads, store
    from dockitchen.engine.config import doc_paths, state_file_for
    from dockitchen.engine.steps import list_steps

    root = doc_paths(doc).root
    if not (root / "recipe" / "seed.md").is_file():
        raise _Unreadable("it has no recipe/seed.md")
    for p, name in ((state_file_for(root), state_file_for(root).name), (heads.path(root), "heads.yaml")):
        data = _load_yaml(p, name)
        if data is not None and not isinstance(data, dict):
            raise _Unreadable(f"{name} is not a mapping")
    lock = _load_yaml(root / "recipe" / "lock.yaml", "recipe/lock.yaml")
    recs = _load_json(root / "published.json", "published.json")
    saved_with = str(lock.get("saved_with")) if isinstance(lock, dict) and lock.get("saved_with") else None
    read_only = newer_than_this(saved_with)

    data = flow_canvas.build(doc)
    by_id = {s.id: s for s in list_steps(doc)}
    main = heads.main(doc)
    hs = {str(k): (v or {}) for k, v in (heads.heads(doc) or {}).items()}
    shown = heads.shown_step(doc, main)
    words = flow_canvas.words(heads.main_text(doc)) if shown != heads.SEED else None

    try:
        from dockitchen.engine import templates_lib as tl
        snap = tl.read_snapshot(doc)
        template = snap.name if snap is not None and snap.name else None
    except Exception:  # noqa: BLE001 - a broken snapshot leaves the template out
        template = None

    last_step = None
    if main != heads.SEED and main in by_id:
        row = next((r for r in data.get("timeline") or [] if r.get("step") == main), None)
        lab = (data.get("labels") or {}).get(main)
        text = row["label"] if row else (f"Step {lab}" if lab else main)
        lanes = [n for n, h in hs.items() if str(h.get("step") or "") == main]     # the version(s) this step is the head of
        if lanes:
            text += f" ({_label(hs, next((n for n in lanes if n == _picked_head(hs, main)), lanes[0]))})"
        last_step = {"id": main, "label": text}

    published = None
    changed = False
    newest = _published(recs)
    if newest is not None:
        key, rec = newest
        target = key.split("@", 1)[0]
        from dockitchen.library import publish_label
        published = {"target": target, "label": publish_label(target), "url": rec.get("url"), "at": rec.get("at"),
                     "path": rec.get("path")}
        pub = str(rec["step"]) if rec.get("step") else None
        if pub is not None:
            head = rec.get("head")
            ref = str((hs.get(str(head)) or {}).get("step") or main) if head else main
            changed = _text_hash(doc, heads.shown_step(doc, ref)) != _text_hash(doc, pub)

    picks_review = None
    st = by_id.get(main)
    if st is not None and st.action == "review" and st.scope == "document" \
            and store.latest_run(doc, main) is not None \
            and not any(s.action == "apply-review" and s.from_review == main for s in by_id.values()):
        picks_review = main
    n_picks = 0
    if picks_review:
        meta = next((n for n in data.get("nodes") or [] if n.get("id") == f"{picks_review}-pick"), None)
        n_picks = sum(1 for p in (meta or {}).get("points") or [] if p.get("picked"))

    picked = _picked_head(hs, main) if hs else None
    versions = [{"name": name, "label": _label(hs, name), "step": str(h.get("step")) if h.get("step") else None,
                 "picked": name == picked} for name, h in hs.items()]

    job = next((j for j in _live_jobs(live_jobs) if j.get("doc") == doc and j.get("status") == "running"), None)
    if job is not None:
        key, word, tone, guide = "running", WORDS.get(str(job.get("tool")), RUNNING_WORD), "run", GUIDE["running"]
    elif published is not None and not changed:
        key, word, tone, guide = "published", "Published", "ok", GUIDE["published"]
    elif published is not None:
        key, word, tone, guide = "changed", "Changed since publish", "wait", GUIDE["changed"]
    elif picks_review:
        key, word, tone = "picks", "Waiting for your picks", "wait"
        guide = GUIDE["picks_version"].format(label=_label(hs, picked)) if picked else GUIDE["picks"]
    elif shown == heads.SEED:
        key, word, tone, guide = "brief", "Brief only", "idle", GUIDE["brief"]
    elif len(hs) >= 2:
        key, word, tone = "versions", f"{len(hs)} versions", "idle"
        guide = GUIDE["versions"].format(label=_label(hs, picked)) if picked else GUIDE["versions_none"]
    else:
        key, word, tone, guide = "draft", "Draft ready", "ok", GUIDE["draft"]

    if read_only:
        action = None
        guide = READ_ONLY.format(version=saved_with.split(" ", 1)[1])
    elif key == "running":
        action = None
    elif key == "brief":
        action = Action("draft", "Write the first draft", True, True)
    elif key == "picks":
        action = Action("rebuild", f"Rebuild ({plural(n_picks, 'pick')})", True, True)
    else:
        action = Action("rebuild", "Rebuild", False, False, REBUILD_IDLE)

    if step is not None and (step == heads.SEED or step in by_id):
        open_on = {"step": step, "panel": "picks" if step in by_id and by_id[step].action == "review" else "text"}
    elif picks_review:
        open_on = {"step": picks_review, "panel": "picks"}
    elif shown != heads.SEED:
        open_on = {"step": shown, "panel": "text"}
    else:
        open_on = {"step": None, "panel": "diagram"}

    changed_by, changed_at = _last_change(root)
    return DocState(doc=doc, title=str(data.get("title") or doc), template=template, key=key, word=word, tone=tone,
                    guide=guide, action=action, last_step=last_step, words=words, published=published,
                    changed_by=changed_by, changed_at=changed_at, saved_with=saved_with, read_only=read_only,
                    versions=versions, open_on=open_on, job=job, problem=None)
