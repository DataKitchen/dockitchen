"""Step files: one Markdown file (YAML front matter + body) per step, and where each person is (engine/heads.py)."""
from __future__ import annotations

import copy
import dataclasses
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml

from dockitchen.engine import ids, memo
from dockitchen.engine.config import doc_paths

ACTIONS = ["draft", "revise", "rewrite", "review", "apply-review", "edit", "python", "publish",
           "guard", "score", "judge", "plugin", "revert", "human-review"]
# Steps a replay, a rebuild or a stale check never runs again: a publish, and a person's answer to a review request
# (human_review.py, 0.7), which is that person's yes on that text only
NO_REPLAY = ("publish", "human-review")
SCOPES = ["title", "heading", "paragraph", "image", "subsection", "section", "document",
          "paragraphs"]     # paragraphs: a batch edit (0.7, engine/edits.py)
KEY_ORDER = ["id", "after", "action", "scope", "target", "persona", "model", "reviewers",
             "from_review", "run", "reproducible", "position", "publisher", "backend", "base", "against", "plugin"]
_HEADING = (re.compile(r"h:\S+|section:[a-z0-9-]+"), "h:<slug>, h:<section>.<slug> or section:<slug> (a role)")
TARGET_FORMS = {
    "title": (re.compile(r"t\d*"), "t"),
    "heading": _HEADING,
    "section": _HEADING,
    "subsection": _HEADING,
    "paragraph": (re.compile(r"p\d+|img:\S+\.(caption|alt)|first-paragraph"),
                  "p<n>, img:<name>.caption, img:<name>.alt or first-paragraph"),
    "image": (re.compile(r"img:\S+"), "img:<name>"),
    "paragraphs": (re.compile(r"(?:p\d+|img:[^,\s]+)(?:,(?:p\d+|img:[^,\s]+))*"),
                   "p<n> and img:<name> ids joined by commas (a batch edit)"),
}
POSITION_RE = re.compile(r"start|end|after:h:\S+")
# Writing steps made after 0.2.8 record `placeholders: true`: only they get the image rule in their prompt and the
# placeholder clean-up, so a step recorded before replays byte-for-byte (check-replay compares prompt.md) (2026-12-14)
PLACEHOLDER_ACTIONS = frozenset({"draft", "revise", "rewrite", "apply-review"})
# Steps made after 0.7.3 that write text record `whole_code: true`: a code block in their output is one paragraph. An
# older step's output is still split at the blank lines in it, so its replay gives the same ids (document.py).
WHOLE_CODE_ACTIONS = PLACEHOLDER_ACTIONS | {"edit", "python", "plugin"}


@dataclass
class Step:
    id: str
    after: str
    action: str
    scope: str = "document"
    target: Optional[str] = None
    persona: Optional[str] = None
    model: Optional[str] = None
    reviewers: list[str] = field(default_factory=list)
    from_review: Optional[str] = None
    run: Optional[str] = None
    reproducible: bool = True
    position: Optional[str] = None
    publisher: Optional[str] = None
    backend: Optional[str] = None
    base: Optional[str] = None
    against: Optional[str] = None
    plugin: Optional[str] = None      # action plugin: the step plugin's name (front matter `params:`, `secrets:` are extra)
    body: str = ""
    path: Optional[Path] = None
    extra: dict = field(default_factory=dict)


def whole_code(step: Step) -> bool:
    return bool(step.extra.get("whole_code"))


def _empty(v) -> bool:
    return v is None or v == "" or v == []


def load_step(path: Path) -> Step:
    text = Path(path).read_text()
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    if not m:
        raise ValueError(f"{path}: missing YAML front matter")
    meta = memo.safe_load(m.group(1)) or {}
    kw = {k: meta[k] for k in KEY_ORDER if k in meta}
    for k in ("id", "after", "target", "from_review", "base", "against", "plugin"):
        if k in kw and kw[k] is not None:
            kw[k] = str(kw[k])
    extra = {k: v for k, v in meta.items() if k not in KEY_ORDER}
    return Step(**kw, body=m.group(2), path=Path(path), extra=extra)


def save_step(step: Step) -> None:
    if step.path is None:
        raise ValueError(f"step {step.id} has no path")
    if ids.is_new_id(step.id) and not step.path.exists() and "by" not in step.extra:
        step.extra["by"] = made_by()      # a new step only: an old step's file is never rewritten for it
    if step.action in PLACEHOLDER_ACTIONS and not step.path.exists() and "placeholders" not in step.extra:
        step.extra["placeholders"] = True     # a new file only (every way a step is made comes here); never an old one
    if step.action in WHOLE_CODE_ACTIONS and not step.path.exists() and "whole_code" not in step.extra:
        step.extra["whole_code"] = True
    meta = {}
    for k in KEY_ORDER:
        v = getattr(step, k)
        if _empty(v) or (k == "reproducible" and v is True):
            continue
        meta[k] = v
    meta.update(step.extra)
    front = yaml.safe_dump(meta, sort_keys=False, default_flow_style=False).rstrip("\n")
    step.path.parent.mkdir(parents=True, exist_ok=True)
    step.path.write_text(f"---\n{front}\n---\n{step.body}")
    memo.forget("steps")


def made_by() -> str:
    """The `by:` of a new step: the user, plus `(for <$DOCKITCHEN_REQUESTED_BY>)` when someone asked for it."""
    from dockitchen.gitsync import ENV_REQUESTED_BY
    from dockitchen.identity import user
    who, asked = user(), (os.environ.get(ENV_REQUESTED_BY) or "").strip()
    return f"{who} (for {asked})" if asked else who


def new_step_path(doc: str, id: str, slug: str) -> Path:
    return doc_paths(doc).steps_dir / f"{id}-{slug}.md"


def _fresh(step: Step) -> Step:
    """A copy of `step` as `load_step` would make it again: the caller may change it."""
    return dataclasses.replace(step, **{f.name: copy.deepcopy(v) for f in _FIELDS
                                        if not isinstance(v := getattr(step, f.name), _IMMUTABLE)})


_FIELDS = dataclasses.fields(Step)
_IMMUTABLE = (str, int, float, bool, type(None), Path)


def list_steps(doc: str) -> list[Step]:
    d = doc_paths(doc).steps_dir

    def load() -> tuple[Step, ...]:
        if not d.exists():
            return ()
        return tuple(sorted((load_step(p) for p in d.glob("s*.md")), key=lambda s: ids.order_key(s.id)))
    # inside a read-only scope (a canvas build, a document's state) the folder is read once (engine/memo.py)
    return [_fresh(s) for s in memo.remember(("steps", str(d)), load)]


def next_step_id(doc: str) -> str:
    """A new step's id: `s<yymmddHHMMSS>-<user>` (engine/ids.py). `last_step_id` in an old state file is no longer
    read or written: a time id never repeats a deleted step's id."""
    return ids.new_step_id(doc)


def delete_step(doc: str, step_id: str) -> None:
    for p in doc_paths(doc).steps_dir.glob(f"{step_id}-*.md"):
        if load_step(p).id == step_id:
            p.unlink()
    memo.forget("steps")


def validate(step: Step) -> list[str]:
    errs = []
    if step.action not in ACTIONS:
        errs.append(f"action '{step.action}' is not one of {', '.join(ACTIONS)}")
    if step.scope not in SCOPES:
        errs.append(f"scope '{step.scope}' is not one of {', '.join(SCOPES)}")
    if step.scope != "document" and not step.target:
        errs.append(f"scope '{step.scope}' needs a target")
    elif step.target and step.scope in TARGET_FORMS:
        rx, form = TARGET_FORMS[step.scope]
        if not rx.fullmatch(step.target):
            errs.append(f"scope '{step.scope}' needs a target of the form {form}, got "
                        f"'{step.target}' (ids are the <!-- ... --> markers in current.md)")
    if step.scope == "paragraphs" and step.action != "edit":
        errs.append("scope 'paragraphs' is only for a batch edit (action edit)")
    if step.position is not None and not POSITION_RE.fullmatch(step.position):
        errs.append(f"position '{step.position}' is not start, end or after:h:<section id>")
    needs = {"review": ("reviewers", "at least one reviewer"),
             "apply-review": ("from_review", "from_review (the review step to apply)"),
             "python": ("run", "run (the script to run)"),
             "plugin": ("plugin", "plugin (the step plugin's name)"),
             "publish": ("publisher", "a publisher"),
             "edit": ("base", "base (the step whose output was hand-edited)"),
             "guard": ("against", "against (the incumbent step to guard against)"),
             "judge": ("against", "against (the incumbent step to judge against)")}
    if step.action in needs:
        attr, what = needs[step.action]
        if _empty(getattr(step, attr)):
            errs.append(f"action '{step.action}' needs {what}")
    if step.action in ("score", "judge") and not step.extra.get("rubric"):
        errs.append(f"action '{step.action}' needs a rubric")
    return errs


def get_current(doc: str) -> str:
    """This person's current step: their checkout (`.state/<user>.yaml`), else the shared `main` (engine/heads.py)."""
    from dockitchen.engine import heads
    return heads.user_current(doc) or heads.main(doc)


def set_current(doc: str, step_id: str) -> None:
    """A run, an added step or a loop's end moves this person to `step_id`. While they are on main (no checkout, or
    their checkout is `main`) `main` moves with them; otherwise only their own `current` moves."""
    from dockitchen.engine import heads
    if heads.on_main(doc):
        heads.set_main(doc, step_id)
        heads.set_user_current(doc, None)
    else:
        heads.set_user_current(doc, step_id)
