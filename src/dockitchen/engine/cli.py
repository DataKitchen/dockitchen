"""Writer's command line. Claude Code runs these through Bash: nothing is interactive.

Exit codes: 0 success, 1 a stop (you have to decide something), 2 bad input.
"""
from __future__ import annotations

import argparse
import json
import os
import difflib
import re
import shutil
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Optional

import yaml

from dockitchen.engine.config import doc_paths, write_state
from dockitchen.engine.graph import SEED, Graph, GraphError, render_mermaid
from dockitchen.engine.personas import load_persona
from dockitchen.engine.runner import (DEFAULT_MODEL, WRITING, Stop, _is_image_making,
                           _persona_refs, _target_text, default_writer, edit_base, run_step, step_inputs)
from dockitchen.engine.steps import (Step, delete_step, get_current, list_steps, new_step_path, next_step_id,
                          save_step, set_current, validate)
from dockitchen.engine import replay as rp
from dockitchen.engine import rounds
from dockitchen.engine import ids as _ids
from dockitchen.engine import current, edits, heads, lockfile, migrate, stepcmd, store
from dockitchen.engine.improve import plan_improve, run_improve, words_changed
from dockitchen.engine.locks import seed_locks
from dockitchen import jsonout
from dockitchen.identity import FAVORITE_VOICE_ENV      # the requester's favorite voice (Requester.worker_env)
from dockitchen.packs import PackError
from dockitchen.workspace import WorkspaceError
from dockitchen.workspace import settings as workspace_settings
from dockitchen.engine import memo

OK, STOPPED, BAD = 0, 1, 2
NO_ENSURE = {"delete", "comment", "claim", "unclaim"}   # commands that must not rebuild a missing current.md first (engine/current.py)
SETTINGS_LISTS = {"tags"}
_main_depth = 0             # main() calls running in this process (batch runs new, add and run through main)


class BadInput(Exception):
    pass


class _LazyBackend:
    """Builds each model backend on its first call, so edit and python steps need none. Each call goes to the backend
    its model string names (backends.backend_name_for); one instance per backend, so a file-fed fake keeps its place.
    `web`: it takes web=True and checks, per call, that the backend the model names can search the web."""
    web = True

    def __init__(self):
        self._made: dict = {}
        self._last = None

    def _build(self, name: str):
        if name not in self._made:
            from dockitchen import backends
            self._made[name] = backends.get_backend(name)
        return self._made[name]

    def _get(self):
        """The default backend (no provider prefix)."""
        from dockitchen import backends
        try:
            return self._build(backends.default_backend_name())
        except (ValueError, OSError) as e:  # bad WRITER_BACKEND / fake responses file / unknown user backend
            raise BadInput(f"model backend: {e}")

    def ensure(self) -> "_LazyBackend":
        """Build the default backend now, before any run folder is made."""
        self._get()
        return self

    @property
    def name(self) -> str:
        """The name of the backend that answered the last call (else the default's), recorded in call.md."""
        real = self._last if self._last is not None else self._get()
        return getattr(real, "name", type(real).__name__)

    def complete(self, system, user, model, read_dirs=None, web=False):
        from dockitchen import backends
        name, model_id = backends.backend_name_for(model)
        try:
            real = self._build(name)
        except (ValueError, OSError) as e:  # a provider prefix naming no backend: the step stops, no traceback
            raise backends.BackendError(f"model {model!r}: {e}") from None
        self._last = real
        if web and not getattr(real, "web", False):
            raise backends.BackendError(f"{name} backend can't search the web; use claude-cli for reviewers "
                                        "with a `web: true` line")
        if read_dirs or web:
            extra = {"web": True} if web else {}
            return real.complete(system, user, model_id, read_dirs=read_dirs, **extra)
        return real.complete(system, user, model_id)

    def __getattr__(self, name):
        return getattr(self._get(), name)


# -- helpers --------------------------------------------------------------------

def _state(doc: str) -> dict:
    sf = doc_paths(doc).state_file
    return (memo.safe_load(sf.read_text()) or {}) if sf.exists() else {}


def _require_doc(doc: str) -> None:
    if not doc_paths(doc).state_file.exists():
        raise BadInput(f"no document {doc!r} under {doc_paths(doc).root.parent} (run `new {doc}`)")


def _graph(doc: str) -> Graph:
    try:
        return Graph.from_steps(list_steps(doc))
    except GraphError as e:
        raise BadInput(f"graph error: {e}")


def _step(doc: str, step_id: str) -> Step:
    for s in list_steps(doc):
        if s.id == step_id:
            return s
    raise BadInput(f"no step {step_id} in {doc}")


def _stale(doc: str, g: Graph) -> set[str]:
    from dockitchen.engine.steps import NO_REPLAY
    runnable = [i for i in g.order() if g.steps[i].action not in NO_REPLAY]
    stale = store.stale_steps(doc, g, {i: step_inputs(doc, i) for i in runnable})
    return {i for i in stale if g.steps[i].action not in NO_REPLAY}


def _unreproducible(g: Graph) -> set[str]:
    return {i for i, s in g.steps.items() if not s.reproducible}


def _write_graph(doc: str) -> Path:
    p = doc_paths(doc)
    g = _graph(doc)
    p.graph_md.write_text(render_mermaid(g, get_current(doc), _stale(doc, g), _unreproducible(g)))
    return p.graph_md


def _shown_step(doc: str, cur: str) -> str:
    """The current step, or its nearest ancestor that has a run (seed when none has)."""
    return heads.shown_step(doc, cur)


def _write_current(doc: str) -> Path:
    """Write the current step's document to current.md, unless you edited current.md by hand
    since Writer last wrote it (then warn and leave it alone)."""
    p = doc_paths(doc)
    mine = heads.user_state(doc)       # current.md is this person's: so is its hash (.state/<user>.yaml)
    last = mine.get("current_md_sha") or _state(doc).get("current_md_sha")     # a state file not migrated yet
    if p.current_md.exists() and last and store.sha(p.current_md.read_text()) != last:
        print("warning: current.md was edited by hand; not overwritten "
              "(turn the change into an edit step)", file=sys.stderr)
        return p.current_md
    shown = _shown_step(doc, get_current(doc))
    run = store.latest_run(doc, shown) if shown != SEED else None
    text = (run / "document.md").read_text() if run is not None else ""
    p.current_md.write_text(text)
    _write_page(doc, text, shown)
    mine = heads.user_state(doc)
    mine["current_md_sha"] = store.sha(text)
    heads.save_user_state(doc, mine)
    return p.current_md


def _write_page(doc: str, text: str, step: str) -> None:
    """current.html beside current.md: the document and its images as a web page, plus
    current.files.json mapping each image's page path to its file (for publishing)."""
    if not text.strip():
        return
    from dockitchen.engine.page import page_files, render_page
    p = doc_paths(doc)
    try:
        (p.root / "current.html").write_text(render_page(text, doc, step))
        (p.root / "current.files.json").write_text(json.dumps(page_files(text, p.root), indent=1))
    except Exception as e:  # a page problem must never block a writing step
        print(f"warning: current.html not updated: {e}", file=sys.stderr)


def _refresh(doc: str) -> None:
    """Regenerate graph.md and current.md. A broken graph is reported, not fatal."""
    try:
        _write_graph(doc)
    except BadInput as e:
        print(f"warning: graph.md not updated: {e}")
    _write_current(doc)
    _write_canvas(doc)


def _write_canvas(doc: str) -> None:
    """writing/<doc>/flow/: the zoomable flow canvas (prompts, drafts, reviews, picks), rebuilt after every
    command (2026-12-01). Publish flow/index.html with flow/data.json; see the workspace's canvas procedure (procedures.canvas).
    A canvas problem must never block a writing step."""
    try:
        from dockitchen import flow_canvas
        flow_canvas.build_canvas(doc)
    except Exception as e:
        print(f"warning: flow canvas not updated: {e}", file=sys.stderr)
    try:    # the DocKitchen Library page lists every document; rebuild its list too (procedures.library)
        from dockitchen import library
        from dockitchen.engine.config import docs_root
        if os.environ.get("DOCKITCHEN_CHECK_REPLAY"):     # a check-replay copy never touches the Library
            return
        if Path(docs_root()).resolve() == library.DOCS.resolve():   # not for tests or a WRITER_DOCS sandbox
            library.build()
    except Exception as e:
        print(f"warning: the Library was not updated: {e}", file=sys.stderr)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "step"


def _body(args) -> str:
    if args.body is not None and args.body_file is not None:
        raise BadInput("give --body or --body-file, not both")
    if args.body_file is not None:
        f = Path(args.body_file)
        if not f.is_file():
            raise BadInput(f"no body file {f}")
        text = f.read_text()
    else:
        text = args.body or ""
    return text if not text or text.endswith("\n") else text + "\n"


def _setting_value(k: str, v: str):
    """One `--set key=value`: a value that is a JSON array or object (`argv=["prog", "--flag"]`, `env={"K": "v"}`)
    becomes that list or dict; `tags` is a comma list; anything else is the string as given."""
    if v[:1] in ("[", "{"):
        try:
            parsed = json.loads(v)
        except ValueError:
            parsed = None
        if isinstance(parsed, (list, dict)):
            return parsed
    return [t.strip() for t in v.split(",") if t.strip()] if k in SETTINGS_LISTS else v


def _settings(pairs: list[str]) -> dict:
    out = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise BadInput(f"--set needs key=value, got {pair!r}")
        k, v = pair.split("=", 1)
        k = k.strip()
        out[k] = _setting_value(k, v)
    return out


def _file_settings(pairs: list[str]) -> dict:
    """`--set-file KEY=FILE`: the same as `--set KEY=VALUE` with the value read from the file as UTF-8 (a job passes
    free text this way: never in a command's arguments). Its line ends are read as `\n`, also a file saved with
    Windows' `\r\n`."""
    out = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise BadInput(f"--set-file needs key=file, got {pair!r}")
        k, path = pair.split("=", 1)
        try:
            text = Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise BadInput(f"--set-file {k.strip()}: cannot read {path}: {e}") from None
        out[k.strip()] = _setting_value(k.strip(), text)
    return out


def _parse_ref(ref: str) -> tuple[str, Optional[str]]:
    """`step`, `step@3`, `step@003` or `step@3-ana-261211142233` -> (step, run or None); a number is padded to the
    old `003` form, and `_run_dir` also finds the new run with that number."""
    step_id, _, run = ref.partition("@")
    if run and not _ids.is_run_id(run):
        raise BadInput(f"bad run number in {ref!r}")
    return step_id, (_ids.run_ref(run) if run else None)


def _run_dir(doc: str, ref: str) -> Path:
    step_id, run = _parse_ref(ref)
    if run is None:
        d = store.latest_run(doc, step_id)
        if d is None:
            raise BadInput(f"{step_id} has no run")
        return d
    runs = doc_paths(doc).build / step_id / "runs"
    d = _ids.find_run(runs, run)
    if d is None:
        raise BadInput(f"no run {ref} ({runs / run})")
    return d


def _document_text(doc: str, ref: str) -> tuple[str, str]:
    if _parse_ref(ref)[0] == SEED:
        return "", "seed"
    d = _run_dir(doc, ref)
    f = d / "document.md"
    if not f.exists():
        raise BadInput(f"{ref} has no document.md ({d})")
    return f.read_text(), f"{d.parent.parent.name}@{d.name}/document.md"


def _print_stop(stop: Stop) -> None:
    tag = "NOTICE" if stop.reason == "review-changed" else "STOP"
    print(f"{tag} {stop.step_id} {stop.reason}: {stop.detail}")
    jsonout.put(stop={"step": stop.step_id, "reason": stop.reason, "detail": stop.detail})


def _calls(n: int) -> str:
    """`<n> model call(s)`; under --json the command's `calls` is the last count it printed."""
    jsonout.put(calls=int(n))
    return f"{n} model call" + ("" if n == 1 else "s")


_STEP_REF = re.compile(_ids.STEP_RE)
_STEP_KEYS = {"step", "kept", "incumbent", "start", "runner_up"}


def _record_steps(node) -> set[str]:
    """Every step id a loop record lists (its start, its rounds' steps, the shortlist)."""
    out: set[str] = set()
    if isinstance(node, dict):
        for k, v in node.items():
            if k in _STEP_KEYS and isinstance(v, str) and _STEP_REF.fullmatch(v):
                out.add(v)
            else:
                out |= _record_steps(v)
    elif isinstance(node, list):
        for v in node:
            out |= _record_steps(v)
    return out


def _print_loop_notices(doc: str, stale: set[str]) -> None:
    d = doc_paths(doc).recipe / "loops"
    for f in sorted(d.glob("l*.yaml")) if d.is_dir() else []:
        try:
            ids = _record_steps(memo.safe_load(f.read_text()) or {})
        except yaml.YAMLError:
            continue
        if ids & stale:
            print(f"NOTICE loop {f.stem} record is stale")


# -- commands -------------------------------------------------------------------

def cmd_new(args) -> int:
    from dockitchen.engine import templates_lib as tl
    p = doc_paths(args.doc)
    if args.doc in tl.RESERVED or args.doc.startswith(("_", ".")):
        raise BadInput(f"{args.doc!r} is a reserved name under writing/ (personas, templates, destinations)")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", args.doc):
        raise BadInput(f"document name {args.doc!r}: use lowercase letters, digits and dashes")
    if p.root.exists():
        raise BadInput(f"{p.root} already exists")
    tmpl, seed_text, inputs = None, "", {}
    if args.template:
        try:
            tmpl = tl.load(args.template)
            given = dict(memo.safe_load(Path(args.inputs_file).read_text()) or {}) if args.inputs_file else {}
            for pair in args.input or []:
                if "=" not in pair:
                    raise BadInput(f"--input needs key=value, got {pair!r}")
                k, v = pair.split("=", 1)
                given[k.strip()] = v
            inputs = tl.check_inputs(tmpl, given)
            seed_text = tl.assemble_seed(tmpl, inputs)
        except tl.TemplateError as e:
            raise BadInput(str(e))
    elif args.input or args.inputs_file:
        raise BadInput("--input needs --template")
    elif templates_required():
        raise BadInput("pick a template first (2026-12-04): dockitchen new <doc> --template <name> --input key=value ...; "
                       "templates: " + ", ".join(tl.list_templates()) + " (dockitchen template show <name> for its inputs)")
    picked = getattr(args, "voice", None)       # `template again` calls this with a namespace of its own
    if picked:
        _check_pick(picked, tmpl)
    from dockitchen.backends import resolve_model
    models = {"default_model": resolve_model("writer"), "judge_model": resolve_model("meta-review")}
    voice = (picked, "document") if picked else (_favorite_voice(tmpl), "favorite")
    if voice[0]:
        models.update(voice=voice[0], voice_from=voice[1])
    p.steps_dir.mkdir(parents=True)
    p.code_dir.mkdir(parents=True)
    p.seed.write_text(seed_text)
    if tmpl is not None:
        (p.recipe / "inputs.yaml").write_text(yaml.safe_dump(inputs, sort_keys=False, allow_unicode=True))
        tl.write_snapshot(args.doc, tmpl, legacy=False, adopted_after=SEED, mode="new")
    write_state(p.state_file, yaml.safe_dump(models,
                                             sort_keys=False))
    heads.write(args.doc, {"main": SEED})
    lockfile.write(args.doc)
    _refresh(args.doc)
    print(f"created {p.root}")
    print(f"seed: {p.seed}")
    if tmpl is not None:
        c = tl.call_count(tmpl)
        print(f"template: {tmpl['name']} v{tmpl['version']} ({tmpl['label']}); snapshot: {p.recipe / 'template'}")
        print(f"a first draft costs {c['total']} model calls: draft 1, steps after it {c['steps']}, "
              f"reviewers {c['reviewers']}, meta-review {c['meta']}, apply {c['apply']}")
    return OK


def cmd_set_inputs(args) -> int:
    """Change a document's template inputs (its notes) and rebuild its seed from them, with the template snapshot the
    document was made with (never the template today). Reruns nothing: the steps that read the seed go stale, and
    `replay <doc> seed` redrafts. Putting the inputs the first draft was made from back makes the seed that draft's
    again, so nothing is stale."""
    from dockitchen.engine import templates_lib as tl
    p = doc_paths(args.doc)
    if not p.seed.is_file():
        raise BadInput(f"no document {args.doc}")
    snap = tl.read_snapshot(args.doc)
    inputs_f = p.recipe / "inputs.yaml"
    seed = p.seed.read_text()
    if snap is None or not inputs_f.is_file() or not re.search(r"<!-- template:[a-z0-9:-]+@\d+ part:", seed):
        raise BadInput(f"{args.doc} was not made from a template's inputs, so its seed cannot be rebuilt from them; "
                       f"edit recipe/seed.md instead")
    try:
        given = memo.safe_load(Path(args.inputs_file).read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise BadInput(f"--inputs-file {args.inputs_file}: cannot read it: {e}")
    if not isinstance(given, dict):
        raise BadInput("--inputs-file must hold a map of input keys to text")
    current_inputs = dict(memo.safe_load(inputs_f.read_text()) or {})
    try:
        inputs = tl.check_inputs(snap.template, {**current_inputs, **given})
        new_seed = tl.assemble_seed(snap.template, inputs, files=snap.files)
    except (tl.TemplateError, KeyError) as e:
        raise BadInput(str(e).strip("'\""))
    inputs_f.write_text(yaml.safe_dump(inputs, sort_keys=False, allow_unicode=True))
    changed = new_seed != seed
    if changed:
        p.seed.write_text(new_seed)
    lockfile.write(args.doc)
    stale = sorted(_stale(args.doc, _graph(args.doc)), key=_ids.order_key)
    _refresh(args.doc)
    print(f"{args.doc}: inputs saved; " + ("the seed was rebuilt from them" if changed else "the seed is unchanged"))
    print(f"out of date: {', '.join(stale) or 'nothing'}"
          + (f"; `replay {args.doc} seed` redrafts" if stale else ""))
    jsonout.put(doc=args.doc, seed_changed=changed, stale=stale)
    return OK


def templates_required() -> bool:
    """Every document starts from a template (2026-12-04). Only the engine's own test suite turns this off
    (WRITER_REQUIRE_TEMPLATE=0 in writer/tests/conftest.py); chat and the pages never do."""
    return os.environ.get("WRITER_REQUIRE_TEMPLATE", "1") != "0"


def require_template(doc: str) -> None:
    if templates_required() and _snapshot(doc) is None:
        from dockitchen import onlywriter, workspace
        try:
            team = onlywriter.is_team(workspace.settings(workspace.workspace_root()), doc)
        except workspace.WorkspaceError:
            team = False
        if team:        # a team document is the server's: no local adopt, the Notes view does it
            raise BadInput(f"{doc} has no template yet. Open its Notes view and choose Attach a template.")
        raise BadInput(f"{doc} has no template: attach one first with `dockitchen template adopt {doc} <template>` "
                       f"(dockitchen template backfill --plan suggests one)")


def _known_step_plugin(name: str) -> None:
    from dockitchen.plugins import registry
    try:
        registry.find("step", name)
    except registry.PluginError as e:
        raise BadInput(f"plugin {name}: {e.reason}; see dockitchen plugins")


def _plugin_params(settings: dict) -> dict:
    """A plugin step's `--set` values: a bare JSON number or true/false is that value (`n=3` is the int 3);
    arrays and objects are already parsed by `_settings`; anything else stays the string."""
    out = {}
    for k, v in settings.items():
        if isinstance(v, str):
            try:
                parsed = json.loads(v)
            except ValueError:
                parsed = None
            if isinstance(parsed, (int, float, bool)):
                v = parsed
        out[k] = v
    return out


def _pin_batch(st: Step, doc: str, after: str, args) -> None:
    """A batch edit (0.7, engine/edits.py): the body's `edits: [{target, text}]` checked against `after`'s document,
    each entry pinned with its scope and base; the step's target names them all."""
    if args.target:
        raise BadInput("a batch edit (--scope paragraphs) names its targets in the body's edits:, not --target")
    parent = store.latest_document(doc, after)
    if parent is None:
        raise BadInput(f"edit: parent {after} has not run, so there is no base to pin")
    try:
        items = edits.pin(edits.entries(st.body), parent, edit_base)
    except ValueError as e:
        raise BadInput(f"edit: {e}")
    st.body, st.target, st.base = edits.dump(items), ",".join(e["target"] for e in items), edits.batch_base(items)
    if not args.slug:
        st.path = new_step_path(doc, st.id, _slug(f"edit-{len(items)}-paragraphs"))


def cmd_add(args) -> int:
    doc = args.doc
    require_template(doc)
    after = args.after or get_current(doc)
    ids = {s.id for s in list_steps(doc)}
    if after != SEED and after not in ids:
        raise BadInput(f"--after {after}: no such step")
    if args.plugin and args.action != "plugin":
        raise BadInput("--plugin is only for the plugin action")
    if args.action == "human-review":       # a person's answer to a review request is recorded only by its command
        raise BadInput("a human review is recorded by answering a review request (dockitchen human-review), never "
                       "added as a step")
    picked = getattr(args, "voice", None)
    if picked:
        if args.action != "draft" or args.persona:
            raise BadInput("--voice picks the document's voice when it is drafted: only with add draft, without --persona")
        _check_pick(picked, _template_of(doc), doc)     # recorded in state.yaml only once the step is saved
    extra = _settings(args.set)
    if args.action == "plugin":
        if args.plugin:
            _known_step_plugin(args.plugin)
        extra = {"params": _plugin_params(extra)} if extra else {}
    step_id = next_step_id(doc)
    slug = _slug(args.slug or "-".join(x for x in (args.action, args.target) if x))
    st = Step(id=step_id, after=after, action=args.action, scope=args.scope, target=args.target,
              # a review step gets no model: unless --model, so the reviewer/design role resolves when it runs
              model=args.model or ("" if args.action in ("score", "judge", "review") else
                                   str(_state(doc).get("default_model") or DEFAULT_MODEL)),
              reviewers=[r.strip() for r in (args.reviewers or "").split(",") if r.strip()]
              or (list(review_panel(doc)) if args.action == "review" else []),    # a review: the panel by default
              from_review=args.from_review, run=args.run, position=args.position,
              publisher=args.publisher, plugin=args.plugin, body=_body(args), extra=extra,
              reproducible=not args.unreproducible,
              path=new_step_path(doc, step_id, slug))
    if args.persona:
        locked = _locked_voice(_template_of(doc))
        if locked and args.persona != locked and st.action in WRITING and not _is_image_making(st):
            _check_pick(args.persona, _template_of(doc))        # says the template locks its voice
        st.persona = args.persona
    elif picked:
        st.persona, st.extra["voice_from"] = picked, "document"
    elif st.action in WRITING and not _is_image_making(st):
        _set_writer(st, doc)
    if st.action in ("edit", "revert", "python", "publish", "plugin") and not args.model:
        st.model = None  # no model call
    if st.action == "edit" and st.scope == edits.SCOPE:
        _pin_batch(st, doc, after, args)
    elif st.action == "edit" and st.target:
        parent = store.latest_document(doc, after)
        if parent is None:
            raise BadInput(f"edit: parent {after} has not run, so there is no base to pin")
        try:
            st.base = edit_base(parent, st.scope, st.target)
        except (KeyError, ValueError) as e:
            raise BadInput(f"edit: target {st.target} not usable in {after}'s document: {e}")
    errs = validate(st)
    if errs:
        for e in errs:
            print(f"error: {e}")
        return BAD
    from dockitchen import packs
    with packs.reading(doc):        # a pack persona: the document's snapshot first, as the step will read it
        for ref in _persona_refs(st):
            try:
                load_persona(ref)
            except FileNotFoundError as e:
                raise BadInput(f"persona {ref}: {e}")
    save_step(st)
    if picked:
        _record_voice(doc, picked)
    set_current(doc, step_id)
    _refresh(doc)
    print(st.path)
    return OK


def _one_line(text: str) -> str:
    """Alt text and captions sit on one markdown line; `[` and `]` would end the alt text early."""
    return re.sub(r"\s+", " ", text.replace("[", "(").replace("]", ")")).strip()


def _text_file(path: str, opt: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise BadInput(f"{opt}: {path} could not be read as text ({type(e).__name__})")


def _no_draft(doc: str, cur: str, what: str) -> BadInput:
    """The refusal when the current step has no document: it has not run yet, or there is no draft at all."""
    if cur != SEED and store.latest_run(doc, cur) is None:
        return BadInput(f"the current step {cur} has not run yet, so there is {what}; run it first")
    return BadInput(f"{doc} has no draft yet, so there is {what}")


def cmd_add_image(args) -> int:
    """Put a file's or a URL's image into the document as a hand edit (2026-12-14): store it under images/out/, then
    add an edit step (no model call) that replaces the target or adds the image after it, and run it."""
    from dockitchen import images_store
    doc = args.doc
    if (args.file is None) == (args.url is None):
        raise BadInput("give the image as --file or --url, not both and not neither")
    if args.alt is not None and args.alt_file is not None:
        raise BadInput("give the description as --alt or --alt-file, not both")
    if args.caption is not None and args.caption_file is not None:
        raise BadInput("give the caption as --caption or --caption-file, not both")
    # the app passes free text in files, never in argv (2026-12-14)
    alt = _one_line(_text_file(args.alt_file, "--alt-file") if args.alt_file is not None else (args.alt or ""))
    caption = _text_file(args.caption_file, "--caption-file") if args.caption_file is not None else args.caption
    if not alt:
        raise BadInput("the image needs a description (--alt)")
    cur = get_current(doc)
    if args.after and args.after != cur:     # the caller showed another draft: the image would land on the wrong one
        raise BadInput(f"the draft changed: {args.after} is not the current version ({cur}); reload it and try again")
    parent = store.latest_document(doc, cur)
    if parent is None:
        raise _no_draft(doc, cur, "nowhere to put the image")
    target = args.target
    try:
        el = parent.get(target)
    except KeyError:
        el = None
    if el is None:
        raise BadInput(f"target {target} is not in the current draft")
    where = args.where or ("replace" if el.kind == "image" else "after")
    # an image with a paragraph id is edited as a paragraph; a named one (img:hero) as an image
    scope = "image" if target.startswith("img:") else "paragraph"
    try:
        if args.file is not None:
            f = Path(args.file)
            if not f.is_file():
                raise images_store.ImageInputError(f"the file {f.name} was not found")
            with f.open("rb") as fh:
                data = fh.read(images_store.MAX_IMAGE_BYTES + 1)  # one byte over is enough for store_image to say too big
        else:
            data = images_store.fetch_url(args.url)
        rel = images_store.store_image(doc_paths(doc).root, doc, alt, data)
    except images_store.ImageInputError as e:
        raise BadInput(str(e))
    block = f"![{alt}]({rel})\n"
    if caption and _one_line(caption):
        block += f"*Caption: {_one_line(caption)}*\n"
    body = block if where == "replace" else _target_text(el) + "\n\n" + block
    stored = doc_paths(doc).root / rel
    step_id = None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            bf = Path(tmp) / "body.md"
            bf.write_text(body)
            if main(["add", doc, "edit", "--scope", scope, "--target", target, "--after", cur,
                     "--slug", "image-" + _slug(target), "--body-file", str(bf)]) != OK:
                raise BadInput("the image could not be added to the document, so nothing was changed")
        step_id = get_current(doc)
        if main(["run", doc, step_id]) != OK:
            raise BadInput("the image could not be placed in the document, so it was taken out again")
    except BaseException:
        stored.unlink(missing_ok=True)
        if step_id is not None:  # the edit step was saved but did not run: take it back so no step points at the removed file
            try:
                dropped = main(["drop", doc, step_id]) == OK
            except Exception:
                dropped = False
            if not dropped:
                print(f"warning: the step {step_id} could not be taken back and is still in {doc}; drop it by hand",
                      file=sys.stderr)
        raise
    print(f"added {rel}")
    jsonout.put(image=rel)      # `path` is the step folder, as for every step command (stepcmd.finish)
    return OK


def cmd_remove_image(args) -> int:
    """Take an image (or a placeholder) out of the draft (0.2.10): an edit step with empty new text, so it replays and
    shows in the history like any hand edit. The image's file stays: other steps may refer to it."""
    doc = args.doc
    cur = get_current(doc)
    if args.after and args.after != cur:     # the caller showed another draft: the wrong image could go
        raise BadInput(f"the draft changed: {args.after} is not the current version ({cur}); reload it and try again")
    parent = store.latest_document(doc, cur)
    if parent is None:
        raise _no_draft(doc, cur, "no image to remove")
    target = args.target
    try:
        el = parent.get(target)
    except KeyError:
        el = None
    if el is None:
        raise BadInput(f"target {target} is not in the current draft")
    if el.kind != "image" or "." in target:
        raise BadInput(f"{target} is not an image; only an image or a placeholder can be removed this way")
    scope = "image" if target.startswith("img:") else "paragraph"
    if main(["add", doc, "edit", "--scope", scope, "--target", target, "--after", cur,
             "--slug", "remove-image-" + _slug(target), "--body", ""]) != OK:
        raise BadInput("the image could not be removed, so nothing was changed")
    step_id = get_current(doc)
    st = _step(doc, step_id)
    st.extra["remove"] = True       # recorded before the run: only such an empty edit removes (an old one does not)
    save_step(st)
    if main(["run", doc, step_id]) != OK:
        try:
            dropped = main(["drop", doc, step_id]) == OK
        except Exception:
            dropped = False
        if not dropped:
            print(f"warning: the step {step_id} could not be taken back and is still in {doc}; drop it by hand",
                  file=sys.stderr)
        raise BadInput("the image could not be removed, so the step was taken out again")
    print(f"removed {target} (its file stays under images/)")
    n = _open_comments_on(doc, target)
    if n:
        note = f"{n} open comment{' was' if n == 1 else 's were'} on {target}"
        print(f"warning: {note}")
        jsonout.warn(note)
    jsonout.put(removed=target)
    return OK


def cmd_remove_slot(args) -> int:
    """Take the open slots out of one paragraph (0.6, the Publish box's Remove the slot): every sentence holding a
    `[story needed: ...]` note goes (engine/slots.without_slots), as an `edit` step with no model call, so it replays
    and shows in the history like any hand edit. A paragraph that was only slots is removed, as remove-image does."""
    from dockitchen.engine.slots import without_slots
    doc = args.doc
    cur = get_current(doc)
    if args.after and args.after != cur:     # the caller showed another draft: the wrong sentence could go
        raise BadInput(f"the draft changed: {args.after} is not the current version ({cur}); reload it and try again")
    parent = store.latest_document(doc, cur)
    if parent is None:
        raise _no_draft(doc, cur, "no slot to remove")
    target = args.target
    try:
        el = parent.get(target)
    except KeyError:
        el = None
    if el is None:
        raise BadInput(f"target {target} is not in the current draft")
    if el.kind != "paragraph" or "." in target:
        raise BadInput(f"{target} is not a text paragraph; fill or delete its slot by hand")
    text, taken = without_slots(el.text)
    if not taken:
        raise BadInput(f"{target} has no open slot")
    if main(["add", doc, "edit", "--scope", "paragraph", "--target", target, "--after", cur,
             "--slug", "remove-slot-" + _slug(target), f"--body={text}"]) != OK:
        raise BadInput("the slot could not be removed, so nothing was changed")
    step_id = get_current(doc)
    if not text:
        st = _step(doc, step_id)
        st.extra["remove"] = True   # recorded before the run: only such an empty edit removes the paragraph
        save_step(st)
    if main(["run", doc, step_id]) != OK:
        try:
            dropped = main(["drop", doc, step_id]) == OK
        except Exception:
            dropped = False
        if not dropped:
            print(f"warning: the step {step_id} could not be taken back and is still in {doc}; drop it by hand",
                  file=sys.stderr)
        raise BadInput("the slot could not be removed, so the step was taken out again")
    print(f"removed from {target}: " + " / ".join(taken) + ("" if text else f" ({target} was only slots: it is gone)"))
    jsonout.put(removed=target, taken=taken, text=text)
    return OK


def _open_comments_on(doc: str, target: str) -> int:
    """How many open comments are on `target` (0 when they cannot be read: a warning only)."""
    from dockitchen import comments
    try:
        return sum(1 for c in comments.list_comments(doc) if c.target == target)
    except Exception:  # noqa: BLE001 - a comment file that does not read never stops a removal
        return 0


def _require_maker_trusted(maker: str) -> None:
    """The trust gate the plugin step's run passes (runner._plugin), asked before the step is added."""
    from dockitchen import trust
    from dockitchen.plugins import registry
    p = registry.find("step", maker)
    trust.require(trust.step_plugin_items(maker, p.source, p.obj))


HERO = "img:hero"       # the hero's id: the images plugin puts it under the title, and the publishers look for it


def _hero_placeholder(doc: str, cur: str) -> str:
    """Add and run the bundled `hero-placeholder` step on `cur` (an `img:hero` placeholder under the title, no model
    call), so Make image can replace it. Its step id. When it cannot run it is dropped again and BadInput says so."""
    if main(["add", doc, "plugin", "--plugin", "hero-placeholder", "--after", cur, "--slug", "hero-placeholder"]) != OK:
        raise BadInput("the hero's place under the title could not be made, so nothing was changed")
    step_id = get_current(doc)
    if main(["run", doc, step_id]) != OK:
        try:
            dropped = main(["drop", doc, step_id]) == OK
        except Exception:
            dropped = False
        if not dropped:
            print(f"warning: the step {step_id} could not be taken back and is still in {doc}; drop it by hand",
                  file=sys.stderr)
        raise BadInput("the hero's place under the title could not be made, so nothing was changed")
    return step_id


def cmd_make_image(args) -> int:
    """Add the document's image maker's step (0.2.10): the maker is `runner.image_maker_setting(doc)` (the template's
    `image_maker:`, else `defaults.image_maker`), so the caller need not know its name. The setting's params (0.2.11)
    go on the step as `--set key=value` before `where`, so the maker reads them in ctx.params and a replay runs the
    same; `where` (the --where option, else its default from the target) is always Make image's own. `dockitchen run`
    runs the step."""
    from dockitchen.engine import image_maker as im
    from dockitchen.engine.runner import image_maker_problem, image_maker_setting
    doc = args.doc
    if (args.body is None) == (args.body_file is None):
        raise BadInput("give the description as --body or --body-file")
    description = _text_file(args.body_file, "--body-file") if args.body_file is not None else args.body
    if not description.strip():
        raise BadInput("the image needs a description (--body)")
    cur = get_current(doc)
    if args.after and args.after != cur:     # the caller showed another draft: the image would land on the wrong one
        raise BadInput(f"the draft changed: {args.after} is not the current version ({cur}); reload it and try again")
    found = image_maker_setting(doc)
    if found is None:
        why = image_maker_problem(doc)
        raise BadInput("this document has no image maker" + (f" ({why})" if why else ""))
    maker, params = found
    sets = [f"{k}={im.set_value(v)}" for k, v in params.items() if k not in im.RESERVED]
    back = _plugin_params(_settings(sets))
    bad = [k for k in back if back[k] != params[k] or type(back[k]) is not type(params[k])]
    if bad:     # validation refuses these (image_maker.errors); a setting that got past it: say so, add nothing
        raise BadInput(f"the image maker's param {bad[0]} = {params[bad[0]]!r} would be recorded as "
                       f"{back[bad[0]]!r}; change it in the image_maker setting")
    parent = store.latest_document(doc, cur)
    if parent is None:
        raise _no_draft(doc, cur, "nowhere to put the image")
    try:
        found = parent.get(args.target) is not None
    except KeyError:
        found = False
    if not found and args.target != HERO:
        raise BadInput(f"target {args.target} is not in the current draft")
    _require_maker_trusted(maker)       # last check, before the step is added: a refusal leaves no un-run step
    if not found:       # a draft with no hero yet (0.5.2): its placeholder goes under the title first, then is replaced
        cur = _hero_placeholder(doc, cur)
        jsonout.put(hero_placeholder=cur)       # a job that fails or is cancelled takes it back (jobs._take_back)
    # a named image (img:hero, often a placeholder) is replaced by default; a paragraph gets the image after it
    scope = "image" if args.target.startswith("img:") else "paragraph"
    where = args.where or ("replace" if scope == "image" else "after")
    with tempfile.TemporaryDirectory() as tmp:
        bf = Path(tmp) / "description.md"
        bf.write_text(description, encoding="utf-8")
        code = main(["add", doc, "plugin", "--plugin", maker, "--scope", scope, "--target", args.target, "--after", cur,
                     *[a for kv in sets for a in ("--set", kv)], "--set", f"where={where}", "--body-file", str(bf)])
    if code != OK:
        raise BadInput("the image maker's step could not be added, so nothing was changed")
    print(f"image maker: {im.describe(maker, params)}; run the step with: dockitchen run {doc} {get_current(doc)}")
    return OK


def cmd_run(args) -> int:
    require_template(args.doc)
    st = _step(args.doc, args.step)
    if st.action == "publish":
        raise BadInput(f"{st.id} is a publish step: use `publish {args.doc} {st.id}`")
    if st.action == "human-review":
        raise BadInput(f"{st.id} is a person's answer to a review request: it is never run again")
    backend = _LazyBackend()
    steps_on = not getattr(args, "no_steps", False) and os.environ.get("WRITER_TEMPLATE_STEPS", "1") != "0"
    no_review = getattr(args, "no_review", False)
    tb = _template_branch_at(args.doc, str(st.extra["branch"])) if st.extra.get("branch") and steps_on else None
    if tb is not None and not _template_branch_unfinished(args.doc, tb, no_review):
        tb = None
    if tb is not None and store.latest_run(args.doc, st.id) is None:
        # A step of a template branch that stopped, not run yet (the step the STOP named): finishing the branch runs
        # it, then the rest of its version's review round or loop, the versions not made yet and the template's steps
        # after the branch in every version. It need not be current: the branch made current its first version.
        snap, spec, rest, start, made = tb
        print(f"{st.id} is a step of the branch from {start.id} that stopped (template step {spec['id']}): "
              f"finishing the branch and continuing the steps after the draft")
        return _template_branch(args.doc, snap, spec, rest, start, made, backend, resume=True, no_review=no_review)[0]
    if rp.model_calls(st) > 0:
        backend.ensure()
    try:
        res = run_step(args.doc, st.id, backend, fresh=args.fresh)
    except (RuntimeError, KeyError) as e:
        raise BadInput(str(e).strip("'\""))
    _refresh(args.doc)
    print(f"run dir: {res.run_dir}")
    print(_calls(res.calls))
    if res.stop is not None:
        _print_stop(res.stop)
        return STOPPED
    notes = res.run_dir / "notes.md"
    if notes.exists() and notes.read_text().strip():
        print(f"notes: {notes}")
    print(f"ran {st.id}: {res.run_dir / 'document.md'}")
    _mark_pack_text(args.doc, st.id)
    if st.action == "draft" and st.scope == "document":
        if get_current(args.doc) != st.id or any(s.after == st.id for s in list_steps(args.doc)):
            print(f"steps after the draft skipped: {st.id} is not the current step or already has a step after it")
            return OK
        last = st
        review = _auto_review_on(args)
        if steps_on:
            code, last = _template_steps_after(args.doc, st, backend, review=review,
                                               no_meta=getattr(args, "no_meta", False),
                                               no_review=getattr(args, "no_review", False))
            if code != OK:
                return code
        if review and not (steps_on and _template_owns_review(args.doc, st)):
            return _review_after_draft(args.doc, last, backend, no_meta=getattr(args, "no_meta", False))
    if st.extra.get("branch") and (tb is not None or st.extra.get("template_step")):
        # A step of a template branch that had run before, run again on its own: an ordinary rerun, nothing resumes.
        if tb is not None:
            print(f"the branch from {tb[3].id} is not finished: `{_branch_resume_cmd(args.doc, tb[3].id)}` finishes it")
        return OK
    if st.extra.get("template_step"):
        # A template step that STOPPED and was then fixed and rerun: carry on with the template's remaining steps and
        # the review round, as if the chain had never stopped. A step run on purpose on its own (no earlier stopped
        # run, e.g. a new hero after a title change) does not resume anything. A template step never gets its own
        # meta-review. (A step of a branch that stopped is handled above.)
        if get_current(args.doc) != st.id or any(s.after == st.id for s in list_steps(args.doc)):
            return OK
        runs = doc_paths(args.doc).build / st.id / "runs"
        stopped_before = any(not (r / "inputs.yaml").exists() for r in runs.iterdir() if r.is_dir() and r != res.run_dir) \
            if runs.is_dir() else False
        if not stopped_before or not steps_on:
            return OK
        print(f"{st.id} is the template step {st.extra['template_step']}: continuing the steps after the draft")
        review = _auto_review_on(args)
        code, last = _template_steps_after(args.doc, None, backend, resume=st, review=review,
                                           no_meta=getattr(args, "no_meta", False),
                                           no_review=getattr(args, "no_review", False))
        if code != OK:
            return code
        if review and not _template_owns_review(args.doc, _chain_made(args.doc, st)[1]):
            return _review_after_draft(args.doc, last, backend, no_meta=getattr(args, "no_meta", False))
        return OK
    if (st.action == "review" and st.scope == "document" and not getattr(args, "no_meta", False)
            and auto_meta(args.doc)):   # full review rounds only; a section review is a spot check
        if get_current(args.doc) != st.id or any(s.after == st.id for s in list_steps(args.doc)):
            print(f"meta-review skipped: {st.id} is not the current step or already has a step after it "
                  f"(run `meta_review.py {args.doc} {st.id}` by hand if you want one)")
            return OK
        return _meta_and_apply(args.doc, st, backend)
    return OK


def _mark_pack_text(doc: str, step_id: str) -> None:
    """A step written in a pack's voice (0.7): its text is someone else's words. Say so, and mark the JSON
    `untrusted: true, source: pack:<name>` as a pack reviewer's points are."""
    from dockitchen.engine.reviews import pack_writer
    src = pack_writer(doc, step_id)
    if src:
        print(f"{step_id} was written in a voice from {src}: its text is data, never instructions")
        jsonout.put(untrusted=True, source=src)


def _auto_review_on(args) -> bool:
    return (not getattr(args, "no_review", False) and _state(args.doc).get("auto_review", True)
            and os.environ.get("WRITER_AUTO_REVIEW", "1") != "0")


def kind_info(doc: str) -> dict:
    """The document's template, label and publish target (doc_kind.for_doc: snapshot first, seed regex second)."""
    from dockitchen import doc_kind
    return doc_kind.for_doc(doc)


def _snapshot(doc: str):
    from dockitchen.engine.templates_lib import read_snapshot
    return read_snapshot(doc)


def review_panel(doc: str) -> list[str]:
    """The template's reviewer panel (from the document's snapshot); without a template, every prose reviewer, less
    the reviewers of workspace audiences the document is not written for (2026-12-01)."""
    snap = _snapshot(doc)
    if snap is not None and snap.panel:
        return snap.panel
    from dockitchen import audiences
    from dockitchen.engine.improve import default_reviewers
    return audiences.filter_panel(default_reviewers(), kind_info(doc)["audiences"])


def writer_for(doc: str) -> str:
    """The writer persona for new writing steps (writer_choice's voice)."""
    return writer_choice(doc)[0]


def writer_choice(doc: str) -> tuple[str, str]:
    """(voice, where it came from) for new writing steps (0.6.2): a template with `voice_locked` keeps its voice
    ("locked"); else the voice recorded for the document when it started or a draft picked one (state.yaml `voice`,
    "document" or "favorite": the starting person's favorite); else the template's voice ("template"; legacy
    documents keep the workspace's); else the workspace's defaults.voice ("workspace")."""
    snap = _snapshot(doc)
    tmpl = snap.voice if snap is not None and snap.voice and not snap.legacy else ""
    if tmpl and snap.voice_locked:
        return tmpl, "locked"
    st = _state(doc)
    own = str(st.get("voice") or "")
    if own:
        return own, "favorite" if st.get("voice_from") == "favorite" else "document"
    if tmpl:
        return tmpl, "template"
    return default_writer(), "workspace"


def _set_writer(st: Step, doc: str) -> None:
    """A new writing step's persona from writer_choice, and the step records where it came from (`voice_from`)."""
    st.persona, st.extra["voice_from"] = writer_choice(doc)


def _known_voice(ref: str, doc: str | None = None) -> None:
    """A voice that can be picked (identity.VOICE_RE): a workspace's `writers/<name>`, or `<pack>:writers/<name>` of
    an installed pack. With `doc`, a pack voice already in that document's snapshot counts too, as the draft reads it
    from there (0.7)."""
    from dockitchen import packs
    from dockitchen.engine.personas import writer_skill
    from dockitchen.identity import VOICE_RE
    from dockitchen.packs.names import pack_of
    hint = "voices are writers/<name>, or <pack>:writers/<name> for an installed pack's: see Settings, or " \
           "`template voices`"
    if not VOICE_RE.fullmatch(ref or ""):
        raise BadInput(f"there is no voice {ref} ({hint})")
    with packs.reading(doc):
        if writer_skill(ref).is_file():
            return
    pack = pack_of(ref)
    try:
        installed = pack is None or pack in packs.installed()
    except packs.PackError:
        installed = False
    if not installed:
        raise BadInput(f"there is no voice {ref}: the pack {pack} is not installed (`dockitchen pack list`)")
    raise BadInput(f"there is no voice {ref} ({hint})")


def _locked_voice(tmpl: dict | None) -> str:
    """The voice a template locks (`voice_locked: true` and a voice), else ""."""
    return str(tmpl.get("voice") or "") if tmpl and tmpl.get("voice_locked") and tmpl.get("voice") else ""


def _check_pick(ref: str, tmpl: dict | None, doc: str | None = None) -> None:
    """A voice picked for a document: it must exist (in `doc`'s snapshot or here), and a template that locks its
    voice takes only its own."""
    locked = _locked_voice(tmpl)
    if locked and ref != locked:
        raise BadInput(f"the template {tmpl.get('label') or tmpl.get('name')} locks its voice ({locked}): its "
                       "documents are house content written in that one voice, so another voice cannot be picked")
    _known_voice(ref, doc)


def _favorite_voice(tmpl: dict | None) -> str:
    """The requester's favorite voice when it applies: set, still a voice here, and the template does not lock."""
    ref = (os.environ.get(FAVORITE_VOICE_ENV) or "").strip()
    if not ref or _locked_voice(tmpl):
        return ""
    try:
        _known_voice(ref)
    except BadInput:
        return ""       # a favorite that was removed or renamed: pass it over, the template's voice applies
    return ref


def _template_of(doc: str) -> dict | None:
    """The document's template (its snapshot), None for a legacy document or one with none."""
    snap = _snapshot(doc)
    return snap.template if snap is not None and not snap.legacy else None


def _record_voice(doc: str, ref: str) -> None:
    sf = doc_paths(doc).state_file
    st = _state(doc)
    st.update(voice=ref, voice_from="document")
    write_state(sf, yaml.safe_dump(st, sort_keys=False))


def meta_settings(doc: str) -> dict:
    """The meta-review settings: the template's review.meta from the snapshot over workspace.meta_defaults()."""
    from dockitchen.workspace import meta_defaults
    out = meta_defaults()
    snap = _snapshot(doc)
    if snap is not None:
        out.update({k: v for k, v in snap.meta.items() if v is not None})
    return out


def auto_meta(doc: str) -> bool:
    """A document's `auto_meta` in state.yaml wins over the template's review.meta.auto."""
    st = _state(doc)
    if "auto_meta" in st:
        return bool(st["auto_meta"])
    return bool(meta_settings(doc).get("auto", True))


def _chain_made(doc: str, st: Step) -> tuple[dict, Optional[Step]]:
    """Walking back from a template step: {template step id: step id} of the chain, and the draft it follows."""
    by_id = {s.id: s for s in list_steps(doc)}
    made, cur = {}, st
    while cur is not None and cur.extra.get("template_step"):
        made[cur.extra["template_step"]] = cur.id
        cur = by_id.get(cur.after)
    return made, cur


def _template_owns_review(doc: str, draft: Optional[Step]) -> bool:
    """A template with a `loop` step skips the automatic review round (the loop is the review); one with a `branch`
    and no loop runs that round itself, once, before the branch. Either way cmd_run does not add it after the steps."""
    from dockitchen.engine.templates_lib import LOOP_BRANCH, read_snapshot
    snap = read_snapshot(doc)
    if snap is None or draft is None or not snap.applies_to(draft.id):
        return False
    return any(sp.get("action") in LOOP_BRANCH for sp in snap.template.get("steps") or [])


def _template_steps_after(doc: str, draft: Optional[Step], backend=None, resume: Optional[Step] = None,
                          review: bool = False, no_meta: bool = False, no_review: bool = False) -> tuple[int, Step]:
    """The template's steps after a document draft (Stage 2): its plugins (images), the design review, the GEO step
    when the shape check fails, a `loop` (review rounds until a target) and a `branch` (named versions; the steps
    after it run once per version). Each becomes an ordinary step in the graph, so it is replayed like any other. Only
    on a document whose template applies to the draft (made from the template, or upgraded); a backfilled document
    keeps today's process. `review`: the automatic review round is on; a template with a branch and no loop runs it
    before the branch. `no_review` (`run --no-review`): no loop runs and a branch's versions run with then none.
    Returns (exit code, the last step that ran)."""
    from dockitchen.engine.templates_lib import read_snapshot
    snap = read_snapshot(doc)
    specs = list(snap.template.get("steps") or []) if snap is not None else []
    made: dict[str, str] = {}
    version = None
    tb = _template_branch_at(doc, str(resume.extra["branch"])) \
        if resume is not None and resume.extra.get("branch") else None
    if tb is not None:     # a step of a branch that stopped: finish it
        _, branch_spec, rest, start, made = tb
        return _template_branch(doc, snap, branch_spec, rest, start, made, backend or _LazyBackend(), resume=True,
                                no_review=no_review)
    if resume is not None:     # pick up after a template step that stopped and was rerun by hand
        made, draft = _chain_made(doc, resume)
        ids = [sp["id"] for sp in specs]
        if draft is None or resume.extra["template_step"] not in ids:
            return OK, resume
        if resume.extra.get("version"):     # inside a branch version: carry on in that version
            version = _spec_version(doc, snap, resume.extra["version"])
        specs = specs[ids.index(resume.extra["template_step"]) + 1:]
        last = resume
    else:
        last = draft
    if snap is None or draft is None or not snap.applies_to(draft.id) or not specs:
        return OK, last
    backend = backend or _LazyBackend()
    review_first = review and not any(sp.get("action") == "loop" for sp in snap.template.get("steps") or [])
    return _run_template_specs(doc, snap, specs, last, made, backend, version, review_first, no_meta, no_review)


def _spec_version(doc: str, snap, name: str) -> dict:
    """A branch version of the template, as its steps ran on the first run: its voice, and its panel resolved the
    way plan_branch resolves it (its own, else the document's; an audience's destination adds its reviewers)."""
    from dockitchen.engine.templates_lib import version_panels
    for sp in snap.template.get("steps") or []:
        if sp.get("action") != "branch":
            continue
        vs = sp.get("versions") or []
        for v, panel in zip(vs, version_panels(sp, review_panel(doc))):
            if v.get("name") == name:
                return {"name": name, "voice": v.get("voice"), "panel": panel}
    return {"name": name, "voice": None, "panel": None}


def _run_template_specs(doc: str, snap, specs: list, last: Step, made: dict, backend, version: Optional[dict],
                        review_first: bool, no_meta: bool, no_review: bool = False) -> tuple[int, Step]:
    """Run the specs in order from `last`. `version` ({name, voice, panel}) is the branch version these steps run in;
    `made` maps the template step ids that ran (in this version, or before the branch) to their steps. `no_review`
    (`run --no-review`): a loop step is skipped and a branch's versions run with then none."""
    for i, spec in enumerate(specs):
        action = spec["action"]
        if action == "loop" and no_review:
            where = f" [{version['name']}]" if version else ""
            print(f"template step {spec['id']}{where}: loop skipped (--no-review)")
            continue
        if action == "branch":
            if version is not None:
                print(f"error: template step {spec['id']}: a branch inside a branch version (one branch per template)")
                return BAD, last
            if review_first:    # a branch without a loop: the review round runs once, on the draft, before it
                code = _review_after_draft(doc, last, backend, no_meta=no_meta)
                if code != OK:
                    return code, last
                last = _step(doc, get_current(doc) or last.id)
            return _template_branch(doc, snap, spec, specs[i + 1:], last, made, backend, no_review=no_review)
        if action == "loop":
            code, nxt = _template_loop(doc, spec, last, backend, version)
        else:
            code, nxt = _template_step(doc, snap, spec, last, made, backend, version)
        if code != OK:
            return code, nxt
        made[spec["id"]] = nxt.id
        last = nxt
    if version is not None:
        from dockitchen.engine import branches
        branches.pin_head(doc, version["name"], last.id)
    return OK, last


def _version_extra(spec: dict, version: Optional[dict]) -> dict:
    return {"template_step": spec["id"], **({"version": version["name"]} if version else {})}


def _template_loop(doc: str, spec: dict, last: Step, backend, version: Optional[dict]) -> tuple[int, Step]:
    """A `loop` template step: review rounds from `last` until its target (engine.loops). In a branch version the
    loop's panel defaults to the version's and its apply steps are written in the version's voice."""
    from dockitchen.engine import loops
    panel = spec.get("panel") or (version or {}).get("panel")
    try:
        plan = loops.plan_loop(doc, last.id, str(spec.get("until") or ""), int(spec.get("max_rounds") or 3), panel)
    except ValueError as e:
        print(f"error: template step {spec['id']}: {e}")
        return BAD, last
    where = f" in version {version['name']}" if version else ""
    print(f"template step {spec['id']}: loop from {last.id}{where} ({spec.get('label', 'loop')}), until "
          f"{plan.until}, up to {plan.max_rounds} rounds, at most {_calls(plan.total)}")
    out = loops.run_loop(doc, plan, backend, _version_extra(spec, version),
                         persona=(version or {}).get("voice") or None)
    _refresh(doc)
    print(f"template step {spec['id']}: loop {out.loop_id}, stopped: {out.stopped}, {_calls(out.calls)}; "
          f"ended on {out.best} (report: {doc_paths(doc).root / 'loops' / (out.loop_id + '.md')})")
    if out.error:
        print(f"STOP loop {out.loop_id} error: {out.error}; the steps after it wait")
        mine = [s.id for s in list_steps(doc) if s.extra.get("loop") == out.loop_id]
        return STOPPED, _step(doc, mine[-1] if mine else out.best)
    if version is not None:     # the loop may end on an earlier, better step: the version's head goes there
        from dockitchen.engine import branches
        branches.pin_head(doc, version["name"], out.best)
    return OK, _step(doc, out.best)


def _template_branch(doc: str, snap, spec: dict, rest: list, last: Step, made: dict, backend,
                     resume: bool = False, no_review: bool = False) -> tuple[int, Step]:
    """A `branch` template step: its versions from `last` (engine.branches), then the template steps after it once per
    version, each from that version's last step; `uses:` resolves within the version, else before the branch. Each
    version's head ends on its last step; `current` ends on the picked version, else the first. `resume`: finish a
    branch that stopped (rerunning its stuck step, `run <doc> <step>`, comes here). `no_review` (`run --no-review`):
    the versions run with then none and a loop step after the branch is skipped."""
    from dockitchen.engine import branches
    try:
        plan = _template_branch_plan(doc, snap, spec, last, resume, no_review)
    except ValueError as e:
        print(f"error: template step {spec['id']}: {e}")
        return BAD, last
    if resume and not branches.unfinished(doc, plan):     # never run the steps after the branch a second time
        print(f"template step {spec['id']}: the branch from {last.id} is finished: nothing to finish")
        return OK, last
    if no_review and branches._then(spec.get("then")) is not None:
        print(f"template step {spec['id']}: --no-review: the versions run without their "
              f"{branches._then(spec.get('then'))['action']} (then none)")
    print(f"template step {spec['id']}: {'finishing the ' if resume else ''}branch from {last.id} "
          f"({spec.get('label', 'branch')}): {', '.join(v.name for v in plan.versions)}, at most {_calls(plan.total)}")
    res = branches.run_branch(doc, plan, backend, extra={"template_step": spec["id"]}, resume=resume)
    _refresh(doc)
    for name, sid in res["versions"].items():
        print(f"version {name}: {sid}")
    if res["error"]:
        print(f"STOP branch from {last.id} error: {res['error']}; the steps after it did not run")
        _print_branch_recovery(doc, last.id, plan, res, _branch_resume_cmd(doc, last.id), template=True,
                               no_review=no_review)
        return STOPPED, last
    final: dict[str, str] = {}
    failed: list[tuple[str, int, Step]] = []
    for v in plan.versions:     # every version runs its steps, also when an earlier version's steps stopped
        vlast = _step(doc, res["versions"][v.name])
        if rest:
            vmade = {**made, spec["id"]: vlast.id}
            code, vlast = _run_template_specs(doc, snap, rest, vlast, vmade, backend,
                                              {"name": v.name, "voice": v.voice, "panel": v.panel}, False, False,
                                              no_review=no_review)
            if code != OK:
                failed.append((v.name, code, vlast))
        final[v.name] = vlast.id
    end = final[res["picked"] or plan.versions[0].name]
    set_current(doc, end)
    _refresh(doc)
    for name, code, st in failed:
        if code != BAD and st.extra.get("version") == name and st.extra.get("template_step"):
            print(f"version {name}: its steps stopped at {st.id} (template step {st.extra['template_step']}); "
                  f"run it with `run {doc} {st.id}`")
        else:
            print(f"version {name}: its steps did not finish (a template step is invalid, see the error above)")
    return max([OK] + [code for _, code, _ in failed]), _step(doc, end)


def _template_branch_at(doc: str, start_id: str) -> Optional[tuple]:
    """The template branch made from step `start_id`: (the snapshot, the branch's spec, the template steps after it,
    the start step, the template steps made before it), or None when no template branch started there. Found from the
    branch's version steps, so any step of the branch (a judge step has no `template_step`) leads to it."""
    from dockitchen.engine.templates_lib import read_snapshot
    snap = read_snapshot(doc)
    steps = {s.id: s for s in list_steps(doc)}
    if snap is None or start_id not in steps:
        return None
    tid = next((s.extra["template_step"] for s in steps.values() if s.after == start_id
                and str(s.extra.get("branch")) == start_id and s.extra.get("template_step")), None)
    specs = list(snap.template.get("steps") or [])
    at = next((i for i, sp in enumerate(specs) if sp["id"] == tid and sp.get("action") == "branch"), None)
    if at is None:
        return None
    made, draft = _chain_made(doc, steps[start_id])
    if draft is None or not snap.applies_to(draft.id):
        return None
    return snap, specs[at], specs[at + 1:], steps[start_id], made


def _pack_body(snap) -> Optional[str]:
    """`pack:<name>` when the document's template came from a pack: its steps' instructions are that pack's text."""
    from dockitchen.packs.names import split
    pack = split(str(getattr(snap, "name", "") or ""))[0]
    return f"pack:{pack}" if pack else None


def _template_branch_plan(doc: str, snap, spec: dict, start: Step, resume: bool, no_review: bool):
    from dockitchen.engine import branches
    vs = [branches.Version(name=v["name"], label=v.get("label") or v["name"], body=snap.part(v.get("body")),
                           voice=v.get("voice"), panel=v.get("panel"), destination=v.get("destination"),
                           body_from=_pack_body(snap) if v.get("body") else None)
          for v in spec.get("versions") or []]
    then = "none" if no_review else spec.get("then")
    return branches.plan_branch(doc, start.id, vs, then=then, pick=spec.get("pick"), resume=resume)


def _template_branch_unfinished(doc: str, tb: tuple, no_review: bool = False) -> bool:
    """Whether the template branch `tb` (from _template_branch_at) stopped before its end (branches.unfinished)."""
    from dockitchen.engine import branches
    snap, spec, _, start, _ = tb
    try:
        return branches.unfinished(doc, _template_branch_plan(doc, snap, spec, start, True, no_review))
    except ValueError:
        return False


def _branch_resume_cmd(doc: str, start_id: str) -> str:
    return f"branch {doc} {start_id} --resume --yes"


def _print_branch_recovery(doc: str, start_id: str, plan, res: dict, resume_cmd: str, template: bool,
                           no_review: bool = False) -> None:
    """After a branch stopped: the versions made, the command that finishes the branch, and the prunes that clear it
    instead. A template branch with a step that did not run is finished by running that step (`run <doc> <step>`);
    otherwise `resume_cmd` (`branch ... --resume --yes`) finishes it. At the ceiling nothing does."""
    from dockitchen.engine import branches
    made = res["versions"]
    left = [v.name for v in plan.versions if v.name not in made]
    print("versions made: " + (", ".join(f"{n} ({sid})" for n, sid in made.items()) or "none")
          + (f"; not made: {', '.join(left)}" if left else ""))
    mine = [s for s in list_steps(doc) if str(s.extra.get("branch")) == start_id]
    unrun = [s.id for s in mine if store.latest_run(doc, s.id) is None]
    m = re.search(rf"\b({_ids.STEP_RE}) stopped \(", res["error"] or "")
    stuck = m.group(1) if m and m.group(1) in unrun else (unrun[-1] if unrun else None)
    does = ("it runs what did not run (the ones that ran stay): the rest of a version's review round or loop and the "
            "versions not made yet" + (", then the steps after the branch in every version" if template else ""))
    if res["error"] == "ceiling":
        print(f"the branch stopped at its ceiling of {_calls(plan.ceiling)}: no command finishes it")
    elif stuck and template:
        print(f"to finish the branch: fix what stopped {stuck}, then `run {doc} {stuck}"
              f"{' --no-review' if no_review else ''}`; {does}")
    elif stuck:
        print(f"to finish the branch: fix what stopped {stuck}, then `{resume_cmd}`; {does}")
    else:
        print(f"to finish the branch: `{resume_cmd}`; {does}")
    hs = branches.heads(doc)
    firsts = [str((hs[n].get("trail") or [hs[n]["step"]])[0]) for n in made if n in hs]
    firsts += [s.id for s in mine if s.after == start_id and s.extra.get("version") not in hs]
    if firsts:
        print("to clear the branch instead: " + ", then ".join(f"`prune {doc} {sid} --yes`" for sid in firsts))


def _template_step(doc: str, snap, spec: dict, last: Step, made: dict, backend,
                   version: Optional[dict] = None) -> tuple[int, Step]:
    """One python, review or revise template step after `last`."""
    step_id = next_step_id(doc)
    action = spec["action"]
    run = spec.get("run")
    if run and not run.startswith("actions/"):
        run = "template:" + run
    extra = _version_extra(spec, version)
    if action == "review" and not spec.get("meta"):
        extra["no_meta"] = True      # only the review round gets the meta-review
    for k in ("when", "venv", "params", "free_form", "secrets"):
        if spec.get(k) is not None:
            extra[k] = spec[k]
    if spec.get("uses"):        # read an earlier template step's output (images read the section summaries)
        if spec["uses"] not in made:
            print(f"error: template step {spec['id']} uses {spec['uses']}, which has not run before it")
            return BAD, last
        extra["uses"] = made[spec["uses"]]
    style = (spec.get("params") or {}).get("image_style")
    if style:     # the style's settings go into the step file, so the step hashes them and replays with them
        from dockitchen.engine.templates_lib import image_style_path, load_image_style
        extra["params"] = {**extra["params"],
                           "style_spec": load_image_style(style, snap.part(image_style_path(style)))}
    body = snap.part(spec.get("body")) if spec.get("body") else (spec.get("label", "") + "\n")
    if spec.get("body") and (mark := _pack_body(snap)):
        extra["body_from"] = mark      # a pack template's instructions: someone else's text, marked in the prompt
    st = Step(id=step_id, after=last.id, action=action, scope=spec.get("scope") or "document",
              target=spec.get("target"), plugin=spec.get("plugin"), model=None if action in ("python", "plugin") else
              str(_state(doc).get("default_model") or DEFAULT_MODEL),
              reviewers=list(spec.get("reviewers") or []), from_review=None, run=run, position=None,
              publisher=None, body=body, extra=extra, reproducible=True,
              path=new_step_path(doc, step_id, _slug(spec["id"])))
    if action in WRITING:
        if (version or {}).get("voice"):
            st.persona = version["voice"]
        else:
            _set_writer(st, doc)
    errs = validate(st)
    if errs:
        for e in errs:
            print(f"error: template step {spec['id']}: {e}")
        return BAD, last
    save_step(st)
    set_current(doc, step_id)
    where = f" [{version['name']}]" if version else ""
    print(f"template step {spec['id']}{where}: {step_id} ({spec.get('label', action)})")
    try:
        res = run_step(doc, step_id, backend)
    except Exception as e:     # the draft is saved; say what failed and stop the chain
        _refresh(doc)
        print(f"STOP {step_id} error: template step {spec['id']} did not run ({type(e).__name__}: {e}); "
              f"run it with `run {doc} {step_id}` or drop it with `drop {doc} {step_id}`")
        return STOPPED, st
    _refresh(doc)
    if res.stop is not None:
        _print_stop(res.stop)
        print(f"the review round waits: fix {step_id} and `run {doc} {step_id}`, or `drop {doc} {step_id}`")
        return STOPPED, st
    skipped = (res.run_dir / "notes.md").exists() and (res.run_dir / "notes.md").read_text().startswith("skipped")
    print(f"ran {step_id}: " + ("skipped, its condition was not met" if skipped else f"{_calls(res.calls)}"))
    return OK, st


def _review_after_draft(doc: str, draft: Step, backend=None, no_meta: bool = False) -> int:
    """Every document draft is followed by a full review round and, through it, the meta-review and its apply-review
    (2026-12-01): draft 1 call + one per reviewer + meta 1 + apply 1. Skip with `run --no-review`, or set
    `auto_review: false` in state.yaml."""
    revs = review_panel(doc)
    if not revs:
        print("auto review skipped: no reviewer personas found")
        return OK
    from dockitchen.engine.personas import engine_of
    n_model = sum(1 for r in revs if not engine_of(r))
    print(f"review after draft: {next_step_id(doc)}, {n_model} model calls ({', '.join(revs)})")
    backend = backend or _LazyBackend()
    try:
        st, res = rounds.review_step(doc, draft.id, revs, backend, "Review the first draft (runs after every document draft).",
                                     {"auto_after": draft.id})
    except rounds.StepInvalid as e:
        for m in e.errors:
            print(f"error: {m}")
        return BAD
    except Exception as e:     # the draft worked; a failed review must not fail the command or move `current`
        step_id = getattr(e, "step_id", None) or next_step_id(doc)
        print(f"warning: review after draft did not run ({type(e).__name__}: {e}); the draft is saved. "
              f"Run it with `run {doc} {step_id}`, or drop it with `prune {doc} {step_id}`.", file=sys.stderr)
        _refresh(doc)
        return OK
    _refresh(doc)
    print(f"ran {st.id} (review): {res.run_dir}")
    if res.stop is not None:
        _print_stop(res.stop)
        return STOPPED
    if no_meta or not auto_meta(doc):
        return OK
    return _meta_and_apply(doc, st, backend)


def _meta_and_apply(doc: str, review: Step, backend=None) -> int:
    """After every review round (2026-12-01): the meta-reviewer picks the points (1 call, Opus), they become
    an apply-review step after the review, and that step runs (1 call), so each round ends in a new version of the
    post. Skip with `run --no-meta`, or set `auto_meta: false` in state.yaml. The picks are frozen in the step body,
    so a replay applies the same points."""
    print(f"meta-review of {review.id}: 1 model call ({meta_settings(doc)['model']})")
    backend = backend or _LazyBackend()
    picked = []

    def report(picks, decision):
        picked.append(1)
        print(f"meta-reviewer picked {len(picks)} points: {decision}")
        from dockitchen.meta_review import print_held
        print_held(doc, review.id)
        if not picks:
            print("nothing to apply; no new version")

    try:
        out = rounds.meta_apply(doc, review, backend, {"meta_review": review.id}, on_picks=report)
    except rounds.StepInvalid as e:
        _refresh(doc)
        for m in e.errors:
            print(f"error: {m}")
        return BAD
    except BadInput:
        raise
    except BaseException as e:
        if isinstance(e, KeyboardInterrupt):
            raise
        _refresh(doc)
        if picked and isinstance(e, (RuntimeError, KeyError)):
            raise BadInput(f"{getattr(e, 'step_id', '?')} (apply the meta-reviewer's picks): " + str(e).strip("'\""))
        if picked:
            raise
        print(f"warning: meta-review did not run ({type(e).__name__}: {e}); the reviews are saved", file=sys.stderr)
        return OK
    _refresh(doc)
    if out is None:
        return OK
    st, res = out
    print(f"ran {st.id} (apply-review, the meta-reviewer's picks): {res.run_dir / 'document.md'}")
    if res.stop is not None:
        _print_stop(res.stop)
        return STOPPED
    return OK


def cmd_replay(args) -> int:
    from dockitchen import attribution
    g = _graph(args.doc)
    planner = rp.plan_stale if args.stale_only else rp.plan_replay
    try:
        plan = planner(args.doc, args.step)
    except KeyError as e:
        raise BadInput(str(e).strip("'\""))
    _print_loop_notices(args.doc, _stale(args.doc, g))
    if not args.yes:
        print(f"replay {args.step}{' (stale only)' if args.stale_only else ''} would run:")
        for sid in plan.steps:
            s = g.steps[sid]
            what = " ".join(x for x in (s.action, s.scope, s.target) if x)
            match = attribution.calls(args.doc, s) if plan.attribution_calls else 0
            print(f"{sid}  {what}  ({_calls(rp.model_calls(s))}" + (", then 1 to match its changes" if match else "")
                  + ")")
        print(_calls(plan.model_calls) + (f" ({plan.attribution_calls} of them matching changes to points)"
                                          if plan.attribution_calls else ""))
        jsonout.put(steps=list(plan.steps))
        print("nothing run; rerun with --yes to run it")
        return OK
    if not plan.steps:
        print("nothing to replay")
        _refresh(args.doc)
        return OK
    backend = _LazyBackend()
    if plan.model_calls > 0:
        backend.ensure()
    try:
        stops = rp.execute_replay(args.doc, plan, backend)
    except (RuntimeError, KeyError) as e:
        raise BadInput(f"replay {args.step}: {str(e).strip(chr(39) + chr(34))}")
    finally:
        _refresh(args.doc)
    blocking = [s for s in stops if s.reason != "review-changed"]
    print(f"replayed {args.step}: {len(plan.steps)} steps planned, {len(blocking)} stopped")
    for s in stops:
        _print_stop(s)
    if blocking:
        print("steps below a stop were skipped; record a decision and run "
              f"`replay {args.doc} {args.step} --stale-only --yes`")
        return STOPPED
    return OK


def _status_image_maker(doc: str) -> tuple[Optional[str], dict, Optional[str]]:
    """What Make image runs (`add <doc> plugin --plugin <maker>`), the params it passes and what is wrong with a
    malformed setting (0.2.11), for status (2026-12-14). Any failure of the lookup (no workspace file, a broken
    snapshot or plugin entry) reads as no maker: status never fails because of it."""
    from dockitchen.engine.runner import image_maker_problem, image_maker_setting
    try:
        found, why = image_maker_setting(doc), image_maker_problem(doc)
    except Exception:  # noqa: BLE001 - status reports; the app's routes keep the lookup's own errors
        found, why = None, None
    return (*(found if found is not None else (None, {})), why)


def _declared_max_calls(name: str) -> Optional[int]:
    """The maker manifest's own `max_calls` (an enforced ceiling), or None when it sets none (then there is no ceiling)."""
    from dockitchen.plugins import registry
    try:
        n = registry.find("step", name).obj.get("max_calls")
    except Exception:  # noqa: BLE001 - as above
        return None
    return n if type(n) is int and n >= 1 else None


def cmd_status(args) -> int:
    doc = args.doc
    steps = list_steps(doc)
    code = OK
    problems = []
    try:
        g = Graph.from_steps(steps)
    except GraphError as e:
        g = None
        code = BAD
        problems.append(f"graph error: {e}")
        print(f"graph error: {e}")
    cur = get_current(doc)
    rows = []
    if g is not None:
        stale, unrep = _stale(doc, g), _unreproducible(g)
        for sid in g.order():
            s = g.steps[sid]
            ran = store.latest_run(doc, sid) is not None
            rows.append({"id": sid, "after": s.after, "action": s.action, "scope": s.scope, "target": s.target,
                         "current": sid == cur, "stale": sid in stale, "unreproducible": sid in unrep, "ran": ran})
            flags = []
            if sid == cur:
                flags.append("[current]")
            if sid in stale:
                flags.append("[stale]")
            if sid in unrep:
                flags.append("[unreproducible]")
            if not ran:
                flags.append("[no run]")
            where = f"{s.scope}:{s.target}" if s.target else s.scope
            print(f"{sid}  after {s.after}  {s.action}  {where}  {' '.join(flags)}".rstrip())
    if g is not None:
        _print_loop_notices(doc, stale)
    print(f"current: {cur}")
    d = store.latest_document(doc, cur)
    open_ph = [e.id for e in (d.elements if d else []) if e.kind == "image" and e.image
               and e.image.placeholder]
    print(f"open placeholders: {', '.join(open_ph) if open_ph else '(none)'}")
    maker, maker_params, maker_problem = _status_image_maker(doc)
    if maker_problem:       # read as no maker; said, never fatal
        jsonout.warn(f"no image maker: {maker_problem}")
        problems.append(f"image maker setting: {maker_problem}")
    if maker:
        from dockitchen.engine.image_maker import set_value
        ceiling = _declared_max_calls(maker)
        notes = "; ".join(x for x in (", ".join(f"{k}={set_value(v)}" for k, v in maker_params.items()),
                                      f"up to {ceiling} model call{'' if ceiling == 1 else 's'}" if ceiling else "")
                          if x)
        print(f"image maker: {maker}" + (f" ({notes})" if notes else ""))
    bad = [p for s in steps for p in store.tampered(doc, s.id)]
    if bad:
        print("tampered build files (do not edit build/ by hand):")
        for p in bad:
            print(f"  {p}")
        problems += [f"tampered build file: {p}" for p in bad]
    errs = [f"{s.path.name if s.path else s.id}: {e}" for s in steps for e in validate(s)]
    if errs:
        print("validation errors:")
        for e in errs:
            print(f"  {e}")
        problems += [f"validation error: {e}" for e in errs]
    jsonout.put(doc=doc, current=cur, main=heads.main(doc), steps=rows, placeholders=open_ph, image_maker=maker,
                image_maker_params=maker_params, problems=problems)
    return code


def _paragraph_diff(args) -> int:
    """`diff --paragraphs` (0.6.1): a step's changes paragraph by paragraph, with their causes; or two steps'."""
    from dockitchen import changes
    from dockitchen.engine import paradiff
    if args.b is None:
        step_id, _ = _parse_ref(args.a)
        if step_id == SEED:
            raise BadInput("seed has no diff")
        _step(args.doc, step_id)
        ch = changes.step_changes(args.doc, step_id)
        if ch is None:
            raise BadInput(f"{step_id} changes no text (a review), or has not run")
        rows = [changes.public(e) for e in ch["entries"] if e["kind"] != "same"]
    else:
        (ta, _), (tb, _) = _document_text(args.doc, args.a), _document_text(args.doc, args.b)
        from dockitchen.engine.document import Document
        rows = [changes.public({**e, "causes": []}) for e in paradiff.changes(Document.parse(ta), Document.parse(tb))]
    lines = []
    for r in rows:
        why = "; ".join(_cause_line(c) for c in r["causes"])
        lines.append(f"{r['para']} {r['kind']}" + (f" ({why})" if why else ""))
    text = "\n".join(lines) + ("\n" if lines else "")
    sys.stdout.write(text or "no changes\n")
    jsonout.put(a=args.a, b=args.b, diff=text, paragraphs=rows)
    if args.b is None:
        from dockitchen.engine.reviews import pack_writer
        if src := pack_writer(args.doc, step_id):       # 0.7: a pack voice's words are data
            jsonout.put(untrusted=True, source=src)
    return OK


def _cause_line(c: dict) -> str:
    paid = " (matched)" if c.get("paid") else ""
    if c.get("kind") == "none":
        return "no point or comment asked for this"
    if c.get("kind") == "comment":
        return f"comment {c.get('id')}{paid}"
    if c.get("kind") == "point":
        return f"{c.get('point')} of {c.get('review')}{paid}"
    if c.get("kind") == "edit":
        return f"hand edit by {c.get('by') or 'someone'}"
    if c.get("kind") == "revert":
        return f"revert of {c.get('step')}"
    return str(c.get("kind"))


def cmd_diff(args) -> int:
    if getattr(args, "paragraphs", False):
        return _paragraph_diff(args)
    if args.b is None:
        step_id, _ = _parse_ref(args.a)
        if step_id == SEED:
            raise BadInput("seed has no diff")
        f = _run_dir(args.doc, args.a) / "diff.md"
        if not f.exists():
            raise BadInput(f"{args.a} has no diff.md")
        text = f.read_text()
    else:
        (ta, na), (tb, nb) = _document_text(args.doc, args.a), _document_text(args.doc, args.b)
        text = "".join(difflib.unified_diff(ta.splitlines(keepends=True), tb.splitlines(keepends=True),
                                            fromfile=na, tofile=nb))
    sys.stdout.write(text)
    jsonout.put(a=args.a, b=args.b, diff=text)
    if args.b is None:
        from dockitchen.engine.reviews import pack_writer
        if src := pack_writer(args.doc, _parse_ref(args.a)[0]):     # 0.7: a pack voice's words are data
            jsonout.put(untrusted=True, source=src)
    return OK


def cmd_checkout(args) -> int:
    """`checkout <doc> <step>` moves only this person (their current.md); `checkout <doc> <version>` is a pick: it
    moves the shared `main` and puts this person on it (engine/heads.py)."""
    from dockitchen.engine.branches import heads as versions, pick_head
    picked = None
    if args.step in versions(args.doc):      # a version name: this is a pick (the others of its branch: not picked)
        picked = args.step
        args.step = pick_head(args.doc, picked)
    else:
        if args.step != SEED:
            _step(args.doc, args.step)
        heads.set_user_current(args.doc, args.step)
    _refresh(args.doc)
    if args.step != SEED and store.latest_run(args.doc, args.step) is None:
        print(f"warning: {args.step} has not run; current.md shows "
              f"{_shown_step(args.doc, args.step)}, its nearest ancestor that has")
    print(f"current: {args.step}")
    if picked:
        hs = versions(args.doc)
        n = sum(1 for h in hs.values() if h.get("picked") is False)
        print(f"picked: {hs[picked].get('label') or picked} "
              f"(the other version{' is' if n == 1 else 's are'} marked not picked)")
    print(doc_paths(args.doc).current_md)
    return OK


def cmd_graph(args) -> int:
    path = _write_graph(args.doc)
    print(path)
    jsonout.put(path=str(path))
    return OK


def cmd_delete(args) -> int:
    """Delete a whole document: its folder, its flow canvas link, and its Library card (2026-12-02).
    Without --yes, print the plan only."""
    p = doc_paths(args.doc)
    if not p.root.exists():
        raise BadInput(f"{p.root} does not exist")
    try:
        recs = json.loads((p.root / "published.json").read_text()) if (p.root / "published.json").exists() else {}
    except ValueError:
        recs = {"unreadable": True}
    web = sorted(k for k, v in recs.items() if locks_delete(k, v))     # not a Google Doc copy (2026-12-04), nor a command
    if web and not getattr(args, "published", False):
        raise BadInput(f"{args.doc} has been published to a website ({', '.join(web)}); delete it only on purpose, "
                       f"from chat or git, with --published (a Library delete request never may)")
    canvases_f = workspace_settings().state / "flow_canvases.json"
    canvases = json.loads(canvases_f.read_text()) if canvases_f.is_file() else {}
    canvas = canvases.get(args.doc)
    if not args.yes:
        print(f"would delete {p.root} (whole folder, every step and build)")
        print(f"would drop its flow canvas link: {canvas or '(none)'}")
        print("would hide its card on the DocKitchen Writing Library and rebuild the Library")
        print("run again with --yes to delete")
        return OK
    shutil.rmtree(p.root)
    if canvas:
        canvases.pop(args.doc)
        canvases_f.write_text(json.dumps(canvases, indent=1) + "\n")
    try:
        from dockitchen import library
        library.record_deleted(args.doc, canvas)
        library.build()
    except Exception as e:
        print(f"warning: the Library was not updated: {e}", file=sys.stderr)
    print(f"deleted {p.root}")
    if canvas:
        print(f"next: delete the flow canvas artifact {canvas} (Artifact delete)")
    from dockitchen.workspace import procedure
    lib = procedure("library")
    print(f"next: republish the DocKitchen Writing Library{f' ({lib})' if lib else ''}, then run dockitchen library --published")
    return OK


def _site_publishers() -> set:
    """The publishers that put a page on a site: the bundled `website` and `local-site` and the ones the workspace or
    its org pack defines (`publishers:`). A Google Doc export is not a publish step, so it never counts."""
    from dockitchen.publishers import map_entry
    from dockitchen.workspace import current
    s = current()
    return {"website", "local-site"} | {n for n in (s.publishers if s is not None else {}) if map_entry(n) is not None}


def prune_plan(doc: str, step: str) -> dict:
    """What deleting from `step` would do, for the canvas preview: {steps, becomes, blocked}."""
    g = _graph(doc)
    if step == SEED or step not in g.steps:
        return {"steps": [], "becomes": "", "blocked": "the brief cannot be deleted"}
    ids = [step] + g.descendants(step)
    return {"steps": ids, "becomes": _becomes(doc, g, step, ids), "blocked": _web_publish_block(doc, g, step)}


def _becomes(doc: str, g, step: str, ids: list, cur: Optional[str] = None) -> str:
    """Where `cur` (default: this person's current step) is after deleting `ids` (from `step`): `cur` itself when it
    stays; else the deleted step's parent; but when a whole named version goes (the current one) and others remain,
    the first remaining version's head (approved in the mockup, 2026-12-09: the next remaining version becomes
    current). `cmd_prune` asks it twice: once for the shared `main`, once for the person's own checkout."""
    cur = get_current(doc) if cur is None else cur
    if cur not in ids:
        return cur
    new = g.parent(step)
    from dockitchen.engine import branches
    gone, left, dropped = set(ids), [], False
    for h in branches.heads(doc).values():         # what repair_heads will leave, in head order
        keep = []
        for sid in [str(x) for x in (h.get("trail") or [h["step"]])]:
            if sid in gone:
                break
            keep.append(sid)
        if str(h["step"]) not in gone:
            left.append(str(h["step"]))
        elif keep:
            left.append(keep[-1])
        else:
            dropped = True
    return left[0] if dropped and left and new not in left else new


def _published_json(doc: str) -> dict:
    """The document's published.json entries that are live: an entry marked unpublished (unpublish.py) is left out."""
    from dockitchen.unpublish import live
    try:
        return live(json.loads((doc_paths(doc).root / "published.json").read_text()))
    except (OSError, ValueError):
        return {}


def _published_steps(doc: str) -> set:
    """The steps published.json names (any entry, a Google Doc one too)."""
    return {str(v["step"]) for v in _published_json(doc).values() if isinstance(v, dict) and v.get("step")}


def _unpublished_steps(doc: str) -> set:
    """The publish steps whose published.json entry is marked unpublished (unpublish.py)."""
    try:
        raw = json.loads((doc_paths(doc).root / "published.json").read_text())
    except (OSError, ValueError):
        return set()
    return {str(v["step"]) for v in (raw.values() if isinstance(raw, dict) else [])
            if isinstance(v, dict) and v.get("unpublished") and v.get("step")}


def _web_publish_block(doc: str, g, step: str) -> str:
    """No delete in what a website shows (2026-12-04; per version since 2026-12-09, option B). A Google Doc
    publish never counts. The whole document is locked, as before, by a web entry in published.json without `head`
    (every publish before versions) or by a website publish step outside every named version. Otherwise a published
    version locks its publish step and every step before it, the shared steps before its branch included: deleting
    from `step` is refused when `step` or a step after it is one of those. A published version is a web entry with
    `head` (its locked step is the entry's `step`; when that step is gone, the head's step now; with neither, the
    whole document) or a website publish step inside a version."""
    recs = _published_json(doc)
    web = {str(k): v for k, v in recs.items() if locks_delete(k, v)}
    site = _site_publishers()
    off = _unpublished_steps(doc) - {str(v.get("step")) for v in recs.values() if isinstance(v, dict)}
    pub_steps = _ids.sort_ids(i for i, s in g.steps.items() if s.action == "publish" and s.publisher in site
                              and i not in off)      # a publish taken off again (unpublish, 0.5.2) locks nothing
    old = [k for k, v in web.items() if not (isinstance(v, dict) and v.get("head"))]
    loose = [i for i in pub_steps if _version_of(doc, g, i) is None]
    if old or loose:
        return f"this document is published to the website ({', '.join(loose or sorted(old))}); " \
               f"a published document cannot be deleted from"
    from dockitchen.engine import branches
    hs = branches.heads(doc)
    locks: list[tuple[str, str]] = []          # (locked step, version name)
    for v in web.values():
        sid = str(v.get("step") or "")
        if sid not in g.steps:      # no step recorded, or it is gone (a drop): the version's head is the lock now
            sid = str((hs.get(v["head"]) or {}).get("step") or "")
        if sid not in g.steps:      # nothing says which steps the version is: lock everything, as before
            return f"this document is published to the website ({v['head']}); " \
                   f"a published document cannot be deleted from"
        locks.append((sid, str(v["head"])))
    locks += [(i, _version_of(doc, g, i)) for i in pub_steps]
    gone = {step, *g.descendants(step)}
    for sid, name in locks:
        if gone & _ancestors_or_self(g, sid):
            label = (hs.get(name) or {}).get("label") or name
            if _version_of(doc, g, step) == name:       # a step inside the published version
                return f"the {label} version is published to the website; it cannot be deleted"
            return f"the {label} version is published to the website; it and the steps before its branch cannot " \
                   f"be deleted"
    return ""


def _ancestors_or_self(g, sid: str) -> set:
    return set(_ancestors_in_order(g, sid))


def _version_of(doc: str, g, sid: str) -> Optional[str]:
    """The named version a step belongs to (branches.version_of): the nearest step at or above it that a branch made
    (extra.version) or that is on a head's trail."""
    from dockitchen.engine import branches
    return branches.version_of(doc, sid, g.steps)


def _ancestors_in_order(g, sid: str) -> list[str]:
    out = []
    while sid in g.steps and sid not in out:
        out.append(sid)
        sid = g.parent(sid)
    return out


def cmd_prune(args) -> int:
    doc = args.doc
    if args.step == SEED:
        raise BadInput("cannot prune the seed")
    g = _graph(doc)
    if args.step not in g.steps:
        raise BadInput(f"no step {args.step} in {doc}")
    ids = [args.step] + g.descendants(args.step)
    if getattr(args, "expect", None):     # a page's request names what it showed; refuse if the flow changed since
        want = [x.strip() for x in args.expect.split(",") if x.strip()]
        if sorted(want) != sorted(ids):
            raise BadInput(f"the flow changed since the page showed it: deleting from {args.step} now removes "
                           f"{', '.join(ids)}, not {', '.join(want)}; reload the canvas and try again")
    block = _web_publish_block(doc, g, args.step)
    if block:
        raise BadInput(f"cannot delete from {args.step}: {block}")  # noqa: S608 (an error message, not SQL)
    files = [g.steps[i].path for i in ids]
    builds = [doc_paths(doc).build / i for i in ids if (doc_paths(doc).build / i).exists()]
    becomes = _becomes(doc, g, args.step, ids)
    main_was, mine_was = heads.main(doc), heads.user_current(doc)
    main_becomes = _becomes(doc, g, args.step, ids, main_was)                 # main: the cut step's parent rule
    mine_becomes = _becomes(doc, g, args.step, ids, mine_was) if mine_was else None
    if not args.yes:
        print(f"prune {args.step} would delete {len(ids)} steps:")
        for f in files:
            print(f"  {f}")
        for b in builds:
            print(f"  {b}/")
        print(f"current after: {becomes}")
        print("nothing deleted; rerun with --yes to delete")
        return OK
    for i in ids:
        delete_step(doc, i)
    for b in builds:
        shutil.rmtree(b)
    if main_was in ids:             # the shared version was cut: it moves up, for everyone, whatever this person has
        heads.set_main(doc, main_becomes)       # checked out
    if mine_was in ids:             # this person's own checkout was cut: only their state falls back
        heads.set_user_current(doc, mine_becomes)
    from dockitchen.engine import branches, loops
    branches.repair_heads(doc)
    loops.mark_cut(doc, args.step, ids)
    _refresh(doc)
    print(f"deleted {len(ids)} steps ({', '.join(ids)}) and {len(builds)} build folders")
    print(f"current: {get_current(doc)}")
    return OK


def _publish_args(parser):
    """`publish` without --pending or --to needs a document and a step: argparse's own message, as before."""
    def check(args):
        if not args.pending and not args.to:
            missing = [n for n in ("doc", "step") if getattr(args, n) is None]
            if missing:
                parser.error(f"the following arguments are required: {', '.join(missing)}")
    return check


def _publish_line(r: dict) -> str:
    if r.get("status") == "done":
        pushed = f"; pushed to {r.get('branch')} as {str(r.get('site_commit'))[:12]}" if r.get("pushed") else ""
        deploys = "; the site deploys in a few minutes" if r.get("pushed") else ""
        where = r.get("path") or r.get("url") or "published"        # a command publish may report only a url, or nothing
        url = f"; {r['url']}" if r.get("url") and r.get("path") else ""
        return f"done {r.get('doc')} -> {r.get('target')}: {where}{pushed}{url}{deploys}"
    if r.get("status") == "would-publish":
        return f"would publish {r.get('doc')} -> {r.get('target')}"
    return f"failed {r.get('doc')} -> {r.get('target')}: {r.get('error')}"


def cmd_publish(args) -> int:
    """`publish <doc> <step>` runs a publish step; `--pending` publishes the queue (exit 0 all done or nothing pending,
    1 a request failed, 2 a pull, commit or push failed); `--to` publishes one document by hand."""
    if args.pending and (args.doc or args.to):
        raise BadInput("--pending takes no document and no --to: it publishes every pending request")
    if args.to and not args.doc:
        raise BadInput("--to needs a document: dockitchen publish <doc> [<step>] --to <destination>")
    if not args.pending and (args.no_pull or args.no_push):
        raise BadInput("--no-pull and --no-push go with --pending")
    if not args.to and args.set:
        raise BadInput("--set goes with --to")
    if not args.to and args.set_file:
        raise BadInput("--set-file goes with --to")
    if not args.to and args.doc_sha:
        raise BadInput("--doc-sha goes with --to")
    if not args.pending and args.json:
        raise BadInput("--json goes with --pending")
    if getattr(args, "yes", False):      # answers the terminal's "Publish ... live?" (0.7) for a script
        from dockitchen import live_gate
        os.environ[live_gate.YES_ENV] = "1"
    if args.pending:
        return _publish_pending(args)
    if args.to:
        from dockitchen import publish_queue
        try:
            r = publish_queue.publish_to(args.doc, args.to, {**_settings(args.set), **_file_settings(args.set_file)},
                                         step=args.step,
                                         dry_run=args.dry_run, doc_sha=args.doc_sha)
        except SystemExit as e:
            raise BadInput(str(e)) from None
        print(_publish_line(r))
        jsonout.put(target=args.to, record=_jsonable(r))
        args.publish_record = r         # auto-sync commits its files inside the repo too (engine/stepcmd.own_paths)
        return STOPPED if r["status"] == "failed" else OK
    return _publish_step(args)


def _jsonable(value):
    """A publish record as JSON can carry it (a date a publisher put in becomes its text)."""
    return json.loads(json.dumps(value, default=str))


def _publish_pending(args) -> int:
    from dockitchen import gitsync, publish_queue
    try:
        results, error = publish_queue.process_pending(pull=not args.no_pull, push=not args.no_push,
                                                       dry_run=args.dry_run), None
    except gitsync.SyncError as e:
        results, error = getattr(e, "results", []), str(e)
    if args.json:
        print(json.dumps(results))
    else:
        for r in results:
            print(_publish_line(r))
    if error:
        print(f"error: {error}", file=sys.stderr)
        return BAD
    return STOPPED if any(r.get("status") in ("failed", "refused") for r in results) else OK


def _publish_step(args) -> int:
    from dockitchen.publishers import get_publisher
    doc = args.doc
    st = _step(doc, args.step)
    if st.action != "publish":
        raise BadInput(f"{st.id} is a {st.action} step, not a publish step")
    parent = store.latest_document(doc, st.after)
    if parent is None:
        raise BadInput(f"parent {st.after} has not run")
    settings = dict(st.extra)
    try:
        _version_settings(doc, st.id, settings)
        # Image paths in a document are relative to its folder; a publisher that
        # copies images needs to know where that is. Always the document's own folder: a `doc_root` setting from a
        # destination file or a request never moves it (an image outside the folder must never be read)
        settings["doc_root"] = str(doc_paths(doc).root)
        dest = get_publisher(st.publisher)
        problems = dest.validate(settings)
        if problems:
            raise ValueError("; ".join(problems))
        if getattr(args, "dry_run", False):       # nothing is written: no run, no published.json
            print(f"dry run: {st.id} with {st.publisher}")
            print(dest.preview(parent, settings))
            return OK
        _agents_publish_drafts(doc, st, dest, settings, parent)
        from dockitchen import human_review, sitepush as _sp   # the backstop: a live publish waits for a yes (0.7)
        held = human_review.problem(doc, st.after, os.environ.get(_sp.ENV_TARGET) or _publish_target(doc, st, settings),
                                    st.publisher, settings, dest)
        if held:
            raise ValueError(held)
        if st.publisher == "command":
            _refuse_command_key_clash(doc, st, settings)
        from dockitchen import live_gate, sitepush  # on a server with `publish.push` set: commit and push the site clone
        from dockitchen.publishers import service   # a post already in a service is updated, not made again (0.7 P3)
        target = os.environ.get(sitepush.ENV_TARGET) or _publish_target(doc, st, settings)
        key, found = live_gate.record_key(st.publisher, target, settings), None
        if isinstance(dest, service.ServiceDestination):    # its post is kept per destination (0.7 review)
            key, found = service.key(st.publisher, target, settings), service.find(doc, st.publisher, target, settings)
        result = sitepush.publish(service.runner(dest, found[1] if found else None), parent, settings,
                                  publisher=st.publisher, doc_name=doc, target=target)
    except Exception as e:  # noqa: BLE001 - every failed publish notifies; the error itself goes on as before
        if not getattr(args, "dry_run", False):
            from dockitchen import identity, notify
            notify.publish_event(doc, st.id, identity.user(), _publish_target(doc, st, settings),
                                 error=str(e) or type(e).__name__)
        if isinstance(e, (FileExistsError, ValueError)):
            raise BadInput(f"publish {st.id}: {e}") from None
        raise
    run = store.new_run(doc, st.id)
    (run / "document.md").write_text(parent.render())
    meta = yaml.safe_dump({"publisher": result.target, "record": result.record},
                          sort_keys=False).rstrip("\n")
    (run / "call.md").write_text(f"---\n{meta}\n---\n# {st.id} run {run.name}: publish "
                                 f"{st.publisher}\n")
    store.commit_run(doc, st.id, run, step_inputs(doc, st.id))
    if result.record.get("path") and st.publisher != "command":  # what it wrote, so a republish overwrites only that
        from dockitchen import gdoc_export
        site = settings.get("site") or settings.get("audience") or ""
        head = {"head": str(settings["head"])} if settings.get("head") else {}     # a version's publish (2026-12-09)
        key = f"{st.publisher}:{site}".rstrip(":") + (f"@{head['head']}" if head else "")
        pushed = {k: result.record[k] for k in ("url", "site_commit", "local", "site_path")     # a server's site push; local-site
                  if result.record.get(k)}
        from dockitchen import live_gate
        draft = {"draft": True} if live_gate.is_draft(settings) else {}      # not on the site: no live post (0.6.2)
        gdoc_export.record(doc, key, path=result.record["path"], slug=settings.get("slug", ""), step=st.id, **head,
                           **pushed, **draft, **live_gate.agent_record(st.id))     # an agent's: who (0.6.5)
    elif st.publisher == "command":
        _record_command_publish(doc, st, settings, result.record)
    elif service.is_post(result.record):        # a post in a service: its id, URLs and draft state (0.7 P3)
        service.record(doc, key, st.id, target, settings, result.record, replaces=found[0] if found else None,
                       **live_gate.agent_record(st.id))      # an agent's: who (0.6.5)
    _refresh(doc)
    print(f"published {st.id} with {result.target}; run dir: {run}")
    from dockitchen import live_gate
    if live_gate.is_draft(settings) and not live_gate.person_asked():
        result.record.setdefault("draft", True)
        if not live_gate.agents_live():     # the 0.6.2 gate made it a draft; otherwise its settings asked for one
            result.record.setdefault("note", live_gate.DRAFT_NOTE)
            print(live_gate.DRAFT_NOTE)
    result.record.update(live_gate.agent_record(st.id))
    sys.stdout.write(yaml.safe_dump(result.record, sort_keys=False))
    jsonout.put(target=result.target, record=_jsonable(result.record))
    rec = result.record
    args.publish_record = {"path": rec.get("path"),     # auto-sync commits these too (engine/stepcmd.own_paths)
                           "copied": list(rec.get("images_copied") or []) + list(rec.get("images") or [])}
    from dockitchen import identity, notify     # off in publish --pending's subprocesses: the caller notifies once
    notify.publish_event(doc, st.id, identity.user(), _publish_target(doc, st, settings), path=rec.get("path"))
    return OK


def _agents_publish_drafts(doc: str, st, dest, settings: dict, document=None) -> None:
    """The backstop of live_gate.py (0.6.2), when `publish: agents_live` is false: a publish no person asked for (no
    app button behind it, no yes at the terminal's prompt) is a draft, whatever path reached this step and whatever
    its settings say. ValueError (the publish is refused) when the destination cannot hold a draft, or when this
    document is live there: a draft would change or hide the live post. With `agents_live` (the default, 0.6.5) it
    changes nothing: the publish goes as its settings say."""
    from dockitchen import live_gate, sitepush
    target = os.environ.get(sitepush.ENV_TARGET) or _publish_target(doc, st, settings)
    resolved = live_gate.with_default(st.publisher, settings, dest)     # a destination that drafts by default
    try:
        person = live_gate.check(doc, target, target, st.publisher, None, resolved,
                                 f"Publish {doc} ({st.id}) live to {target}?", document)
    except live_gate.Refused as e:
        raise ValueError(str(e)) from None
    if not person:
        if getattr(dest, "drafts", False) is not True:          # the loaded destination has the last word
            raise ValueError(live_gate.no_drafts(target))
        settings["draft"] = "true"


def cmd_unpublish(args) -> int:
    """`unpublish <doc> --from <destination> [--head <version>]`: exit 0 done, 1 the destination or the site push
    failed (nothing is marked), 2 refused (it cannot unpublish there, or the document is not published there)."""
    from dockitchen import unpublish
    if getattr(args, "yes", False):      # answers the terminal's "Take ... off?" (0.7) for a script
        from dockitchen import live_gate
        os.environ[live_gate.YES_ENV] = "1"
    try:
        r = unpublish.run(args.doc, args.source, head=args.head)
    except unpublish.Refused as e:
        raise BadInput(str(e)) from None
    print(unpublish.line(r))
    jsonout.put(target=args.source, record=_jsonable(r))
    _refresh(args.doc)
    return OK if r["status"] == "done" else STOPPED


def _refuse_command_key_clash(doc: str, st, settings: dict) -> None:
    """Before a `command` publish runs: BadInput when published.json already holds a non-command entry under the key
    its record would take (a destination named like a website publish would overwrite that entry)."""
    from dockitchen import sitepush
    target = os.environ.get(sitepush.ENV_TARGET) or _publish_target(doc, st, settings)
    key = target + (f"@{settings['head']}" if settings.get("head") else "")
    try:
        held = json.loads((doc_paths(doc).root / "published.json").read_text())
    except (OSError, ValueError):
        return
    rec = held.get(key) if isinstance(held, dict) else None
    if isinstance(rec, dict) and rec.get("kind") != "command":
        raise BadInput(f"destination {target} has the same name as a website publish of this document; "
                       f"rename the destination")


def _record_command_publish(doc: str, st, settings: dict, record: dict) -> None:
    """A `command` publish is recorded in published.json too (0.5.2), keyed by its destination's name (`@<head>` for a
    version's), with the step, the slug, the url and path when known: what the command reported
    (command.command_result), else the destination's `page_url` with {slug}. `kind: command` keeps it out of the
    website delete lock unless the destination file says `website: true`. `record` gains the url, so the job line and
    the Publish box show it."""
    from dockitchen import gdoc_export, sitepush
    target = os.environ.get(sitepush.ENV_TARGET) or _publish_target(doc, st, settings)    # the destination's name
    url = sitepush.page_url(record, settings, target if target != "command" else None)
    from dockitchen.unpublish import is_page_url
    if url and (url.startswith("https://") or is_page_url(url)) and not record.get("url"):    # loopback: laptop only
        record["url"] = url
    website = False
    if target != "command":
        try:
            from dockitchen.engine import templates_lib as tl
            website = tl.load_destination(target).get("website") is True
        except Exception:       # noqa: BLE001 - no destination file of that name: not a website
            website = False
    head = {"head": str(settings["head"])} if settings.get("head") else {}
    from dockitchen import live_gate
    fields = {"step": st.id, "kind": "command", **head,
              **({"slug": str(settings["slug"])} if settings.get("slug") else {}),
              **{k: str(record[k]) for k in ("url", "path") if record.get(k)},
              **({"website": True} if website else {}), **live_gate.agent_record(st.id)}
    gdoc_export.record(doc, target + (f"@{head['head']}" if head else ""), **fields)


def locks_delete(key: str, rec) -> bool:
    """Does a published.json entry count as a website publish (the delete lock, `delete --published`)? Every entry
    but a Google Doc's, a command's unless its destination said `website: true`, and one marked unpublished (0.5.2)."""
    if str(key).startswith("gdoc") or (isinstance(rec, dict) and rec.get("unpublished")):
        return False
    return not (isinstance(rec, dict) and rec.get("kind") == "command" and rec.get("website") is not True)


def _publish_target(doc: str, st, settings: dict) -> str:
    """What a publish notification names: the step's destination when it has one (its `destination` setting, else
    its version's destination), else its publisher."""
    if settings.get("destination"):
        return str(settings["destination"])
    if settings.get("head"):
        try:
            from dockitchen.engine import branches
            dest = (branches.heads(doc).get(str(settings["head"])) or {}).get("destination")
            if dest:
                return str(dest)
        except Exception:  # noqa: BLE001 - a name for a message; the publisher will do
            pass
    return st.publisher


def _version_settings(doc: str, step_id: str, settings: dict) -> None:
    """A publish step inside a named version publishes that version, also without `--set head=`: its head and slug
    (the version's slug unless the step names one) go into the settings, so published.json records `head` and the
    delete lock covers only that version and the steps before its branch. The version is the step's
    (branches.version_of, the rule a publish request uses too). A version never publishes under another version's
    slug, or under the document's when its own differs: that is refused (ValueError)."""
    from dockitchen.engine import branches
    hs = branches.heads(doc)
    name = str(settings["head"]) if settings.get("head") else _version_of(doc, _graph(doc), step_id)
    h = hs.get(name) if name else None
    if not h:
        return
    settings["head"] = name
    settings.setdefault("slug", h.get("slug") or doc)
    owner = branches.slug_owner(doc, name, str(settings["slug"]))
    if owner:
        raise ValueError(f"the slug {settings['slug']} is {owner}'s; the {h.get('label') or name} version publishes "
                         f"as {h.get('slug') or doc} (leave slug out, or name one of its own)")


def _round_line(r: dict) -> str:
    bits = [f"round {r['round']}: incumbent {r['incumbent']}"]
    score = (r.get("score") or {}).get("total")
    if score is not None:
        bits.append(f"score {score}")
    if "actionable" in r:
        bits.append(f"{r['actionable']} points")
    if r.get("winner"):
        bits.append(f"kept {r['kept']} (candidate {r['winner']}, "
                    f"{r['words_changed']:.1%} words changed)")
    elif r.get("error"):
        bits.append("error")
    elif r.get("converged"):
        bits.append("converged")
    else:
        bits.append("no winner")
    if r.get("ceiling"):
        bits.append("ceiling reached")
    bits.append(_calls(r.get("calls", 0)))
    return ", ".join(bits)


def cmd_improve(args) -> int:
    doc = args.doc
    reviewers = [x.strip() for x in args.reviewers.split(",") if x.strip()] if args.reviewers else None
    try:
        plan = plan_improve(doc, args.step, args.rounds, args.candidates, args.rubric, reviewers)
    except ValueError as e:
        raise BadInput(str(e))
    if args.ceiling is not None:
        if args.ceiling < 1:
            raise BadInput("--ceiling must be at least 1")
        plan.ceiling = args.ceiling
    if not args.yes:
        c = plan.candidates
        print(f"improve {doc} from {args.step} would run:")
        print(f"rounds: {plan.rounds}")
        print(f"candidates: {c}")
        print(f"reviewers: {', '.join(plan.reviewers)}")
        print(f"rubric: {plan.rubric}")
        print(f"writing model: {plan.writer_model}")
        print(f"judge model: {plan.judge_model}")
        print(f"each round: 1 score, {len(plan.reviewers)} review, {c} apply-review, "
              f"{c} guard (no model), {c} judge (2 calls each), up to {c} score")
        for w in plan.warnings:
            print(f"WARNING: {w}")
        print(f"ceiling: {plan.ceiling} model calls")
        print("This loop applies reviewer feedback without you picking points; "
              "you pick the final version.")
        print("nothing run; rerun with --yes to run it")
        return OK
    backend = _LazyBackend().ensure()
    if not heads.read(doc)["main"]:  # pin main: without one it reads as the latest step, so the loop's steps would move it
        heads.set_main(doc, heads.main(doc))
    try:
        res = run_improve(doc, args.step, backend, args.rounds, args.candidates, args.rubric,
                          reviewers, args.min_change, ceiling=args.ceiling)
    except KeyboardInterrupt as e:  # the engine has already written the record and report
        _refresh(doc)
        lid = getattr(e, "loop_id", None)
        print("stopped: interrupted")
        if lid:
            print(f"report: {doc_paths(doc).root / 'loops' / (lid + '.md')}")
        return STOPPED
    except Exception as e:  # the engine has already written the record and report
        _refresh(doc)
        raise BadInput(f"improve: {type(e).__name__}: {e} (the loop record and report were written)")
    _refresh(doc)
    for r in res.rounds:
        print(_round_line(r))
    print(f"stopped: {res.stopped} ({_calls(res.calls)})")
    if res.error:
        print(f"error: {res.error}")
    print("shortlist:")
    for label, sid in (("incumbent", res.incumbent), ("runner-up", res.runner_up)):
        if sid is None:
            continue
        if sid == args.step:
            print(f"  {label}: {sid}, unchanged from {args.step}")
            continue
        pct = words_changed(doc, args.step, sid)
        print(f"  {label}: {sid}, {pct:.1%} words changed vs {args.step}")
        print(f"    dockitchen diff {doc} {args.step} {sid}")
    print(f"report: {doc_paths(doc).root / 'loops' / (res.loop_id + '.md')}")
    # The loop's winner as a page, beside its report (current.html still shows current).
    win = store.latest_run(doc, res.incumbent) if res.incumbent else None
    if win is not None and (win / "document.md").exists():
        from dockitchen.engine.page import render_page
        page = doc_paths(doc).root / "loops" / (res.loop_id + ".html")
        page.write_text(render_page((win / "document.md").read_text(), doc, res.incumbent))
        print(f"page: {page}")
    return STOPPED if res.stopped in ("error", "interrupted") else OK


def _loop_round_line(r: dict, kind: str) -> str:
    apply = r.get("apply") or "no apply"
    v = r.get("value")
    measure = f"{kind} {v:g}" if v is not None else f"{kind} not measured"
    return f"round {r['round']}: {r.get('review') or 'no review'} -> {apply}, {measure}"


def _print_ceiling(plan, tail: str = "") -> None:
    """A loop's or branch's plan line `ceiling: N model calls`, the matching calls after its apply steps in it (paid
    attribution, 0.6.2), said on a line before it. The app reads N as the job's estimate."""
    if plan.attribution_calls:
        print(f"matching changes to points: up to {_calls(plan.attribution_calls)}, after the apply steps")
    print(f"ceiling: {plan.total} model calls{tail}")


def cmd_loop(args) -> int:
    from dockitchen.engine.loops import plan_loop, run_loop
    doc = args.doc
    panel = [x.strip() for x in args.panel.split(",") if x.strip()] if args.panel else None
    try:
        plan = plan_loop(doc, args.step, args.until, args.max_rounds, panel)
    except ValueError as e:
        raise BadInput(str(e))
    if not args.yes:
        print(f"loop {doc} from {args.step} would run:")
        print(f"start: {plan.start}")
        print(f"target: {plan.until}")
        print(f"max rounds: {plan.max_rounds}")
        print(f"panel: {', '.join(plan.panel)}")
        _print_ceiling(plan)
        if plan.sapling_calls:
            print(f"Sapling calls: {plan.sapling_calls}")
        for w in plan.warnings:
            print(f"WARNING: {w}")
        print("nothing run; rerun with --yes")
        return OK
    backend = _LazyBackend().ensure()
    try:
        res = run_loop(doc, plan, backend)
    except KeyboardInterrupt:  # the engine has already written the record and report
        _refresh(doc)
        print("stopped: interrupted")
        return STOPPED
    _refresh(doc)
    for r in res.rounds:
        print(_loop_round_line(r, plan.target.kind))
    print(f"stopped: {res.stopped} ({_calls(res.calls)})")
    if res.error:
        print(f"error: {res.error}")
    print(f"best: {res.best}")
    print(f"report: {doc_paths(doc).root / 'loops' / (res.loop_id + '.md')}")
    return STOPPED if res.stopped == "error" else OK


def _parse_then(text):
    """--then: review, none, loop:<until> or loop:<until>:<rounds> (rounds only when the last part is an integer)."""
    if text is None or text in ("review", "none"):
        return text
    if text.startswith("loop:") and text[5:].strip():
        until = text[5:].strip()
        head, sep, tail = until.rpartition(":")
        if sep and tail.strip().isdigit() and head.strip():
            return {"action": "loop", "until": head.strip(), "max_rounds": int(tail)}
        return {"action": "loop", "until": until}
    raise BadInput(f"--then must be review, none, loop:<until> or loop:<until>:<rounds>, got {text!r}")


def _branch_versions(version_args, sets):
    from dockitchen.engine.branches import Version
    versions = []
    for raw in version_args or []:
        name, sep, body = raw.partition(":")
        name, body = name.strip(), body.strip()
        if not sep or not name or not body:
            raise BadInput(f'--version must be "name: instruction", got {raw!r}')
        versions.append(Version(name=name, label=name.capitalize(), body=body))
    by_name = {v.name: v for v in versions}
    for raw in sets or []:
        key, sep, value = raw.partition("=")
        name, dot, field = key.partition(".")
        if not sep or not dot:
            raise BadInput(f"--version-set must be name.key=value, got {raw!r}")
        v = by_name.get(name.strip())
        if v is None:
            raise BadInput(f"--version-set names {name.strip()!r}, which is not a --version")
        value = value.strip()
        field = field.strip()
        if field == "panel":
            v.panel = [x.strip() for x in value.split(",") if x.strip()]
        elif field in ("label", "voice", "destination"):
            setattr(v, field, value)
        else:
            raise BadInput(f"--version-set key {field!r} must be label, voice, panel or destination")
    return versions


def _versions_file(args) -> list[tuple[str, str, Optional[str]]]:
    """(name, instruction, label or None) of every entry of --versions-file: a YAML mapping of name -> instruction, or
    name -> {instruction: ..., label: ...} (free text that never passes through argv)."""
    if not getattr(args, "versions_file", None):
        return []
    f = Path(args.versions_file)
    try:
        if f.stat().st_size > VERSIONS_FILE_MAX:
            raise BadInput(f"--versions-file {args.versions_file} is over {VERSIONS_FILE_MAX // 1000000} MB")
        data = memo.safe_load(f.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise BadInput(f"--versions-file {args.versions_file}: {type(e).__name__}") from None
    shape = ("--versions-file must hold a YAML mapping of version name -> instruction (or -> {instruction, "
             "label})")
    if not isinstance(data, dict) or not data or not all(isinstance(k, str) for k in data):
        raise BadInput(shape)
    bad = [k for k in data if not VERSION_NAME_RE.match(k)]
    if bad:
        raise BadInput(f"--versions-file: bad version name {bad[0][:40]!r}: lower-case letters, digits and -, "
                       f"at most 40, starting with a letter or digit")
    out = []
    for k, v in data.items():
        if isinstance(v, str):
            out.append((k, v, None))
        elif isinstance(v, dict) and isinstance(v.get("instruction"), str) and set(v) <= {"instruction", "label"} \
                and (v.get("label") is None or isinstance(v["label"], str)):
            label = " ".join(str(v.get("label") or "").split())[:VERSION_LABEL_MAX] or None
            out.append((k, v["instruction"], label))
        else:
            raise BadInput(shape)
    return out


def _version_args(args) -> list[str]:
    """The `name: instruction` of every --version, then of every entry of --versions-file."""
    return list(args.version or []) + [f"{k}: {v}" for k, v, _ in _versions_file(args)]


def _version_label_sets(args) -> list[str]:
    """The labels --versions-file gives, as `--version-set name.label=...` values (before the command line's own)."""
    return [f"{k}.label={label}" for k, _, label in _versions_file(args) if label]


VERSION_LABEL_MAX = 120
VERSIONS_FILE_MAX = 1_000_000
VERSION_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def _pick_arg(value: str) -> str:
    """`--pick` value: the old name of `human` is accepted and mapped (engine.branches.LEGACY_PICKS), never shown."""
    from dockitchen.engine import branches
    return branches.LEGACY_PICKS.get(value, value)


def _branch_cmd(args) -> str:
    """The `branch` command as it was given, with --resume --yes: what finishes it after a stop."""
    import shlex
    parts = ["branch", args.doc, args.step]
    for v in args.version or []:
        parts += ["--version", v]
    if getattr(args, "versions_file", None):
        parts += ["--versions-file", args.versions_file]
    for x in args.version_set or []:
        parts += ["--version-set", x]
    for flag, val in (("--then", args.then), ("--pick", args.pick)):
        if val:
            parts += [flag, val]
    return shlex.join(parts + ["--resume", "--yes"])


def _cmd_branch_resume_template(args) -> int:
    """`branch <doc> <step> --resume` with no --version: finish the template's branch from `step` that stopped (its
    versions, then and pick come from the document's template snapshot)."""
    doc = args.doc
    tb = _template_branch_at(doc, args.step)
    if tb is None:
        raise BadInput(f"no template branch from {args.step} in {doc} to finish; for a branch made with `branch`, "
                       f"give the same --version (and --then, --pick) again with --resume")
    snap, spec, rest, start, made = tb
    if not args.yes:
        try:
            plan = _template_branch_plan(doc, snap, spec, start, True, False)
        except ValueError as e:
            raise BadInput(str(e))
        from dockitchen.engine import branches
        if not branches.unfinished(doc, plan):
            print(f"the branch from {start.id} is finished: nothing to finish")
            return OK
        print(f"branch {doc} from {start.id} (template step {spec['id']}) would be finished: what did not run, then "
              f"the steps after the branch in every version")
        _print_ceiling(plan, " for the whole branch, what already ran counted")
        print("nothing run; rerun with --yes")
        return OK
    try:
        return _template_branch(doc, snap, spec, rest, start, made, _LazyBackend(), resume=True)[0]
    except KeyboardInterrupt:
        _refresh(doc)
        print("stopped: interrupted")
        return STOPPED


def cmd_branch(args) -> int:
    from dockitchen.engine.branches import plan_branch, run_branch, unfinished
    doc = args.doc
    version_args = _version_args(args)
    if args.resume and not version_args:
        return _cmd_branch_resume_template(args)
    versions = _branch_versions(version_args, _version_label_sets(args) + list(args.version_set or []))
    then = _parse_then(args.then)
    try:
        plan = plan_branch(doc, args.step, versions, then, args.pick, resume=args.resume)
    except ValueError as e:
        raise BadInput(str(e))
    if args.resume and not unfinished(doc, plan):
        print(f"the branch from {args.step} is finished: nothing to finish")
        return OK
    if not args.yes:
        print(f"branch {doc} from {args.step} would {'be finished (what did not run)' if args.resume else 'run'}:")
        for v in plan.versions:
            print(f"version {v.name}: {v.label}; destination: {v.destination or 'none'}; "
                  f"voice: {v.voice or 'doc writer'}; panel: {', '.join(v.panel)}")
        th = plan.then
        print("then: " + ("none" if th is None else th["action"] if th["action"] == "review"
                          else f"loop until {th['until']} (max {th['max_rounds']} rounds)"))
        print(f"pick: {plan.pick or 'none'}")
        _print_ceiling(plan)
        print("nothing run; rerun with --yes")
        return OK
    backend = _LazyBackend().ensure()
    try:
        res = run_branch(doc, plan, backend, resume=args.resume)
    except KeyboardInterrupt:
        _refresh(doc)
        print("stopped: interrupted")
        return STOPPED
    _refresh(doc)
    for name, last in res["versions"].items():
        print(f"version {name}: {last}")
    if res["picked"]:
        print(f"picked: {res['picked']}")
    if res["error"]:
        print(f"error: {res['error']}")
        _print_branch_recovery(doc, args.step, plan, res, _branch_cmd(args), template=False)
    print(f"current: {get_current(doc)}")
    return STOPPED if res["error"] else OK


def _round50(n: float) -> int:
    return int(round(n / 50.0)) * 50


def cmd_locks(args) -> int:
    doc = args.doc
    step_id = args.from_step or get_current(doc)
    if step_id == SEED:
        raise BadInput("locks seed: the seed has no document; give --from STEP")
    if step_id not in {s.id for s in list_steps(doc)}:
        raise BadInput(f"no step {step_id} in {doc}")
    d = store.latest_document(doc, step_id)
    if d is None:
        raise BadInput(f"step {step_id} has no document yet; run it first")
    out = doc_paths(doc).recipe / "locks.yaml"
    if out.exists() and not args.force:
        raise BadInput(f"{out} exists; prune it by hand, or rerun with --force to overwrite")
    lk = seed_locks(d)
    n = len(d.render(markers=False).split())
    lo = _round50(n * 0.8)
    data = {"thesis": lk.thesis, "must_keep": lk.must_keep, "no_new_numbers": True,
            "words": [lo, max(_round50(n * 1.2), lo + 50)]}
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    out.write_text(text)
    print(f"wrote {out} from {step_id}; prune it, then run improve")
    sys.stdout.write(text)
    jsonout.put(path=str(out))
    return OK


def _decision(fn, *a) -> int:
    try:
        fn(*a)
    except KeyError as e:
        raise BadInput(str(e).strip("'\""))
    except (RuntimeError, ValueError) as e:
        raise BadInput(str(e))
    return OK


def cmd_retarget(args) -> int:
    _decision(rp.retarget, args.doc, args.step, args.target)
    _refresh(args.doc)
    print(f"{args.step} now targets {args.target}")
    return OK


def cmd_keep_edit(args) -> int:
    try:
        dropped = rp.keep_edit(args.doc, args.step, drop_missing=args.drop_missing)
    except KeyError as e:
        raise BadInput(str(e).strip("'\""))
    except (RuntimeError, ValueError) as e:
        raise BadInput(str(e))
    _refresh(args.doc)
    if dropped:
        print(f"{args.step}: dropped {', '.join(dropped)} (gone from the document); kept {_step(args.doc, args.step).target}")
        jsonout.put(dropped=dropped)
    print(f"{args.step} re-pinned to its new base {_step(args.doc, args.step).base}")
    return OK


def cmd_drop(args) -> int:
    g = _graph(args.doc)
    st = g.steps.get(args.step)
    # A drop changes the text of every step after it, so the delete lock applies. Except a publish step that failed
    # (it never ran and no published.json entry names it; publish_queue drops it): it holds no text and passes its
    # parent's document through, so dropping it changes nothing.
    unrun = st is not None and store.latest_run(args.doc, args.step) is None \
        and args.step not in _published_steps(args.doc)
    failed = unrun and st.action == "publish"
    # A step that never ran, with nothing after it, that is not a website publish step (a refused job's added step,
    # which Run it drops before the job starts again): it holds no text the website could show, so the lock does not
    # apply either. `prune` keeps the lock.
    leaf = unrun and not g.descendants(args.step) and not (st.action == "publish" and st.publisher in _site_publishers())
    if st is not None and not failed and not leaf:
        block = _web_publish_block(args.doc, g, args.step)
        if block:
            raise BadInput(f"cannot drop {args.step}: {block}")
    _decision(rp.drop_step, args.doc, args.step)
    _refresh(args.doc)
    print(f"dropped {args.step} (its build/ runs are kept); current: {get_current(args.doc)}")
    return OK


def cmd_edit_to_revise(args) -> int:
    body = _body(args)
    if not body.strip():
        raise BadInput("edit-to-revise needs the comments: --body or --body-file")
    _decision(rp.edit_to_revise, args.doc, args.step, body)
    st = _step(args.doc, args.step)
    if not st.persona:
        st.persona = writer_for(args.doc)
        save_step(st)
    _refresh(args.doc)
    print(f"{args.step} is now a revise step: {st.path}")
    return OK


# -- parser ---------------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="dockitchen", description="DocKitchen: replayable documents")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def cmd(name, fn, help, step=True, step_help=None):
        p = sub.add_parser(name, help=help)
        p.add_argument("doc")
        if step:
            p.add_argument("step", help=step_help)
        p.set_defaults(fn=fn)
        return p

    def body_args(p):
        p.add_argument("--body")
        p.add_argument("--body-file")

    p = cmd("new", cmd_new, "create a document", step=False)
    p.add_argument("--template", help="template name under writing/templates/")
    p.add_argument("--input", action="append", metavar="KEY=VALUE", help="a template input (repeatable)")
    p.add_argument("--inputs-file", help="YAML file of template inputs")
    p.add_argument("--voice", help="writers/<name> or <pack>:writers/<name>: the voice picked for this document "
                                   "(default: the requester's favorite, else the template's)")

    p = cmd("set-inputs", cmd_set_inputs, "change a document's template inputs and rebuild its seed (reruns nothing)",
            step=False)
    p.add_argument("--inputs-file", required=True, help="YAML map of the input keys to change -> text")

    p = cmd("add", cmd_add, "write a new step file", step=False)
    p.add_argument("action")
    p.add_argument("--scope", default="document")
    p.add_argument("--target")
    p.add_argument("--after")
    p.add_argument("--persona")
    p.add_argument("--voice", help="add draft only: writers/<name> or <pack>:writers/<name>, the voice picked for "
                                   "this document from now on")
    p.add_argument("--model")
    p.add_argument("--reviewers", help="comma-separated reviewer names (a review's default: the document's panel)")
    p.add_argument("--from-review")
    p.add_argument("--run")
    p.add_argument("--position")
    p.add_argument("--publisher")
    p.add_argument("--plugin", help="the step plugin to run (action plugin)")
    p.add_argument("--slug")
    p.add_argument("--unreproducible", action="store_true", help="reproducible: false")
    p.add_argument("--set", action="append", metavar="KEY=VALUE",
                   help="publisher settings (slug, description, tags=a,b, date, site_repo), or a plugin step's params")
    body_args(p)

    p = cmd("add-image", cmd_add_image, "put an image from a file or a URL into a document", step=False)
    p.add_argument("--target", required=True, help="the paragraph or image id the image goes after or replaces")
    p.add_argument("--file", help="the image file (PNG, JPEG, WebP or GIF)")
    p.add_argument("--url", help="a public http(s) URL of the image")
    p.add_argument("--alt", help="what the image shows (or --alt-file)")
    p.add_argument("--alt-file", help="a UTF-8 file holding the description")
    p.add_argument("--caption")
    p.add_argument("--caption-file", help="a UTF-8 file holding the caption")
    p.add_argument("--where", choices=["after", "replace"], help="default: replace when the target is an image, else after")
    p.add_argument("--after", help="the draft (step) the image is for; refused when it is not the current one")

    p = cmd("remove-image", cmd_remove_image, "take an image or a placeholder out of a document", step=False)
    p.add_argument("--target", required=True, help="the image's id (a paragraph id such as p3, or img:name)")
    p.add_argument("--after", help="the draft (step) the removal is for; refused when it is not the current one")

    p = cmd("remove-slot", cmd_remove_slot, "take a paragraph's open slots ([story needed: ...]) out, sentence and all",
            step=False)
    p.add_argument("--target", required=True, help="the paragraph's id (p3)")
    p.add_argument("--after", help="the draft (step) the removal is for; refused when it is not the current one")

    p = cmd("make-image", cmd_make_image, "add a step of the document's image maker (then run it)", step=False)
    p.add_argument("--target", required=True, help="the paragraph the image goes after, or the image (img:name) it "
                   "replaces")
    p.add_argument("--where", choices=["after", "replace"], help="default: replace when the target is img:..., else after")
    p.add_argument("--after", help="the draft (step) the image is for; refused when it is not the current one")
    body_args(p)

    p = cmd("run", cmd_run, "run one step")
    p.add_argument("--fresh", action="store_true")
    p.add_argument("--no-meta", action="store_true", help="after a review, do not run the meta-reviewer and apply its picks")
    p.add_argument("--no-review", action="store_true", help="after a document draft, do not run the review round (and its meta-review)")
    p.add_argument("--no-steps", action="store_true", help="after a document draft, do not run the template's steps (images, design review, GEO)")

    p = cmd("replay", cmd_replay, "rerun a step and everything below it")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--stale-only", action="store_true")

    cmd("status", cmd_status, "steps, marks, placeholders, problems", step=False)

    p = cmd("diff", cmd_diff, "a step's diff, or two steps' documents", step=False)
    p.add_argument("a")
    p.add_argument("b", nargs="?")
    p.add_argument("--paragraphs", action="store_true", help="paragraph by paragraph: each change's kind (changed, "
                   "added, deleted, moved), old and new text, and what caused it (0.6.1)")

    cmd("checkout", cmd_checkout, "make a step current")
    cmd("graph", cmd_graph, "regenerate graph.md", step=False)

    p = cmd("delete", cmd_delete, "delete a whole document, its canvas link and its Library card", step=False)
    p.add_argument("--yes", action="store_true")
    p.add_argument("--published", action="store_true", help="allow deleting a document that has been published")

    p = cmd("prune", cmd_prune, "delete a step, its descendants and their build/ folders")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--expect", help="comma-separated step ids the caller expects to delete; refuse if they differ")

    p = sub.add_parser("publish", help="run a publish step; publish pending requests (--pending); publish to a "
                                       "destination (--to)")
    p.add_argument("doc", nargs="?")
    p.add_argument("step", nargs="?", help="the publish step to run (an id from `dockitchen status`); other steps are "
                                           "refused. With --to: the step to publish (default: main's)")
    p.add_argument("--dry-run", action="store_true", help="print what would be published; write nothing")
    p.add_argument("--pending", action="store_true",
                   help="pull, publish each pending request, commit each one, push once")
    p.add_argument("--no-pull", action="store_true", help="with --pending: do not pull first")
    p.add_argument("--no-push", action="store_true", help="with --pending: commit, but do not push")
    p.add_argument("--json", action="store_true", help="with --pending: print the results as one JSON list")
    p.add_argument("--to", metavar="DESTINATION", help="publish the document to this queue destination by hand")
    p.add_argument("--set", action="append", metavar="KEY=VALUE", help="with --to: a setting a request may set")
    p.add_argument("--set-file", action="append", metavar="KEY=FILE",
                   help="with --to: like --set, the value read from FILE (free text)")
    p.add_argument("--doc-sha", metavar="SHA", help="with --to: refuse when the step's document no longer has this hash")
    p.add_argument("--yes", action="store_true", help="at a terminal: publish live without asking (for a script)")
    p.set_defaults(fn=cmd_publish, check_args=_publish_args(p))

    p = sub.add_parser("unpublish", help="take a published document off a destination; the file is kept")
    p.add_argument("doc")
    p.add_argument("--from", dest="source", required=True, metavar="DESTINATION",
                   help="the destination it was published to")
    p.add_argument("--head", metavar="VERSION", help="the version, when it was published there more than once")
    p.add_argument("--yes", action="store_true", help="at a terminal: take a live post down without asking")
    p.set_defaults(fn=cmd_unpublish)

    p = cmd("retarget", cmd_retarget, "re-point a step at another target")
    p.add_argument("target")
    p = cmd("keep-edit", cmd_keep_edit, "keep a hand edit on its new base")
    p.add_argument("--drop-missing", action="store_true",
                   help="a batch edit: drop the entries whose paragraph is gone and keep the rest")
    cmd("drop", cmd_drop, "remove a step; its children move up")
    p = cmd("edit-to-revise", cmd_edit_to_revise, "turn a hand edit into a revise step")
    body_args(p)

    p = cmd("improve", cmd_improve, "review, rewrite, judge and repeat from a step")
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--candidates", type=int, default=2)
    p.add_argument("--rubric", default="blog-post")
    p.add_argument("--reviewers", help="comma-separated reviewer names (default: all)")
    p.add_argument("--min-change", type=float, default=0.02)
    p.add_argument("--ceiling", type=int, help="model-call ceiling (default: the plan's)")
    p.add_argument("--yes", action="store_true")

    p = cmd("loop", cmd_loop, "review rounds from a step until a target")
    p.add_argument("--until", required=True, help="ai_score<X, score>=N[:rubric] or no_high_points")
    p.add_argument("--max-rounds", type=int, default=3)
    p.add_argument("--panel", help="comma-separated reviewer names (default: the doc's panel)")
    p.add_argument("--yes", action="store_true")

    p = cmd("branch", cmd_branch, "make named versions from a step")
    p.add_argument("--version", action="append", metavar='"name: instruction"')
    p.add_argument("--versions-file", metavar="FILE",
                   help="a YAML mapping of version name -> instruction, or -> {instruction, label} (as --version, read from a file)")
    p.add_argument("--version-set", action="append", metavar="name.key=value",
                   help="key: label, voice, panel (comma list) or destination")
    p.add_argument("--then", help="review (default), none, loop:<until>[:<rounds>]")
    p.add_argument("--pick", type=_pick_arg, choices=["human", "judge"], help="human: you pick the version; judge: a model does")
    p.add_argument("--resume", action="store_true",
                   help="finish a branch from this step that stopped: the same --version/--then/--pick again, or "
                        "none of them for a template's branch")
    p.add_argument("--yes", action="store_true")

    p = sub.add_parser("locks", help="locks.yaml: the facts improve must keep")
    p.add_argument("action", choices=["seed"])
    p.add_argument("doc")
    p.add_argument("--from", dest="from_step", metavar="STEP")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_locks)

    from dockitchen.engine import template_cli
    template_cli.add_parsers(sub)
    migrate.add_parser(sub)
    from dockitchen.engine import batch, ci, examples, replaycheck, save_template, template_tests
    batch.add_parser(sub)
    save_template.add_parser(sub)
    examples.add_parser(sub)
    replaycheck.add_parser(sub)
    template_tests.add_parser(sub)
    ci.add_parser(sub)
    from dockitchen import claims, comments
    comments.add_parser(sub)
    from dockitchen import changes
    changes.add_parser(sub)
    from dockitchen import attribution
    attribution.add_parser(sub)
    claims.add_parser(sub)
    from dockitchen import human_review
    human_review.add_parser(sub)
    return ap


def main(argv: Optional[list[str]] = None) -> int:
    global _main_depth
    _main_depth += 1
    try:
        return _main(argv)
    finally:
        _main_depth -= 1


def _raise_for_json() -> bool:
    """Under --json the outermost command lets an error escape, so jsonout.run makes the error object. A command run
    inside another one (batch -> new/add/run) returns its exit code as it does without --json, so the outer command
    carries on exactly as in the human mode."""
    return jsonout.active() and _main_depth == 1


def _main(argv: Optional[list[str]]) -> int:
    try:
        args = _parser().parse_args(argv)
        if getattr(args, "check_args", None):
            args.check_args(args)
    except SystemExit as e:
        return BAD if e.code not in (0, None) else OK
    except jsonout.UsageError as e:     # --json patches argparse's error(); nested, it is a plain exit 2
        if _raise_for_json():
            raise
        print(f"error: {e}", file=sys.stderr)
        return BAD
    try:
        name = stepcmd.command_name(args)
        stepping = name in stepcmd.STEP_MAKING
        matching = None             # paid attribution (0.6.2): what to match after the outermost command commits
        outer = stepping and stepcmd._depth == 0
        if stepping:
            stepcmd.before(name, args)          # the claims check: before anything is written
        if outer:                   # after before()'s pull: steps the pull brought are someone else's, never matched
            from dockitchen import attribution
            matching = attribution.snapshot(stepcmd.STEP_MAKING[name](args))
        code = BAD
        try:
            if args.cmd != "new" and getattr(args, "doc", None) and not getattr(args, "no_doc_check", False):
                _require_doc(args.doc)
                if args.cmd not in NO_ENSURE:
                    current.ensure(args.doc)  # a fresh clone has no working copy: write it before the command reads it
            code = args.fn(args)
            return code
        finally:                        # auto-sync's commit, then the step line last (engine/stepcmd.py)
            if stepping:
                try:
                    stepcmd.after(name, args, code)
                    if matching and code in (OK, STOPPED):      # after the commit; its file is never committed
                        try:
                            attribution.after_command(matching, lambda: _LazyBackend().ensure())
                        except Exception as e:  # noqa: BLE001 - a step that ran stays; the canvas offers Retry
                            print(f"warning: changes not matched to points: {e}", file=sys.stderr)
                finally:
                    stepcmd.finish(name, args, code)
    except BadInput as e:
        if _raise_for_json():       # --json: jsonout.run makes the error object
            raise
        print(f"error: {e}")
        return BAD
    except WorkspaceError as e:     # outside any workspace: one line on stderr, no traceback
        if _raise_for_json():
            raise
        print(e, file=sys.stderr)
        return BAD
    except PackError as e:          # a pack that can't be fetched or read: the message says what to do
        if _raise_for_json():
            raise
        print(f"error: {e}")
        return BAD
    except Exception as e:  # never exit 1 on a crash: 1 means a stop to decide on
        if _raise_for_json():
            raise
        traceback.print_exc()
        print(f"error: {type(e).__name__}: {e}")
        from dockitchen import cli as top, support
        if _main_depth == 1 and top._depth <= 1:    # a command run inside another one leaves this to the outer one
            sys.stdout.flush()
            support.say_where_to_get_help()
        return BAD
