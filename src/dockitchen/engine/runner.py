"""Run one step of any action and record the run in build/<step>/runs/NNN/.

A successful run writes prompt.md, call.md, output.md, notes.md, diff.md and
document.md (a review also writes reviews/<reviewer>.md), then commit_run moves
`latest`. On a Stop the run folder stays on disk and `latest` does not move.
"""
from __future__ import annotations

import copy
import difflib
import json
import os
import re
import shutil
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Optional

import yaml

from dockitchen import portable
from dockitchen.backends import BackendError, Completion
from dockitchen.backends.limits import UsageLimitError
from dockitchen.backends.images import NoImageBackend, get_image_backend
from dockitchen.engine import ids
from dockitchen.engine.config import doc_paths, docs_root
from dockitchen.engine.document import Document, Element, image_requests_to_placeholders
from dockitchen.engine.guard import run_guard
from dockitchen.engine.locks import load_locks
from dockitchen.engine.personas import Persona, load_persona, qualify, run_check
from dockitchen.engine.prompts import (TEMPLATE_ACTIONS, TEMPLATE_DIR, OutputError, build_prompt,
                            build_score_prompt,
                            build_judge_prompt,
                            parse_output, validate_output, WEB_RULE)
from dockitchen.engine.reviews import PACK_LIST, WEB_LIST, untrusted_reviewers
from dockitchen.engine.pyexec import Ctx, load_py_step, resolve_run_path
from dockitchen.engine.steps import Step, list_steps, whole_code
from dockitchen.engine.store import commit_run, input_hashes, latest_document, latest_run, new_run, sha
from dockitchen.engine import memo

DEFAULT_MODEL = "claude-sonnet-5-5"
JUDGE_MODEL = "claude-opus-5-5"
WRITING = ("draft", "revise", "rewrite", "apply-review")
IMAGE_MAKING = ("draft", "revise", "rewrite", "apply-review")
_SUB_RE = re.compile(r"(img:.+)\.(caption|alt)")

# The image prompt is engine text like a template; its hash is the step's template input.
IMAGE_PROMPT = """Make one image for a document.

Image id: {target}
Description (alt text): {alt}
Caption: {caption}

The paragraphs around it:

{context}

Instructions from the author:

{body}
"""

Reason = Literal["missing-target", "edit-conflict", "backend-error", "output-error",
                 "no-image-backend", "review-changed", "python-error", "guardrail", "error"]


@dataclass
class Stop:
    step_id: str
    reason: Reason
    detail: str


@dataclass
class RunResult:
    step_id: str
    run_dir: Optional[Path]
    stop: Optional[Stop]
    calls: int


class _Stopped(Exception):
    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


@dataclass
class _Run:
    """What one run accumulates before it is written out."""
    doc: str
    step: Step
    parent: Document
    run_dir: Path
    calls: int = 0
    prompt: str = ""
    output: str = ""
    notes: str = ""
    lines: list[str] = field(default_factory=list)


# -- step facts ---------------------------------------------------------------

def _load(doc: str, step_id: str) -> Step:
    for s in list_steps(doc):
        if s.id == step_id:
            return s
    raise KeyError(f"no step {step_id} in {doc}")


def _is_image_making(step: Step) -> bool:
    return (step.scope == "image" and step.action in IMAGE_MAKING
            and not (step.target and _SUB_RE.fullmatch(step.target)))


def default_writer() -> str:
    """The writer persona a writing step without its own uses: the workspace's `defaults.voice`."""
    from dockitchen.workspace import WorkspaceError, current
    s = current()
    voice = (s.defaults.get("voice") if s is not None else None) or ""
    if not voice:
        raise WorkspaceError("set defaults.voice in dockitchen.workspace.yaml (or give the template a voice)")
    return str(voice)


def _persona_refs(step: Step) -> list[str]:
    if step.action == "review":
        return [qualify(r, "reviewers") for r in step.reviewers]
    if _is_image_making(step):
        return [step.persona] if step.persona and step.persona.startswith("illustrators/") else []
    if step.action == "score":
        return [_rubric_ref(step), "judges/scorer"]
    if step.action == "judge":
        return [_rubric_ref(step), "judges/judge"]
    if step.action in WRITING or step.action == "guard":
        return [step.persona or default_writer()]
    return []


def _rubric_ref(step: Step) -> str:
    return qualify(str(step.extra.get("rubric") or ""), "rubrics")


def _template_hash(step: Step) -> str:
    if _is_image_making(step):
        return "" if step.run else sha(IMAGE_PROMPT)
    if step.action in TEMPLATE_ACTIONS or step.action in ("score", "judge"):
        return sha((TEMPLATE_DIR / f"{step.action}.md").read_text())
    return ""


def _code_hash(doc: str, step: Step) -> Optional[str]:
    if step.action == "plugin":
        return _plugin_code_hash(step)
    if not step.run:
        return None
    p = resolve_run_path(doc, step.run)
    return sha(p.read_bytes()) if p.is_file() else "missing"


def _model(doc: str, step: Step, persona: Optional[Persona] = None) -> str:
    """The model string of one call. A writing call: the step's `model:`, the document's state `default_model`, then
    the writer role (backends.resolve_model). The state comes before the user's and workspace's role defaults so a
    document keeps the models `dockitchen new` gave it. A score or judge call hashes its model (step_inputs), so it is
    resolved exactly as before roles: the step's `model:`, state `judge_model`, state `default_model`, DEFAULT_MODEL.
    A reviewer call (role `reviewer`, `design` for one that sees images): the persona's `model:` line, the step's
    `model:`, the role's user or workspace default, the state's `default_model`, the built-in."""
    from dockitchen.backends import configured_model, resolve_model
    sf = doc_paths(doc).state_file
    if persona is not None and persona.kind == "reviewer":
        if persona.model or step.model:
            return persona.model or str(step.model)
        role = "design" if persona.sees_images else "reviewer"
        conf = configured_model(role)
        if conf:
            return conf
        state = (memo.safe_load(sf.read_text()) or {}) if sf.exists() else {}
        return resolve_model(role, state.get("default_model"))
    if step.model:
        return step.model
    state = (memo.safe_load(sf.read_text()) or {}) if sf.exists() else {}
    if step.action in ("score", "judge"):         # hashed (step_inputs): exactly as before roles, never the config
        return str(state.get("judge_model") or state.get("default_model") or DEFAULT_MODEL)
    return resolve_model("writer", state.get("default_model"))


def step_inputs(doc: str, step_id: str) -> dict[str, str]:
    """The input-hash dict run_step would record for this step now (pack personas read from the document's
    snapshot first: packs.reading)."""
    from dockitchen import packs
    with packs.reading(doc):
        return _step_inputs(doc, step_id)


def _step_inputs(doc: str, step_id: str) -> dict[str, str]:
    step = _load(doc, step_id)
    parent = latest_document(doc, step.after)
    hashes = {}
    for ref in _persona_refs(step):
        try:
            hashes[ref] = load_persona(ref).hash
        except FileNotFoundError:
            hashes[ref] = "missing"
    out = input_hashes(doc, step, parent.render() if parent is not None else "", hashes,
                       _template_hash(step), _code_hash(doc, step))
    if step.action == "apply-review" and step.from_review:
        out[f"reviews:{step.from_review}"] = _reviews_hash(doc, step.from_review)
    if (ih := _images_hash(doc, step)) is not None:
        out["images"] = ih
    if step.action in ("score", "judge"):
        out["judge_model"] = _model(doc, step)
    if step.action == "judge":
        inc = latest_document(doc, step.against) if step.against else None
        out["against"] = sha(inc.render()) if inc is not None else "none"
    if step.action == "guard":
        lp = doc_paths(doc).recipe / "locks.yaml"
        out["locks"] = sha(lp.read_bytes()) if lp.is_file() else "none"
        inc = latest_document(doc, step.against) if step.against else None
        out["against"] = sha(inc.render()) if inc is not None else "none"
    if step.action == "draft":  # draft is the only action that reads the seed
        seed = doc_paths(doc).seed
        out["seed"] = sha(seed.read_text() if seed.exists() else "")
        shape = template_shape(doc, step)
        if shape is not None:    # hash schema 1: only steps created after a non-legacy adoption carry this key
            out["shape"] = sha(shape)
    ex = template_examples(doc, step)
    if ex:
        out["examples"] = sha(ex)
    if step.extra.get("uses"):
        out[f"uses:{step.extra['uses']}"] = _reviews_hash(doc, str(step.extra["uses"]))
    if step.action == "python" and str(step.run or "").startswith("template:"):
        out["deps"] = plugin_deps_hash(step)
    if step.action == "plugin":      # plugin steps only: no new key for any other action
        out["sources"] = sources_hash(doc)
    return out


def sources_hash(doc: str) -> str:
    """A plugin step's `sources` input: every file under the document's sources/ folder, by name and bytes."""
    return sha("".join(f"{name}:{sha(Path(path).read_bytes())};" for name, path in _doc_sources(doc).items()))


def plugin_deps_hash(step: Step) -> str:
    """What a template plugin's output depends on besides its own code (hashed through `code`): the workspace's
    plugin_deps (the image toolkit and the logo), the plugin host, and for the website hero generator the script the
    workspace names (`site_hero_script`, relative to the site repo), so changing any of them marks the image step stale. Only file names go into the hashed
    string, so the hash does not depend on where the workspace is."""
    from dockitchen.workspace import settings
    ws = settings()
    files = [(f.name, f) for f in (*ws.plugin_deps, Path(__file__).with_name("plugin_host.py"))]
    spec = (step.extra.get("params") or {}).get("style_spec") or {}
    rel = ws.site_hero_script
    if rel and (spec.get("hero") or {}).get("generator") == "website":    # no script named: no hero entry
        files.append((Path(rel).name, ws.site_repo / rel if ws.site_repo else None))  # the name is hashed, not the path
    return sha("".join(f"{n}:{sha(f.read_bytes()) if f is not None and f.is_file() else 'missing'};"
                       for n, f in files))



def template_examples(doc: str, step: Step) -> Optional[str]:
    """The template's examples block for a document draft or a document revise created after a non-legacy adoption."""
    if step.action not in ("draft", "revise") or step.scope != "document":
        return None
    from dockitchen.engine.templates_lib import examples_block, read_snapshot
    snap = read_snapshot(doc)
    if snap is None or not snap.applies_to(step.id):
        return None
    return examples_block(snap.files) or None


def template_shape(doc: str, step: Step) -> Optional[str]:
    """The template's SHAPE text for a document draft created after the document took a (non-legacy) template;
    None otherwise, so old steps and legacy documents build and hash exactly as before (engine change 15)."""
    if step.action != "draft" or step.scope != "document":
        return None
    from dockitchen.engine.templates_lib import read_snapshot, shape_prompt
    snap = read_snapshot(doc)
    if snap is None or not snap.applies_to(step.id):
        return None
    return shape_prompt(snap.template, snap.files)


def _review_texts(doc: str, review_step: str) -> Optional[dict[str, str]]:
    rr = latest_run(doc, review_step)
    if rr is None:
        return None
    return {p.stem: p.read_text() for p in sorted((rr / "reviews").glob("*.md"))}


def _reviews_hash(doc: str, review_step: str) -> str:
    texts = _review_texts(doc, review_step)
    if texts is None:
        return "missing"
    return sha("\n\0".join(f"{n}\0{t}" for n, t in sorted(texts.items())))


def edit_base(doc: Document, scope: str, target: str) -> str:
    """The hash an edit step's `base:` must hold: the target as it was when edited."""
    if scope in ("section", "subsection"):
        return sha(Document(elements=[doc.get(i) for i in doc.scope_ids(scope, target)]).render())
    return sha(_target_text(doc.get(target)))


def _target_text(el: Element) -> str:
    """What an edit of one element starts from: its text, or an image's block without the marker (2026-12-14)."""
    if el.kind == "image" and el.image:
        return Document(elements=[Element("", "image", None, "", el.image)]).render().rstrip("\n")
    return el.text


def _root_rel(doc: str, run_dir: Path, name: str) -> str:
    """Generated files are referenced relative to the document root."""
    return (Path(run_dir).resolve().relative_to(doc_paths(doc).root.resolve()) / name).as_posix()


# -- helpers ------------------------------------------------------------------

def _used_ids(doc: str, parent: Document) -> set[str]:
    """Every id ever seen in this document's build/ (ids are never reused)."""
    used = {i for i in parent.ids() if i}
    for p in doc_paths(doc).build.glob("*/runs/*/document.md"):
        used |= {i for i in Document.parse(p.read_text()).ids() if i}
    return used


def _target_exists(parent: Document, target: str) -> bool:
    m = _SUB_RE.fullmatch(target)
    return (m.group(1) if m else target) in parent.ids()


def _check_target(r: _Run) -> None:
    st = r.step
    if not st.target or st.scope == "document":
        return
    if st.action == "draft" and st.scope == "section":
        return
    if not _target_exists(r.parent, st.target):
        raise _Stopped("missing-target",
                       f"target {st.target} is not in the document of parent step {st.after}")
    if st.scope in ("section", "subsection"):
        try:
            r.parent.scope_ids(st.scope, st.target)
        except ValueError as e:
            raise _Stopped("output-error", f"{st.scope} step: {e}")


def _reject_reused_markers(r: _Run, els: list[Element], allowed: set[str]) -> None:
    """Ids are never reused: a marker outside `allowed` must not name an id seen before."""
    used = _used_ids(r.doc, r.parent)
    for e in els:
        if e.id and e.id not in allowed and e.id in used:
            raise _Stopped("output-error", f"marker {e.id} was used before")


def _replace_scope(d: Document, step: Step, new: list[Element]) -> None:
    if step.scope in ("section", "subsection"):
        ids = d.scope_ids(step.scope, step.target)
        i = d.ids().index(ids[0])
        d.elements[i:i + len(ids)] = new
    else:
        d.replace(step.target, new)


def _placeholders(r: _Run, d: Document) -> Document:
    """A writing step's output with image requests turned into placeholders, before ids are finished (2026-12-14).
    Only a step recorded with `placeholders: true`: an older step's output is kept as 0.2.8 made it."""
    if not r.step.extra.get("placeholders"):
        return d
    return image_requests_to_placeholders(d, _used_ids(r.doc, r.parent))


def _finish_ids(r: _Run, d: Document, draft_document: bool = False) -> None:
    used = _used_ids(r.doc, r.parent)
    if draft_document:
        used.discard("t")  # one title per document: a redraft's title is always t
    kept = [e.id for e in d.elements if e.id]
    new = d.assign_ids(used)
    ids = [e.id for e in d.elements]
    dups = sorted({i for i in ids if ids.count(i) > 1})
    if dups:
        raise _Stopped("output-error", f"output repeats ids already in the document: {', '.join(dups)}")
    if draft_document:
        r.lines.append(f"kept ids: {', '.join(kept) or '(none)'}")
    r.lines.append(f"new ids: {', '.join(new) or '(none)'}")


def _call(r: _Run, backend, system: str, user: str, read_dirs=None, persona: Optional[Persona] = None,
          model: Optional[str] = None) -> Completion:
    """One model call, recorded in call.md. `model`: an already resolved model string (a plugin's callback)."""
    model = model or _model(r.doc, r.step, persona)
    r.calls += 1
    try:
        extra = {"read_dirs": read_dirs} if read_dirs else {}
        if persona is not None and persona.web:     # only a backend that says it can (`web = True`) gets web=True
            if not getattr(type(backend), "web", False):
                raise BackendError(f"{getattr(backend, 'name', type(backend).__name__)} backend can't search the "
                                   "web; use claude-cli for reviewers with a `web: true` line")
            extra["web"] = True
        c = backend.complete(system, user, model, **extra)
    except UsageLimitError:     # not a stop: the command exits 75 and a job pauses (backends/limits.py)
        raise
    except BackendError as e:
        detail = str(e) + (f"\n\nstderr:\n{e.stderr}" if e.stderr else "")
        raise _Stopped("backend-error", detail)
    from dockitchen.engine import progress      # a job's progress line on stderr; recorded nowhere
    progress.model_call_done(getattr(c, "duration_s", 0) or 0)
    r.lines += [f"call {r.calls}: backend {getattr(backend, 'name', type(backend).__name__)}",
                f"  command: {c.command!r}",
                f"  model: {c.model}",
                f"  tokens: {c.input_tokens} in, {c.output_tokens} out",
                f"  duration: {c.duration_s}s"]
    turns = getattr(c, "turns", None)
    if turns is not None:
        r.lines.append(f"  turns: {turns}")
    if persona is not None and persona.web and turns == 1:     # it answered without one search or page read (0.6.2)
        r.lines.append(f"{persona.ref.split('/', 1)[-1]}: did not use the web (one turn, no search or page read); "
                       "its points come from what the model already knows")
    if getattr(c, "cost_usd", None) is not None:
        r.lines.append(cost_line(c))
    return c


def cost_line(c) -> str:
    """call.md's line for a priced call; the server's spend (jobs._spend) sums these."""
    return f"  cost: ${c.cost_usd:.4f}"


def _prompt_md(system: str, user: str) -> str:
    return f"# System prompt\n\n{system.rstrip()}\n\n# User prompt\n\n{user.rstrip()}\n"


def _personas(r: _Run) -> list[Persona]:
    out = [load_persona(ref) for ref in _persona_refs(r.step)]
    for p in out:
        r.lines.append(f"persona {p.ref} {p.hash}")
    return out


def _writer_check(r: _Run, persona: Persona, text: str) -> None:
    try:
        ok, report = run_check(persona, text)
    except Exception as e:  # missing python3, subprocess failure: never fails the step
        r.lines.append(f"writer check: check could not run: {e}")
        return
    r.lines.append(f"writer check: {'ok' if ok else 'FAILED'}")
    if report.strip():
        r.lines.append("```\n" + report.rstrip() + "\n```")


# -- actions ------------------------------------------------------------------

_POINT = re.compile(r"^\s*(\d+[.)]|[-*])\s+\S")


def apply_count(step: Step) -> int:
    """How many review points an apply-review step applies: its `picks`, else its body's numbered or bulleted lines,
    else its body's lines (one point per line, as apply_points sends them); 0 when it cannot tell."""
    picks = (step.extra or {}).get("picks")
    if isinstance(picks, list):
        return len(picks)
    lines = [ln for ln in str(step.body or "").splitlines() if ln.strip()]
    marked = [ln for ln in lines if _POINT.match(ln)]
    return len(marked) if marked else len([ln for ln in lines if not ln.rstrip().endswith(":")])


def _phase(st: Step) -> None:
    """A job's phase line before a writing step's model call (engine/progress.py)."""
    from dockitchen.engine import progress
    if st.action == "apply-review":
        n = apply_count(st)
        progress.phase("apply", f"Applying {n} point{'' if n == 1 else 's'}" if n else "Applying the points")
    elif st.action == "draft":
        progress.phase("draft", "Writing the draft" if st.scope == "document" else f"Writing {st.target or 'a part'}")
    else:
        progress.phase("revise", "Revising" if st.scope == "document" else f"Revising {st.target or 'a part'}")


def _text_action(r: _Run, backend) -> Document:
    st = r.step
    _check_target(r)
    persona = _personas(r)[0]
    _trusted(r, lambda trust: trust.voice_check_items(persona.check_script))   # its check.py runs after the call
    seed = doc_paths(r.doc).seed
    previous = latest_document(r.doc, st.id) if st.action == "draft" else None
    reviews = None
    web = set()
    if st.action == "apply-review":
        _settled_out(r)
        st = r.step
        reviews = _review_texts(r.doc, st.from_review)
        if reviews is None:
            raise RuntimeError(f"review {st.from_review} has not run")
        web = untrusted_reviewers(latest_run(r.doc, st.from_review))     # the web's and packs' (0.7)
    if st.action == "draft" and st.scope == "section" and st.target in r.parent.ids():
        raise _Stopped("output-error", f"section {st.target} already exists in the parent; "
                                       "use revise or rewrite")
    prompt = build_prompt(st, r.parent, persona.text, previous,
                          seed.read_text() if seed.exists() else "", reviews, shape=template_shape(r.doc, st),
                          examples=template_examples(r.doc, st), web=web)
    r.prompt = _prompt_md(prompt.system, prompt.user)
    (r.run_dir / "prompt.md").write_text(r.prompt)
    _phase(st)
    c = _call(r, backend, prompt.system, prompt.user)
    r.output = c.text
    (r.run_dir / "output.md").write_text(c.text)
    try:
        text, r.notes = parse_output(st, c.text)
        result = validate_output(st, text, r.parent)
    except OutputError as e:
        raise _Stopped("output-error", str(e))
    if st.scope == "document":
        d = _placeholders(r, result)
        allowed = {"t"} | set(r.parent.ids())
        if st.action == "draft" and previous is not None:
            allowed |= set(previous.ids())
        _reject_reused_markers(r, d.elements, allowed)
        _finish_ids(r, d, draft_document=True)
    else:
        d = copy.deepcopy(r.parent)
        result = _placeholders(r, Document(result)).elements
        if st.action == "draft" and st.scope == "section":
            allowed = {st.target}
            if previous is not None and st.target in previous.ids():
                try:
                    allowed |= set(previous.scope_ids("section", st.target))
                except ValueError:
                    pass
            _reject_reused_markers(r, result, allowed)
            try:
                d.insert_section(st.target, result, st.position or "end")
            except ValueError as e:
                reason = "missing-target" if "unknown position target" in str(e) else "output-error"
                raise _Stopped(reason, f"{e} (in the document of parent step {st.after})")
        else:
            _replace_scope(d, st, result)
        _finish_ids(r, d)
    _writer_check(r, persona, text)
    return d


def _review(r: _Run, backend) -> Document:
    st = r.step
    _check_target(r)
    (r.run_dir / "reviews").mkdir()
    prompts, index = [], ["Reviews:", ""]
    from dockitchen.engine import progress
    personas = _personas(r)
    n_model, k = sum(1 for p in personas if not p.engine), 0
    for persona in personas:
        name = persona.name
        if persona.pack:          # its points are data from someone else's pack, never instructions (MCP: untrusted)
            with (r.run_dir / "reviews" / PACK_LIST).open("a") as f:
                f.write(f"{name}\tpack:{persona.pack}\n")
        if persona.engine:
            prompts.append(f"# Reviewer: {name}\n\n(no model call: engine {persona.engine})\n")
            r.prompt = "\n".join(prompts)
            (r.run_dir / "prompt.md").write_text(r.prompt)
            _engine_review(r, persona, name)
            index.append(f"- {name}: reviews/{name}.md")
            continue
        prompt = build_prompt(st, r.parent, persona.text, None, "", None)
        user, read_dirs = prompt.user, None
        if persona.sees_images:
            images = _document_images(r.doc, r.parent, st)
            if not images:
                raise _Stopped("output-error", f"{name}: the review scope holds no rendered images")
            user += ("\n\n# Images to review\n\nOpen every file below with the Read tool and "
                     "look at it before you write anything. Review each one under its id.\n\n"
                     + "\n".join(f"- {iid}: {p}" for iid, p in images))
            read_dirs = sorted({str(Path(p).parent) for _, p in images})
            r.lines.append(f"{name}: {len(images)} image(s) readable in {', '.join(read_dirs)}")
        if persona.web:
            user += WEB_RULE
            r.lines.append(f"{name}: may search and read the public web; its points wait for a person")
            with (r.run_dir / "reviews" / WEB_LIST).open("a") as f:
                f.write(name + "\n")
        prompts.append(f"# Reviewer: {name}\n\n" + _prompt_md(prompt.system, user))
        r.prompt = "\n".join(prompts)
        (r.run_dir / "prompt.md").write_text(r.prompt)
        k += 1
        progress.phase("review", f"Reviewing ({k} of {n_model})")
        c = _call(r, backend, prompt.system, user, read_dirs, persona)
        try:
            text, notes = parse_output(st, c.text)
        except OutputError as e:
            (r.run_dir / "reviews" / f"{name}.md").write_text(c.text)
            raise _Stopped("output-error", f"{name}: {e}")
        (r.run_dir / "reviews" / f"{name}.md").write_text(text + "\n")
        index.append(f"- {name}: reviews/{name}.md")
        if notes:
            r.notes += f"## {name}\n\n{notes}\n\n"
    r.output = "\n".join(index) + "\n"
    return copy.deepcopy(r.parent)


def prior_reviews(build: Path, name: str) -> list[Path]:
    """Every earlier `build/<step>/runs/<run>/reviews/<name>.json`, oldest first: steps in id order (engine/ids.py:
    `s999` before `s1000`, old ids before new), then runs by number (`9-…` before `10-…`). The first one with the
    same request is the one reused, so `reused_from` names the oldest."""
    return sorted(build.glob(f"*/runs/*/reviews/{name}.json"),
                  key=lambda p: (ids.order_key(p.parents[3].name), ids.run_order_key(p.parents[1].name)))


def _engine_review(r: _Run, persona: Persona, name: str) -> None:
    """A reviewer with no model call (`engine: sapling`): writes reviews/<name>.md and reviews/<name>.json."""
    if persona.engine != "sapling":
        raise _Stopped("output-error", f"{name}: unknown reviewer engine {persona.engine!r}")
    from dockitchen.engine import sapling
    # any earlier run in the document (build/<step>/runs/<n>/): a loop's measure step and the next round's review
    # read the same text, and the request hash decides reuse
    prior = prior_reviews(Path(r.run_dir).parents[2], name)
    md, rec, line = sapling.review(r.parent, persona.text, prior)
    (r.run_dir / "reviews" / f"{name}.md").write_text(md)
    (r.run_dir / "reviews" / f"{name}.json").write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n")
    r.lines.append(line)
    if "error" in rec:
        r.notes += f"## {name}\n\nWarning: Sapling not run: {rec['error']}. The other reviewers' points go ahead.\n\n"


def _document_images(doc: str, d: Document, step: Step) -> list[tuple[str, str]]:
    """(id, absolute path) of every rendered image inside the step's scope."""
    scope = set(d.scope_ids(step.scope, step.target)) if step.scope != "document" else None
    root = doc_paths(doc).root
    out = []
    for e in d.elements:
        if e.kind != "image" or not e.image or e.image.placeholder:
            continue
        if scope is not None and e.id not in scope:
            continue
        p = (root / e.image.path).resolve()
        if p.is_file():
            out.append((e.id, str(p)))
    return out


def _images_hash(doc: str, step: Step) -> Optional[str]:
    """Hash of the image bytes a design review looks at, so a re-rendered image makes
    the review stale. None when no reviewer on the step sees images."""
    if step.action != "review":
        return None
    try:
        if not any(load_persona(ref).sees_images for ref in _persona_refs(step)):
            return None
    except FileNotFoundError:
        return None
    parent = latest_document(doc, step.after)
    if parent is None:
        return None
    return sha("".join(f"{i}:{sha(Path(p).read_bytes())}" for i, p in _document_images(doc, parent, step)))


def _guard(r: _Run) -> Document:
    st = r.step
    r.prompt = "(guard step: no model call)\n"
    incumbent = latest_document(r.doc, st.against)
    if incumbent is None:
        raise RuntimeError(f"against step {st.against} has not run")
    persona = _personas(r)[0]
    _trusted(r, lambda trust: trust.voice_check_items(persona.check_script))      # the guard runs its check.py
    locks = load_locks(r.doc)
    cand_step = next((s for s in list_steps(r.doc) if s.id == st.after), None)
    points = [cand_step.body] if cand_step and cand_step.body.strip() else []
    res = run_guard(r.parent, incumbent, locks, points, lambda t: run_check(persona, t))
    meta = {"ok": res.ok, "against": st.against, "candidate": st.after,
            "rules": dict(res.rules),
            "failures": res.failures, "notes": res.notes}
    (r.run_dir / "guard.yaml").write_text(yaml.safe_dump(meta, sort_keys=False))
    r.output = ("guard: pass\n" if res.ok else "guard: FAIL\n" + "\n".join(res.failures) + "\n")
    r.lines += [f"guard {'ok' if res.ok else 'FAILED'}"] + [f"  note: {n}" for n in res.notes]
    if not res.ok:
        raise _Stopped("guardrail", "; ".join(res.failures))
    return copy.deepcopy(r.parent)


# `Name: 4 | reason`, also `- **Name**: 4 | reason`, `**Name:** 4/5 | reason`.
_SCORE_LINE = re.compile(r"^\s*(?:[-*]\s+)?([^:|]+?)\s*:\s*[*_]*\s*(\d+)\s*(?:/\s*5)?\s*[*_]*"
                         r"\s*\|\s*(.*?)\s*$")


def _crit_name(name: str) -> str:
    """A criterion name as the scorer wrote it, markdown stripped, lowercased."""
    return name.strip().strip("*_ ").strip().lower()


def _score_lines(text: str) -> dict:
    """`Name: 4 | reason` lines, keyed by lowercase name. Empty if no line has that shape."""
    out = {}
    for ln in text.splitlines():
        m = _SCORE_LINE.match(ln)
        if m:
            out[_crit_name(m.group(1))] = (m.group(2), m.group(3))
    return out


def _score_yaml(text: str) -> dict:
    """The fallback form: a YAML mapping of Name: {score, why}."""
    try:
        data = yaml.safe_load(text)         # model output: a one-off, not cached
    except yaml.YAMLError as e:
        raise _Stopped("output-error", f"the scores are neither `Name: N | reason` lines "
                                       f"nor valid YAML: {e}")
    if not isinstance(data, dict):
        raise _Stopped("output-error", "the scores are not one `Name: N | reason` line per "
                                       "criterion, nor a YAML mapping")
    def entry(v):
        if isinstance(v, dict):
            return v.get("score"), str(v.get("why", ""))
        if isinstance(v, (int, str)) and not isinstance(v, bool):  # a plain `Name: 4`
            return v, ""
        return None, ""
    return {_crit_name(str(k)): entry(v) for k, v in data.items()}


def _score(r: _Run, backend) -> Document:
    st = r.step
    _check_target(r)
    rubric, scorer = _personas(r)
    names = [ln[3:].strip() for ln in rubric.text.splitlines() if ln.startswith("## ")]
    if not names:
        raise _Stopped("output-error", f"rubric {rubric.ref} has no '## ' criteria to score")
    if st.target and st.scope != "document":
        shown = Document(elements=[r.parent.get(i)
                                   for i in r.parent.scope_ids(st.scope, st.target)])
    else:
        shown = r.parent
    user = build_score_prompt(rubric.text, scorer.text, shown).user
    r.prompt = _prompt_md(scorer.text, user)
    (r.run_dir / "prompt.md").write_text(r.prompt)
    from dockitchen.engine import progress
    progress.phase("score", "Scoring")
    c = _call(r, backend, scorer.text, user)
    r.output = c.text
    (r.run_dir / "output.md").write_text(c.text)
    try:
        text, r.notes = parse_output(st, c.text)
    except OutputError as e:
        raise _Stopped("output-error", str(e))
    given = _score_lines(text)
    if not given:
        given = _score_yaml(text)
    criteria = {}
    for name in names:
        if name.lower() not in given:
            raise _Stopped("output-error", f"criterion {name} is missing from the scores")
        s, why = given[name.lower()]
        if isinstance(s, str):
            s = int(s) if re.fullmatch(r"\d+", s.strip()) else s
        if isinstance(s, bool) or not isinstance(s, int) or not 1 <= s <= 5:
            raise _Stopped("output-error",
                           f"criterion {name} needs an integer score from 1 to 5, got {s!r}")
        criteria[name] = {"score": s, "why": why}
    result = {"criteria": criteria, "total": sum(v["score"] for v in criteria.values()),
              "rubric": rubric.name}
    (r.run_dir / "scores.yaml").write_text(yaml.safe_dump(result, sort_keys=False))
    r.lines.append(f"scored {result['rubric']}: total {result['total']}")
    return copy.deepcopy(r.parent)


def read_scores(doc: str, step_id: str) -> Optional[dict]:
    """The latest run's scores.yaml for a score step, or None."""
    rr = latest_run(doc, step_id)
    if rr is None or not (rr / "scores.yaml").is_file():
        return None
    return memo.safe_load((rr / "scores.yaml").read_text())


# `Winner: B`, also `**Winner:** B`, `**Winner**: B`, `## Winner: B`, `- Winner: Version B.`
_WINNER_LINE = re.compile(r"^\s*(?:#+\s*)?(?:[-*]\s+)?[*_]*\s*winner\s*[*_]*\s*:\s*(.*?)\s*$",
                          re.I)
_CRIT_LINE = re.compile(r"^\s*[-*]?\s*([^:|]+?)\s*:\s*(a|b|tie)\s*\|\s*(.*?)\s*$", re.I)
_REASON_LINE = re.compile(r"^\s*[-*]?\s*reasons?\s*:\s*(.+?)\s*$", re.I)


def _side(v) -> Optional[str]:
    """The first A, B or tie word in a winner value, markdown and punctuation ignored:
    "B", "**B**", "B.", "Version B" and "a tie" all parse."""
    words = re.findall(r"[a-z]+", str(v).lower())
    for i, w in enumerate(words):
        if w == "a" and words[i + 1:i + 2] == ["tie"]:
            continue
        if w in ("a", "b", "tie"):
            return {"a": "A", "b": "B", "tie": "tie"}[w]
    return None


def _judge_reply(text: str, order: str) -> dict:
    """One call's verdict: {winner, criteria, reasons}. Lines, or a YAML mapping with a criteria map or reasons list."""
    try:
        data = yaml.safe_load(text)         # model output: a one-off, not cached
    except yaml.YAMLError:
        data = None
    if isinstance(data, dict):
        d = {str(k).lower(): v for k, v in data.items()}
        if (isinstance(d.get("criteria"), dict) or isinstance(d.get("reasons"), list)) \
                and _side(d.get("winner")) is not None:
            crit = d.get("criteria") if isinstance(d.get("criteria"), dict) else {}
            rs = d.get("reasons")
            return {"winner": _side(d["winner"]),
                    "criteria": {str(k): _side(v) or str(v) for k, v in crit.items()},
                    "reasons": [str(x) for x in rs] if isinstance(rs, list) else []}
    winner = None
    criteria: dict = {}
    reasons: list = []
    for ln in text.splitlines():
        m = _WINNER_LINE.match(ln)
        if m and winner is None:
            winner = _side(m.group(1))
            if winner is None:
                raise _Stopped("output-error",
                               f"the {order} reply's Winner line must say A, B, or tie, "
                               f"got {m.group(1)!r}")
            continue
        m = _CRIT_LINE.match(ln)
        if m:
            criteria[m.group(1).strip()] = _side(m.group(2))
            continue
        m = _REASON_LINE.match(ln)
        if m:
            reasons.append(m.group(1))
    if winner is not None:
        return {"winner": winner, "criteria": criteria, "reasons": reasons}
    raise _Stopped("output-error", f"the {order} reply has no `Winner: A|B|tie` line")


def _judge(r: _Run, backend) -> Document:
    st = r.step
    incumbent = latest_document(r.doc, st.against)
    if incumbent is None:
        raise RuntimeError(f"against step {st.against} has not run")
    rubric, judge = _personas(r)
    orders = [("incumbent-first", incumbent, r.parent), ("candidate-first", r.parent, incumbent)]
    prompts, raws, calls = [], [], []
    for order, a, b in orders:
        user = build_judge_prompt(rubric.text, judge.text, a, b).user
        prompts.append(f"## Order: {order}\n\n{_prompt_md(judge.text, user)}")
        r.prompt = "\n".join(prompts)
        (r.run_dir / "prompt.md").write_text(r.prompt)
        from dockitchen.engine import progress
        progress.phase("judge", "Comparing versions")
        c = _call(r, backend, judge.text, user)
        raws.append(f"## Order: {order}\n\n{c.text}\n")
        r.output = "\n".join(raws)
        (r.run_dir / "output.md").write_text(r.output)
        try:
            text, notes = parse_output(st, c.text)
        except OutputError as e:
            raise _Stopped("output-error", f"{order} reply: {e}")
        r.notes += notes
        v = _judge_reply(text, order)
        maps = {"A": "incumbent" if order == "incumbent-first" else "candidate",
                "B": "candidate" if order == "incumbent-first" else "incumbent",
                "tie": "tie"}[v["winner"]]
        calls.append({"order": order, "winner": v["winner"], "maps_to": maps,
                      "reasons": v["reasons"], "criteria": v["criteria"]})
    wins = calls[0]["maps_to"] == "candidate" and calls[1]["maps_to"] == "candidate"
    result = {"candidate_wins": wins, "against": st.against, "candidate": st.after,
              "calls": calls}
    (r.run_dir / "verdict.yaml").write_text(yaml.safe_dump(result, sort_keys=False))
    r.lines.append("judged: candidate wins" if wins else "judged: incumbent wins")
    return copy.deepcopy(r.parent)


def read_verdict(doc: str, step_id: str) -> Optional[dict]:
    """The latest run's verdict.yaml for a judge step, or None."""
    rr = latest_run(doc, step_id)
    if rr is None or not (rr / "verdict.yaml").is_file():
        return None
    return memo.safe_load((rr / "verdict.yaml").read_text())


def _edit(r: _Run) -> Document:
    st = r.step
    if st.scope == "paragraphs":
        return _edit_many(r)
    _check_target(r)
    if st.scope in ("section", "subsection"):
        current = Document(elements=[r.parent.get(i) for i in r.parent.scope_ids(st.scope, st.target)]).render()
    else:
        current = _target_text(r.parent.get(st.target))
    body = st.body.strip()
    target_el = r.parent.get(st.target)
    r.prompt = "(edit step: no model call)\n"
    r.output = st.body
    incoming = edit_base(r.parent, st.scope, st.target)
    legacy = st.scope not in ("section", "subsection") and target_el.kind == "image" and st.base == sha("")
    # (2026-12-14) steps recorded before 0.2.9 hashed an image's empty text; they still apply to a whole image
    if incoming != st.base and not legacy:
        raise _Stopped("edit-conflict",
                       f"the target {st.target} changed since the edit was made.\n"
                       f"base: {st.base}\nincoming: {incoming}\n\n"
                       f"--- incoming {st.target} (from {st.after}) ---\n{current}\n\n"
                       f"--- edit ---\n{body}\n")
    r.lines.append(f"edit applied on base {st.base}")
    d = copy.deepcopy(r.parent)
    _replace_scope(d, st, _edited(r, st, target_el, body))
    _finish_ids(r, d)
    return d


def _edit_many(r: _Run) -> Document:
    """A batch edit (0.7, engine/edits.py): every entry checked against the parent first (a target that is gone or
    changed since stops the step, naming each one, and nothing applies), then each applied as its own single edit."""
    from dockitchen.engine import edits
    st = r.step
    try:
        items = edits.entries(st.body)
    except ValueError as e:
        raise _Stopped("output-error", f"batch edit: {e}")
    r.prompt = "(edit step: no model call)\n"
    r.output = st.body
    gone = [e["target"] for e in items if not _target_exists(r.parent, e["target"])]
    if gone:
        them = "it" if len(gone) == 1 else "them"
        raise _Stopped("missing-target", f"target {', '.join(gone)} is not in the document of parent step {st.after}"
                       + (f"; to keep the rest of the batch without {them}: `keep-edit {st.id} --drop-missing`"
                          if len(gone) < len(items) else ""))
    changed = [e for e in items if edit_base(r.parent, e.get("scope") or edits.scope_of(e["target"]), e["target"])
               != e.get("base")]
    if changed:
        raise _Stopped("edit-conflict", "the targets " + ", ".join(e["target"] for e in changed)
                       + " changed since the edit was made.\n\n" + "\n\n".join(
                           f"--- incoming {e['target']} (from {st.after}) ---\n{_target_text(r.parent.get(e['target']))}"
                           f"\n\n--- edit ---\n{e['text'].strip()}" for e in changed) + "\n")
    d = copy.deepcopy(r.parent)
    for e in items:
        one = copy.copy(st)
        one.scope, one.target, one.base, one.body, one.extra = (e.get("scope") or edits.scope_of(e["target"]),
                                                                e["target"], e.get("base"), e["text"],
                                                                {"whole_code": whole_code(st)})
        _replace_scope(d, one, _edited(r, one, r.parent.get(e["target"]), e["text"].strip()))
        r.lines.append(f"{e['target']}: edit applied on base {e.get('base')}")
    _finish_ids(r, d)
    return d


def _edited(r: _Run, st: Step, target_el: Element, body: str) -> list[Element]:
    """What a single edit of `st.target` (as `target_el` was in the parent) puts in its place."""
    if st.scope in ("section", "subsection"):
        new = Document.parse(body, whole_code(st)).elements
        _reject_reused_markers(r, new, set(r.parent.scope_ids(st.scope, st.target)))
        if new:
            new[0].id = st.target
    elif st.scope in ("title", "heading") or target_el.kind in ("title", "heading"):
        lines = [ln for ln in body.split("\n") if ln.strip()]
        if len(lines) != 1:
            raise _Stopped("output-error", f"the edit for {st.target} must be a single line")
        text = re.sub(r"^#+\s*", "", lines[0]).strip()
        level = target_el.level
        lead = re.match(r"^(#{2,3})\s", lines[0])
        if target_el.kind == "heading" and lead:     # `### X` on a heading sets its level (2026-12-18): the only way
            level = len(lead.group(1))               # to fix an import that flattened every section to one level
        new = [Element(st.target, target_el.kind, level, text)]
    elif (st.extra.get("remove") and not body and target_el.kind in ("image", "paragraph")
          and not _SUB_RE.fullmatch(st.target)):
        # `dockitchen remove-image` (0.2.10), `remove-slot` (0.6) on a paragraph that was only slots: only a step
        # recorded with `remove: true` takes it out
        new = []
    else:
        new = Document.parse(body, whole_code(st)).elements or [Element("", "paragraph", None, "")]
        for e in new:
            e.id = ""
        new[0].id = st.target
        ti, ni = target_el.image, new[0].image
        if target_el.kind == "image" and ti and ti.placeholder and new[0].kind == "image" and ni and ni.path == ti.path:
            ni.placeholder = True       # a placeholder kept as the first block of an edit stays one (2026-12-14)
        if _SUB_RE.fullmatch(st.target):
            new = [Element(st.target, "paragraph", None, " ".join(body.split()))]
    return new


def _revert(r: _Run) -> Document:
    """A revert step (0.6.1, engine/revert.py): its ops on the parent's document, no model call."""
    from dockitchen.engine import revert
    r.prompt = "(revert step: no model call)\n"
    r.output = r.step.body
    try:
        d = revert.apply(r.parent, revert.ops_of(r.step.body), sha, _target_text, r.lines)
    except ValueError as e:
        reason, detail = e.args if len(e.args) == 2 else ("output-error", str(e))
        raise _Stopped(reason, detail)
    _finish_ids(r, d)
    return d


def _settled_out(r: _Run) -> None:
    """Replay of an apply step leaves out the points a revert after it settled (0.6.1): they do not come back."""
    from dockitchen.engine import revert
    st = r.step
    out = {p for _, p in revert.settled_points(r.doc, st)}
    if not out:
        return
    st = copy.copy(st)
    st.body = revert.without_points(st.body, (st.extra or {}).get("picks"), out)
    r.step = st
    r.lines.append("left out (settled by a revert): " + ", ".join(sorted(out)))


def _reuse_prior(r: _Run, fresh: bool, reproducible: bool) -> Optional[Document]:
    """A non-reproducible step's prior run, when its parent, code and step file (and a plugin step's sources) are
    unchanged, and not --fresh. Only plugin steps have a `sources` input, so a python step compares as before."""
    st = r.step
    prev = latest_run(r.doc, st.id)
    if not reproducible and prev is not None and not fresh:
        inputs = prev / "inputs.yaml"
        recorded = (memo.safe_load(inputs.read_text()) or {}) if inputs.exists() else {}
        now = step_inputs(r.doc, st.id)
        changed = [k for k in ("parent", "code", "step", "sources") if recorded.get(k) != now.get(k)]
        if not changed:
            # Generated files stay in the reused run; document.md references them root-relative.
            r.lines.append(f"reused run {prev.name} (reproducible: false)")
            r.output = f"reused run {prev.name}\n"
            return Document.parse((prev / "document.md").read_text())
        r.lines.append(f"{', '.join(changed)} changed, re-ran (run {prev.name} was not reused)")
    return None


def is_reproducible(step: Step) -> bool:
    """Whether a rerun of this step makes the same document: a python step by its `reproducible:`, a plugin step by that
    and its manifest's (the rule `_plugin` uses); every other action is."""
    if step.action == "python":
        return step.reproducible
    if step.action == "plugin":
        try:
            _, manifest = _step_plugin(step)
        except _Stopped:
            return step.reproducible
        return step.reproducible and manifest.get("reproducible", True) is not False
    return True


def _trusted(r: _Run, items_of) -> None:
    """Code from outside the package runs only once approved (Step 2.5 Task 8, dockitchen/trust.py): `items_of(trust)`
    names it. A refusal leaves no run behind: the run folder made for it goes (with its step's folders when they are
    left empty) and TrustRefused goes up to the command. Nothing about trust is written into the run."""
    from dockitchen import trust
    try:
        trust.require(items_of(trust))
    except trust.TrustRefused:
        _forget_run(r)
        raise


def _forget_run(r: _Run) -> None:
    """Take the run folder made for a run that did not happen (and its step's folders when they are left empty)."""
    shutil.rmtree(r.run_dir, ignore_errors=True)
    for d in (r.run_dir.parent, r.run_dir.parent.parent):      # runs/, then the step's folder
        try:
            d.rmdir()
        except OSError:
            break


def _python(r: _Run, fresh: bool) -> Document:
    st = r.step
    _check_target(r)
    path = resolve_run_path(r.doc, st.run)
    r.prompt = f"(python step: {st.run}, no model call)\n"
    reused = _reuse_prior(r, fresh, st.reproducible)
    if reused is not None:
        return reused
    _trusted(r, lambda trust: trust.python_step_items(r.doc, st.run, path))
    r.lines.append(f"code {st.run} {_code_hash(r.doc, st)}")
    ctx = Ctx(r.run_dir, params=st.extra.get("params"), doc_root=doc_paths(r.doc).root)
    if st.extra.get("uses"):        # an earlier step's output, e.g. the section summaries the images are drawn from
        texts = _review_texts(r.doc, str(st.extra["uses"]))
        if texts is None:
            raise _Stopped("python-error", f"{st.run}: {st.extra['uses']} has not run")
        ctx.params["summaries"] = "\n\n".join(texts.values())
        r.lines.append(f"uses {st.extra['uses']} ({len(texts)} output(s))")
    d = copy.deepcopy(r.parent)
    if st.extra.get("venv"):          # a template plugin that needs another interpreter (images need Playwright)
        d = _python_in_venv(r, path, ctx)
    else:
        try:
            fn = load_py_step(path)
            out = fn(d, st.target, st.body, ctx)
        except Exception as e:
            tb = traceback.format_exc()
            (r.run_dir / "output.md").write_text(tb)
            raise _Stopped("python-error", f"{st.run}: {type(e).__name__}: {e}\n\n{tb}")
        d = out if isinstance(out, Document) else d
    if ctx.assets:
        r.lines.append(f"files made: {', '.join(ctx.assets)}")
    _link_saved_images(r, d, ctx)
    r.lines += ["log:"] + [f"  {m}" for m in ctx.logs]
    if ctx.saved:
        r.lines.append(f"saved files: {', '.join(ctx.saved)}")
    r.output = "\n".join(ctx.logs) + ("\n" if ctx.logs else "")
    # A document-scope step (such as load_answer) can return a fresh document: its title is still t,
    # because the parser only reads a bare `t` as the title marker.
    _finish_ids(r, d, draft_document=st.scope == "document")
    return d


def _python_in_venv(r: _Run, path: Path, ctx: Ctx) -> Document:
    """Run a template plugin in a named interpreter: the workspace's `venvs` (never a path from a template or a
    page), with the workspace's plugin_pythonpath on PYTHONPATH."""
    import json
    import subprocess
    from dockitchen.workspace import settings
    ws = settings()
    st = r.step
    name = str(st.extra.get("venv"))
    py = ws.venvs.get(name)
    if py is None or not py.exists():
        raise _Stopped("python-error", f"{st.run}: venv {name!r} not found (known: {', '.join(ws.venvs)}; "
                                       f"looked for {py})")
    _trusted(r, lambda trust: trust.venv_items(name, py))
    job, res = r.run_dir / "plugin-job.json", r.run_dir / "plugin-result.json"
    job.write_text(json.dumps({"plugin": str(path), "doc_text": r.parent.render(), "target": st.target,
                               "note": st.body, "params": ctx.params, "run_dir": str(r.run_dir),
                               "doc_root": str(ctx.doc_root)}))
    import os
    env = {**os.environ, "WRITER_DOCS": str(docs_root()),
           "PYTHONPATH": os.pathsep.join(str(p) for p in ws.plugin_pythonpath)}
    proc = portable.popen_group([str(py), str(Path(__file__).with_name("plugin_host.py")), str(job), str(res)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        stdout, stderr = proc.communicate(timeout=600)
    except subprocess.TimeoutExpired:
        portable.kill_group(proc)      # the plugin's Chromium and node children too
        proc.communicate()
        raise _Stopped("python-error", f"{st.run}: timed out after 10 minutes")
    try:
        out = json.loads(res.read_text()) if res.exists() else {"error": (stderr or stdout)[-2000:]}
    except ValueError:
        out = {"error": f"the plugin's result could not be read: {(stderr or stdout)[-1500:]}"}
    job.unlink(missing_ok=True)
    res.unlink(missing_ok=True)
    ctx.logs += out.get("logs") or []
    if "error" in out:
        (r.run_dir / "output.md").write_text(out.get("traceback") or out["error"])
        raise _Stopped("python-error", f"{st.run}: {out['error']}")
    ctx.saved += out.get("saved") or []
    ctx.assets += out.get("assets") or []
    return Document.parse(out["doc_text"], whole_code(st))


# -- step plugins (subprocess protocol, engine/step_host.py) ------------------------------------------------

def _step_plugin(step: Step):
    """(Plugin, manifest dict) for a plugin step; _Stopped when there is no valid step plugin of that name."""
    from dockitchen.plugins import registry
    try:
        p = registry.find("step", str(step.plugin))
    except registry.PluginError as e:
        raise _Stopped("python-error", f"plugin {step.plugin}: {e.reason}")
    if not isinstance(p.obj, dict):
        raise _Stopped("python-error", f"plugin {step.plugin} ({p.source}): a step plugin is a manifest dict")
    problems = registry.step_manifest_problems(p.obj)
    if problems:
        raise _Stopped("python-error", f"plugin {step.plugin} ({p.source}): {'; '.join(problems)}")
    return p, p.obj


def _plugin_code_hash(step: Step) -> str:
    from dockitchen.engine import step_host
    try:
        _, manifest = _step_plugin(step)
    except _Stopped:
        return "missing"
    return step_host.code_hash(manifest)


def _doc_sources(doc: str) -> dict[str, str]:
    """name -> absolute path of each file under the document's sources/ folder."""
    root = doc_paths(doc).root / "sources"
    if not root.is_dir():
        return {}
    return {p.relative_to(root).as_posix(): str(p.resolve()) for p in sorted(root.rglob("*")) if p.is_file()}


ANSWERS_DIR = "model-answers"     # a plugin step's run: each model callback's answer, <n>.md in call order


def plugin_answers(run: Path) -> list[str]:
    """The model answers a plugin step's run recorded, in call order (replay and check-replay feed them back)."""
    d = Path(run) / ANSWERS_DIR
    if not d.is_dir():
        return []
    files = [f for f in d.iterdir() if f.suffix == ".md" and f.stem.isdigit()]
    return [f.read_text() for f in sorted(files, key=lambda f: int(f.stem))]


def plugin_max_calls(name: str) -> int:
    """The step plugin's manifest `max_calls` (default 1): the most model calls one run may make, for the app's estimate.
    When the manifest sets it, the runner also refuses a call past it (a model error the step hears about)."""
    from dockitchen.plugins import registry
    try:
        n = registry.find("step", name).obj.get("max_calls")
    except (registry.PluginError, AttributeError):
        return 1
    return n if type(n) is int and n >= 1 else 1


def image_maker_for(doc: str, template: Optional[dict] = None) -> Optional[str]:
    """The step plugin the document's Make image button runs (2026-12-14): the name in `image_maker_setting`, which
    see. Many callers want only the name; Make image itself also reads the params."""
    found = image_maker_setting(doc, template)
    return found[0] if found is not None else None


def image_maker_setting(doc: str, template: Optional[dict] = None) -> Optional[tuple[str, dict]]:
    """(plugin, params) of the document's image maker (0.2.11): the template snapshot's `image_maker`, else the
    workspace's (or org pack's) `defaults.image_maker`, in either form (`<name>` or `{plugin: <name>, params: {...}}`,
    engine/image_maker.py). Whichever setting wins is used whole: params are never merged. None when neither is set,
    the winning setting is malformed or its name is no step plugin; a template that names a missing (or malformed)
    maker never falls back to the company-wide one (that is a template error, `validate` says so). `template` is the
    snapshot's template data when the caller already read it (None reads it here)."""
    from dockitchen.engine import image_maker as im
    from dockitchen.plugins import registry
    found = im.split(_image_maker_value(doc, template)[1])
    if found is None:
        return None
    try:
        registry.find("step", found[0])
    except registry.PluginError:
        return None
    return found


def _image_maker_value(doc: str, template: Optional[dict] = None) -> tuple[str, object]:
    """(where the winning setting is written, its value as written): the template snapshot's `image_maker`, else
    `defaults.image_maker`."""
    from dockitchen.engine import templates_lib as tl
    from dockitchen.workspace import settings
    if template is None:
        try:
            snap = tl.read_snapshot(doc)
        except Exception:  # noqa: BLE001 - a broken snapshot is read as having no setting of its own
            snap = None
        template = snap.template if snap is not None else {}
    value = (template or {}).get("image_maker")
    if value:
        return "image_maker", value
    s = settings()
    return "defaults.image_maker", (s.defaults.get("image_maker") if s is not None else None)


def image_maker_problem(doc: str, template: Optional[dict] = None) -> Optional[str]:
    """What is wrong with the winning image maker setting's shape (0.2.11), or None. A malformed setting never stops
    anything: it reads as no maker (image_maker_setting), and status, make-image and `plugin check` say why."""
    from dockitchen.engine import image_maker as im
    key, value = _image_maker_value(doc, template)
    errs = im.errors(value, key)
    return errs[0] if errs else None


def _plugin_python(r: _Run, manifest: dict) -> tuple[Optional[str], list[str]]:
    """(interpreter, PYTHONPATH) for a step plugin (2026-12-14). With no `venv:` the engine's own interpreter and no
    PYTHONPATH; with one, the workspace's `venvs` entry (same lookup as template plugins), trust-checked like a template
    plugin's venv (trust.venv_items: binary, pyvenv.cfg, .pth, sitecustomize), and PYTHONPATH = a per-run shim folder
    holding only copies of dockitchen/__init__.py and step_api.py (never the engine's site-packages, which would shadow
    the venv's own packages) plus the workspace's plugin_pythonpath. _drop_shim removes the shim after the run."""
    name = manifest.get("venv")
    if not name:
        return None, []
    from dockitchen.workspace import settings
    ws = settings()
    py = ws.venvs.get(str(name))
    if py is None:
        raise _Stopped("python-error", f"plugin {r.step.plugin}: venv {str(name)!r} is not set in this workspace "
                                       f"(known: {', '.join(ws.venvs) or 'none'})")
    if not py.exists():
        raise _Stopped("python-error", f"plugin {r.step.plugin}: venv {str(name)!r} not found (looked for {py})")
    _trusted(r, lambda trust: trust.venv_items(str(name), py))     # the interpreter, as a template plugin's venv is
    return str(py), [str(_make_shim(r.run_dir))] + [str(p) for p in ws.plugin_pythonpath]


SHIM_FILES = ("__init__.py", "step_api.py")        # all `import dockitchen.step_api` needs; both import only the stdlib


def _make_shim(run_dir: Path) -> Path:
    """<run_dir>/.pyshim/dockitchen/ with plain copies of SHIM_FILES: no links, no shared temp state."""
    import dockitchen
    shim = Path(run_dir) / ".pyshim"
    (shim / "dockitchen").mkdir(parents=True, exist_ok=True)
    pkg = Path(dockitchen.__file__).resolve().parent
    for f in SHIM_FILES:
        shutil.copyfile(pkg / f, shim / "dockitchen" / f)
    return shim


def _drop_shim(run_dir: Path) -> None:
    """Remove what _make_shim made (only those files), so the run folder keeps none of it."""
    pkg = Path(run_dir) / ".pyshim" / "dockitchen"
    for f in SHIM_FILES:
        (pkg / f).unlink(missing_ok=True)
    for d in (pkg / "__pycache__",):
        if d.is_dir():
            for f in d.iterdir():
                f.unlink()
            d.rmdir()
    for d in (pkg, pkg.parent):
        try:
            d.rmdir()
        except OSError:
            pass


IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def _images_to_out(r: _Run, d: Document, ctx: Ctx) -> None:
    """Image elements pointing at one of the step's saved image assets get the file copied to
    images/out/<doc>-<sha256[:10]>.<ext> and repointed there, so it survives and is committed (2026-12-14). Same name
    means same bytes, so an existing file is left alone."""
    import hashlib
    import shutil
    root = doc_paths(r.doc).root
    saved = {_root_rel(r.doc, r.run_dir, n): n for n in ctx.saved if n.lower().endswith(IMAGE_EXTS)}
    for e in d.elements:
        if e.kind != "image" or not e.image or e.image.path not in saved:
            continue
        src = r.run_dir / saved[e.image.path]
        if src.is_symlink() or not src.resolve().is_relative_to(r.run_dir.resolve()):
            r.lines.append(f"image asset {saved[e.image.path]} not copied to images/out: "
                           f"a link or outside the run folder")
            continue
        ext = src.suffix.lower()
        rel = f"images/out/{r.doc}-{hashlib.sha256(src.read_bytes()).hexdigest()[:10]}{ext}"
        dest = root / rel
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
        e.image.path = rel


def _plugin(r: _Run, backend, fresh: bool) -> Document:
    """Run a step plugin as a subprocess (engine/step_host.py). Its model lines go through _call like any model call
    of the engine: a `call N:` block in call.md, the answer in model-answers/<n>.md (so replay counts and check-replay
    feeds back a plugin's answers like any step's), and a BackendError stops the step. The model is resolve_model(role,
    the line's model or the step's model:); unlike a writing call, the document's state `default_model` is not read,
    so a plugin's call follows the role's configured default. The step sees the secrets its manifest declares; a step
    file's `secrets:` may narrow that list (a name the manifest does not declare stops the step), never widen it."""
    from dockitchen.backends import ROLES, resolve_model
    from dockitchen.engine import step_host
    st = r.step
    _check_target(r)
    plugin, manifest = _step_plugin(st)
    r.prompt = f"(plugin step: {st.plugin})\n"
    r.lines.append(f"plugin {st.plugin} {plugin.source}")
    reused = _reuse_prior(r, fresh, is_reproducible(st))
    if reused is not None:
        return reused
    _trusted(r, lambda trust: trust.step_plugin_items(str(st.plugin), plugin.source, manifest))
    r.lines.append(f"code {step_host.code_hash(manifest)}")
    python, pythonpath = _plugin_python(r, manifest)
    if python:
        r.lines.append(f"interpreter {python}")
    secrets = [str(x) for x in manifest.get("secrets") or []]
    if st.extra.get("secrets") is not None:
        wanted = [str(x) for x in st.extra.get("secrets") or []]
        extra = [x for x in wanted if x not in secrets]
        if extra:
            raise _Stopped("python-error", f"plugin {st.plugin}: the step's secrets: names {', '.join(extra)}, which "
                                           f"the plugin's manifest does not declare (a step may only narrow "
                                           f"{', '.join(secrets) or 'its empty list'})")
        secrets = [x for x in secrets if x in wanted]

    answered, asked = [0], [0]
    ceiling = manifest.get("max_calls")       # a ceiling only when the manifest says it (a plugin without it: no limit)
    ceiling = ceiling if type(ceiling) is int and ceiling >= 1 else None

    def model_cb(role: str, system: str, user: str, model: Optional[str]) -> str:
        if role not in ROLES:
            raise step_host.ModelError(f"unknown role {role!r}; one of {', '.join(ROLES)}")
        asked[0] += 1
        if ceiling is not None and asked[0] > ceiling:     # the app showed "up to N calls": never more (2026-12-14)
            raise step_host.ModelError(f"plugin {st.plugin} may make at most {ceiling} model call"
                                       f"{'' if ceiling == 1 else 's'} a run (max_calls in its manifest)")
        text = _call(r, backend, system, user, model=resolve_model(role, model or st.model)).text
        answered[0] += 1
        (r.run_dir / ANSWERS_DIR).mkdir(exist_ok=True)
        (r.run_dir / ANSWERS_DIR / f"{answered[0]}.md").write_text(text)
        return text

    job = {"document": r.parent.render(), "target": st.target, "note": st.body,
           "params": dict(st.extra.get("params") or {}), "sources": _doc_sources(r.doc),
           "run_dir": str(r.run_dir.resolve()), "doc_root": str(doc_paths(r.doc).root.resolve())}
    try:
        res = step_host.run_plugin_step({**manifest, "secrets": secrets}, job, model_cb=model_cb,
                                        timeout=manifest.get("timeout") or step_host.DEFAULT_TIMEOUT,
                                        python=python, pythonpath=pythonpath)
    finally:
        _drop_shim(r.run_dir)
    r.lines += ["log:"] + [f"  {m}" for m in res.logs]
    if not res.ok:
        tail = "\n".join(res.stderr_tail)
        detail = f"plugin {st.plugin}: {res.error}" + (f"\n\nstderr (last {len(res.stderr_tail)} lines):\n{tail}"
                                                       if tail else "")
        (r.run_dir / "output.md").write_text(detail + "\n")
        raise _Stopped("python-error", detail)
    missing = [a for a in res.assets if not (r.run_dir / a).is_file()]
    if missing:
        raise _Stopped("python-error", f"plugin {st.plugin}: listed assets it did not write: {', '.join(missing)}")
    if res.reviews:
        (r.run_dir / "findings.json").write_text(json.dumps(res.reviews, indent=2, sort_keys=True) + "\n")
        r.lines.append(f"findings: {len(res.reviews)} review(s)")
    for name, text in res.variants.items():
        (r.run_dir / "variants").mkdir(exist_ok=True)
        (r.run_dir / "variants" / f"{name}.md").write_text(text)
    if res.variants:
        r.lines.append(f"variants: {', '.join(res.variants)}")
    if res.assets:
        r.lines.append(f"assets: {', '.join(res.assets)}")
    d = Document.parse(res.document, whole_code(st))
    ctx = Ctx(r.run_dir)
    ctx.saved = list(res.assets)
    _link_saved_images(r, d, ctx)
    _images_to_out(r, d, ctx)
    r.output = "\n".join(res.logs) + ("\n" if res.logs else "")
    _finish_ids(r, d, draft_document=st.scope == "document")
    return d


# -- conditions and role targets (template steps, Stage 2) ---------------------------------------------------

def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def condition_met(cond: str, d: Document, doc: str) -> tuple[bool, str]:
    """`when:` on a step: `missing section:<slug>`, `has section:<slug>`, `shape-fails` (the template's required
    shape check fails). Returns (met, why)."""
    cond = (cond or "").strip()
    slugs = {_slug(e.text) for e in d.elements if e.kind == "heading" and (e.level or 2) == 2}
    m = re.fullmatch(r"(missing|has) section:([a-z0-9-]+)", cond)
    if m:
        present = m.group(2) in slugs
        met = present if m.group(1) == "has" else not present
        return met, f"section {m.group(2)} is {'present' if present else 'missing'}"
    if cond in ("has images", "missing images"):
        has = any(e.kind == "image" and e.image and not e.image.placeholder for e in d.elements)
        return (has if cond == "has images" else not has), f"the document {'has' if has else 'has no'} images"
    if cond == "shape-fails":
        from dockitchen.engine.templates_lib import read_snapshot, required_shape, shape_problems
        snap = read_snapshot(doc)
        if snap is None:
            return False, "no template"
        probs = shape_problems(d.render(markers=False), required_shape(snap.template, snap.destinations),
                               list((snap.template.get("shape") or {}).get("checks") or []))
        return bool(probs), "; ".join(probs) or "shape ok"
    raise ValueError(f"unknown when: {cond!r} (missing section:<slug>, has section:<slug>, has images, "
                     f"missing images, shape-fails)")


def resolve_role(target: Optional[str], d: Document) -> Optional[str]:
    """Role targets: `section:<slug>` names the ## heading whose text slugs to <slug>; `first-paragraph` the first
    paragraph after the title. Other targets pass through."""
    if not target:
        return target
    m = re.fullmatch(r"section:([a-z0-9-]+)", target)
    if m:
        for e in d.elements:
            if e.kind == "heading" and _slug(e.text) == m.group(1):
                return e.id
        return None
    if target == "first-paragraph":
        return next((e.id for e in d.elements if e.kind == "paragraph"), None)
    return target


def _link_saved_images(r: _Run, d: Document, ctx: Ctx) -> None:
    """Images the code saved are referenced relative to the document root
    (build/sNNN/runs/NNN/img-x.png), so every later copy of the document resolves them."""
    run_dir = r.run_dir.resolve()
    saved = {n: _root_rel(r.doc, r.run_dir, n) for n in ctx.saved}
    for e in d.elements:
        if e.kind != "image" or not e.image:
            continue
        p = Path(e.image.path)
        if p.is_absolute():
            try:
                name = p.resolve().relative_to(run_dir).as_posix()
            except ValueError:
                continue
        else:
            name = e.image.path
        if name in saved:
            e.image.path, e.image.placeholder = saved[name], False
    target = r.step.target
    if r.step.scope == "image" and target in d.ids():
        img = d.get(target).image
        pngs = [n for n in ctx.saved if n.startswith("img-")]
        before = r.parent.get(target).image if target in r.parent.ids() else None
        if (img and before and img.path not in saved.values() and len(pngs) == 1
                and img.path == before.path):
            img.path, img.placeholder = saved[pngs[0]], False


def _image(r: _Run, backend_unused) -> Document:
    st = r.step
    _check_target(r)
    personas = _personas(r)
    el = r.parent.get(st.target)
    idx = r.parent.ids().index(st.target)
    near = [e for e in r.parent.elements[max(0, idx - 2):idx + 3] if e.kind == "paragraph"]
    user = IMAGE_PROMPT.format(target=st.target, alt=el.image.alt, caption=el.image.caption,
                               context="\n\n".join(e.text for e in near) or "(none)",
                               body=st.body.strip() or "(none)")
    system = "\n\n".join(p.text for p in personas)
    r.prompt = _prompt_md(system, user)
    (r.run_dir / "prompt.md").write_text(r.prompt)
    name = (st.backend or "none").removeprefix("images/")
    out = r.run_dir / f"img-{st.target.removeprefix('img:')}.png"
    start = None
    if st.action != "draft" and not el.image.placeholder:
        cand = doc_paths(r.doc).root / el.image.path
        start = cand if cand.is_file() else None
    try:
        result = get_image_backend(name).generate(system + "\n\n" + user, start, out)
    except NoImageBackend as e:
        raise _Stopped("no-image-backend", f"{e}; {st.target} stays a placeholder")
    r.calls += 1
    r.lines.append(f"image backend {name}: {result.record}")
    d = copy.deepcopy(r.parent)
    img = d.get(st.target).image
    img.path, img.placeholder = _root_rel(r.doc, r.run_dir, Path(result.path).name), False
    r.output = f"image saved: {img.path}\n"
    return d


# -- run ----------------------------------------------------------------------

def _write_run(r: _Run, d: Document) -> None:
    rd, st = r.run_dir, r.step
    parent_text, new_text = r.parent.render(), d.render()
    (rd / "prompt.md").write_text(r.prompt)
    (rd / "output.md").write_text(r.output)
    (rd / "notes.md").write_text(r.notes)
    diff = difflib.unified_diff(parent_text.splitlines(keepends=True),
                                new_text.splitlines(keepends=True),
                                fromfile=f"{st.after}/document.md", tofile=f"{st.id}/document.md")
    (rd / "diff.md").write_text("".join(diff))
    (rd / "document.md").write_text(new_text)
    (rd / "call.md").write_text(_call_body(r))


def _call_body(r: _Run, stop: Optional[_Stopped] = None) -> str:
    head = [f"# {r.step.id} run {r.run_dir.name}: {r.step.action}"
            + (f" {r.step.scope} {r.step.target}" if r.step.target else ""), ""]
    if stop:
        head += [f"STOPPED: {stop.reason}", "", stop.detail, ""]
    return "\n".join(head + r.lines) + "\n"


CHECK_REPLAY_MARKER = ".dockitchen-check-replay"     # check-replay writes it in its temp copy: the stash path


def _restore_kept(doc: str, step_id: str) -> None:
    """check-replay (engine/replaycheck.py) sets a non-reproducible step's folder aside so that the steps before it,
    which ran before its runs existed, do not see their ids as used; the folder comes back whole when the step is
    reached. Only in a check-replay copy: DOCKITCHEN_CHECK_REPLAY=1, the workspace holds the marker naming the stash,
    the stash is outside the workspace and the document inside it. Anywhere else this does nothing."""
    from dockitchen import workspace
    stash = os.environ.get("DOCKITCHEN_CHECK_REPLAY_KEPT")
    if not stash or os.environ.get("DOCKITCHEN_CHECK_REPLAY") != "1":
        return
    root = Path(workspace.settings().root).resolve()
    stash_dir = Path(stash).resolve()
    marker = root / CHECK_REPLAY_MARKER
    if not marker.is_file() or marker.read_text().strip() != str(stash_dir) or stash_dir.is_relative_to(root):
        return
    kept = stash_dir / step_id
    dest = doc_paths(doc).build / step_id
    if not kept.is_dir() or not dest.resolve().is_relative_to(root):
        return
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(kept), str(dest))
        return
    _merge_back(kept, dest)
    shutil.rmtree(kept)


def _merge_back(src: Path, dest: Path) -> None:
    """Move everything in `src` into the existing folder `dest`: folders merge, files replace, and a run folder that is
    already there is an error (never a run nested in a run)."""
    for p in src.iterdir():
        to = dest / p.name
        if p.is_dir() and to.is_dir():
            if dest.name == "runs":
                raise RuntimeError(f"check-replay: run {p.name} of {dest.parent.name} is already in the copy")
            _merge_back(p, to)
        else:
            if to.is_dir():
                shutil.rmtree(to)
            shutil.move(str(p), str(to))


def run_step(doc: str, step_id: str, backend, fresh: bool = False) -> RunResult:
    """Run one step. The pack personas it uses are first copied into the document (packs/snapshot.py), and every
    pack name resolves to that copy while it runs, so a replay never needs the pack."""
    from dockitchen import packs
    from dockitchen.packs import snapshot
    from dockitchen.workspace import WorkspaceError
    with packs.reading(doc):
        try:
            snapshot.take(doc, _persona_refs(_load(doc, step_id)))
        except (KeyError, WorkspaceError):    # no such step, or no voice: the run says so with its own message
            pass
        return _run_step(doc, step_id, backend, fresh)


def _run_step(doc: str, step_id: str, backend, fresh: bool = False) -> RunResult:
    step = _load(doc, step_id)
    _restore_kept(doc, step_id)
    if step.action == "publish":
        raise NotImplementedError("publish runs via the publish command")
    first = latest_run(doc, step_id) is None     # a step's first good run moves a head on its parent (branches)
    saved = step
    parent = latest_document(doc, step.after)
    if parent is None:
        raise RuntimeError(f"parent {step.after} has not run")
    r = _Run(doc=doc, step=step, parent=parent, run_dir=new_run(doc, step_id))
    when = step.extra.get("when")
    if when:
        try:
            met, why = condition_met(str(when), parent, doc)
        except ValueError as e:
            stop = _Stopped("error", str(e))
            (r.run_dir / "call.md").write_text(_call_body(r, stop))
            return RunResult(step_id, r.run_dir, Stop(step_id, stop.reason, stop.detail), 0)
        r.lines.append(f"when {when}: {'met' if met else 'not met'} ({why})")
        if not met:      # nothing to do: the step passes its parent's document through, with no model call
            r.output = f"skipped: {when} is not met ({why})\n"
            r.notes = r.output
            d = copy.deepcopy(parent)
            _write_run(r, d)
            commit_run(doc, step_id, r.run_dir, step_inputs(doc, step_id))
            _advance_heads(doc, saved, first)
            return RunResult(step_id, r.run_dir, None, 0)
    if step.target and (step.target == "first-paragraph" or step.target.startswith("section:")):
        role = step.target
        step = copy.copy(step)
        step.target = resolve_role(role, parent)
        r.step = step
        if step.target is None:
            stop = _Stopped("missing-target", f"no {role} in the document of {step.after}")
            (r.run_dir / "call.md").write_text(_call_body(r, stop))
            return RunResult(step_id, r.run_dir, Stop(step_id, stop.reason, stop.detail), 0)
        r.lines.append(f"target {role} is {step.target}")
    try:
        if step.action == "plugin":
            d = _plugin(r, backend, fresh)
        elif step.action == "python" or (_is_image_making(step) and step.run):
            d = _python(r, fresh)
        elif _is_image_making(step):
            d = _image(r, backend)
        elif step.action == "review":
            d = _review(r, backend)
        elif step.action == "edit":
            d = _edit(r)
        elif step.action == "revert":
            d = _revert(r)
        elif step.action == "guard":
            d = _guard(r)
        elif step.action == "score":
            d = _score(r, backend)
        elif step.action == "judge":
            d = _judge(r, backend)
        elif step.action in WRITING:
            d = _text_action(r, backend)
        else:
            raise ValueError(f"unknown action {step.action!r}")
    except UsageLimitError:     # no run is left behind: the same call runs again once the limit lifts
        _forget_run(r)
        raise
    except _Stopped as s:
        (r.run_dir / "call.md").write_text(_call_body(r, s))
        return RunResult(step_id, r.run_dir, Stop(step_id, s.reason, s.detail), r.calls)
    _write_run(r, d)
    commit_run(doc, step_id, r.run_dir, step_inputs(doc, step_id))
    _advance_heads(doc, saved, first)
    return RunResult(step_id, r.run_dir, None, r.calls)


def _advance_heads(doc: str, step: Step, first: bool) -> None:
    """The heads invariant (2026-12-09): a head is on the newest step of its version that has run. So a head moves
    only when a step after it runs well for the first time; saving, re-saving (keep-edit, retarget, a repick) or
    rerunning a step never moves one, and a step that stops or fails leaves the head where it was."""
    if first:
        from dockitchen.engine import branches     # late: branches imports the runner
        branches.advance_heads(doc, step)
