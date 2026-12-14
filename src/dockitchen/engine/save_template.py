"""`dockitchen save-template`: a new template from finished documents.

    save-template <doc> <template> [--input KEY=TEXT]... [--inputs-file F] [--extends T] [--yes]
    save-template --from <d1> <d2> [<d3>...] <template> [--extends T] [--yes]

From one document: `brief.md` is the document's seed (template markers dropped) with each `--input`'s TEXT replaced by
`{KEY}`, and each KEY a required input (TEXT not in the seed is an error). The shape is the `##` headings of the
shared version (`heads.main_text`), written to `shape.md` with `required: []` (plus what the destinations require, or
the template would not load). The steps come from the document's template snapshot (their instruction files copied
in), the panel from `review_panel`, the voice from `writer_for`, the destinations from `kind_info`; `examples: [doc]`,
`version: 1`.

From several (`--from`): one model call (`defaults.models.template`, else the engine's judge model) with the prompt in
engine/templates/save-template.md, which returns the shape and the rules as YAML. The brief takes a title and notes;
the steps, panel, voice and destinations come from the first document; the examples are all of them.

Without --yes it prints the template.yaml it would write (with --from: the model call it would make) and writes
nothing. With --yes it writes the template and commits it through gitsync. An existing name is refused.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

import yaml

from dockitchen import jsonout
from dockitchen.engine import heads
from dockitchen.engine import templates_lib as tl
from dockitchen.engine.config import doc_paths
from dockitchen.engine.content import content_dir

OK, STOPPED, BAD = 0, 1, 2
_MARKER = re.compile(r"^<!-- template:\S+ part:\S+ -->\s*$\n?", re.M)
_KEY = re.compile(r"\A[a-z][a-z0-9_]*\Z")
FROM_BRIEF = "# {title}\n\n{brief}\n"
FROM_INPUTS = [{"key": "title", "label": "Title", "required": True},
               {"key": "brief", "label": "What should it say?", "type": "text", "required": True}]


def _bad(msg: str):
    from dockitchen.engine.cli import BadInput
    raise BadInput(msg)


def backend():
    """The model backend for --from: the one model()'s string names (tests replace this)."""
    from dockitchen.engine.cli import _LazyBackend
    return _LazyBackend()


def model() -> str:
    """The template role's model (backends.resolve_model)."""
    from dockitchen.backends import resolve_model
    return resolve_model("template")


def _check_name(name: str) -> None:
    if not tl._NAME.match(name or "") or name in tl.RESERVED:
        _bad(f"template name {name!r}: lowercase letters, digits and dashes")
    if (tl.templates_root() / name).exists():
        _bad(f"a template named {name} already exists")


def _check_doc(doc: str) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", doc or "") or doc in tl.RESERVED or \
            not doc_paths(doc).state_file.is_file():
        _bad(f"no document {doc!r} under {doc_paths(doc).root.parent}")


def _label(key: str) -> str:
    return key.replace("_", " ").capitalize()


def headings(text: str) -> list[str]:
    return [h.strip() for h in re.findall(r"^## (.+)$", text, re.M)]


def shape_text(hs: list[str]) -> str:
    if not hs:
        return ""
    return ("Write these sections, in this order, each opening with its `##` heading:\n\n"
            + "\n".join(f"- `## {h}`" for h in hs) + "\n")


def _local(rel: str, name: str, files: dict, snap_files: dict) -> str:
    """A step's file reference in the new template: `_shared/` stays, any other file is copied into the template's
    folder (from the snapshot) under its own name."""
    if rel.startswith("_shared/"):
        return rel
    local = Path(rel).name
    files[f"{name}/{local}"] = snap_files.get(rel) if rel in snap_files else tl.read_part(rel)
    return local


def _steps(doc: str, name: str, files: dict) -> list[dict]:
    snap = tl.read_snapshot(doc)
    if snap is None:
        return []
    out = []
    for st in snap.template.get("steps") or []:
        st = dict(st)
        if st.get("body"):
            st["body"] = _local(st["body"], name, files, snap.files)
        run = str(st.get("run") or "")
        if run and not run.startswith("actions/"):
            st["run"] = _local(run, name, files, snap.files)
        if st.get("versions"):
            st["versions"] = [dict(v, body=_local(v["body"], name, files, snap.files)) if v.get("body") else v
                              for v in st["versions"]]
        out.append(st)
    return out


def _common(doc: str, name: str, files: dict) -> dict:
    """Panel, voice, steps, destinations and kind from one document."""
    from dockitchen.engine import cli
    from dockitchen.workspace import WorkspaceError
    raw: dict = {}
    snap = tl.read_snapshot(doc)
    if snap is not None and snap.kind:
        raw["kind"] = dict(snap.kind)
    if snap is not None and snap.template.get("image_maker"):
        raw["image_maker"] = snap.template["image_maker"]       # the document's Make image plugin travels with the template
    try:
        raw["voice"] = cli.writer_for(doc)
    except WorkspaceError:
        pass        # no template voice and no defaults.voice: the new template names none
    steps = _steps(doc, name, files)
    if steps:
        raw["steps"] = steps
    panel = cli.review_panel(doc)
    if panel:
        raw["review"] = {"panel": list(panel)}
    dests = [d["name"] for d in cli.kind_info(doc).get("destinations") or []]
    if dests:
        raw["destinations"] = dests
    return raw


def _required(dests: list[str]) -> list[str]:
    """`required: []`, plus what the destinations require: tl.validate refuses a template whose shape lacks it."""
    req: list[str] = []
    for d in dests:
        try:
            req += [r for r in tl.load_destination(d).get("requires") or [] if r not in req]
        except tl.TemplateError:
            pass
    return req


def _assemble(name: str, doc: str, brief: str, inputs: list, shape: str, rules: list, examples: list,
              extends: str | None, files: dict) -> dict:
    common = _common(doc, name, files)
    raw = {"name": name, "label": _label(name.replace("-", "_")),
           "description": f"Made from {', '.join(examples)}"[:300], "version": 1}
    if extends:
        raw["extends"] = extends
    if "kind" in common:
        raw["kind"] = common.pop("kind")
    if inputs:
        raw["inputs"] = inputs
    raw["brief"] = "brief.md"
    files[f"{name}/brief.md"] = brief
    if rules:
        raw["rules"] = rules
    if "voice" in common:
        raw["voice"] = common.pop("voice")
    raw["shape"] = {"required": _required(common.get("destinations") or [])}
    if shape:       # a document with no draft yet has no headings to copy
        raw["shape"]["guidance"] = "shape.md"
        files[f"{name}/shape.md"] = shape
    raw.update(common)
    raw["examples"] = list(examples)
    return {"name": name, "raw": raw, "files": files, "summary": ["new template"], "new": True}


def read_inputs_file(path: str) -> dict[str, str]:
    """A YAML map KEY -> TEXT, the same meaning as repeated `--input KEY=TEXT`: keys are stripped, an empty value
    (`key:`) is the empty text as in `--input KEY=`, and a key holding `=` is refused (the flag would split it)."""
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        _bad(f"--inputs-file {path}: cannot read it as YAML: {e}")
    if data is None:
        return {}
    if not isinstance(data, dict) or not all(isinstance(k, str) and (v is None or isinstance(v, str))
                                             for k, v in data.items()):
        _bad(f"--inputs-file {path} must be a YAML map of KEY: TEXT, every value text")
    out: dict[str, str] = {}
    for k, v in data.items():
        if "=" in k:
            _bad(f"--inputs-file {path}: the key {k!r} holds '=', which --input KEY=TEXT could not carry")
        out[k.strip()] = "" if v is None else v
    return out


def plan_one(doc: str, name: str, pairs: list[str], extends: str | None) -> dict:
    _check_doc(doc)
    _check_name(name)
    if extends:
        try:
            tl.raw_template(extends, parent=True)
        except tl.TemplateError as e:
            _bad(str(e))
    seed = _MARKER.sub("", doc_paths(doc).seed.read_text())
    inputs = []
    for pair in pairs:
        key, eq, text = pair.partition("=")
        key = key.strip()
        if not eq or not _KEY.match(key) or not text:
            _bad(f"--input needs KEY=TEXT with a key of lowercase letters, digits and _, got {pair!r}")
        if any(i["key"] == key for i in inputs):
            _bad(f"--input {key} is given twice")
        if text not in seed:
            _bad(f"--input {key}: text not found in {doc}'s seed: {text!r}")
        seed = seed.replace(text, "{" + key + "}")
        inputs.append({"key": key, "label": _label(key), **({"type": "text"} if "\n" in text else {}),
                       "required": True})
    shape = shape_text(headings(heads.main_text(doc)))
    return _assemble(name, doc, seed, inputs, shape, [], [doc], extends, {})


def _prompt(docs: list[str]):
    from dockitchen.engine.prompts import build_save_template_prompt
    return build_save_template_prompt({d: heads.main_text(d) for d in docs})


def _parse(text: str) -> tuple[str, list[str]]:
    m = re.search(r"<text>(.*?)</text>", text, re.S)
    try:
        data = yaml.safe_load(m.group(1) if m else text)
    except yaml.YAMLError as e:
        _bad(f"the model's answer is not YAML: {e}")
    if not isinstance(data, dict) or not isinstance(data.get("shape"), str) or not data["shape"].strip() or \
            not isinstance(data.get("rules"), list) or not all(isinstance(r, str) for r in data["rules"]):
        _bad("the model's answer lacks `shape` (text) and `rules` (a list of lines); nothing written")
    return data["shape"].strip() + "\n", [r.strip() for r in data["rules"] if r.strip()]


def plan_many(docs: list[str], name: str, extends: str | None) -> dict:
    """Ask the model for the shape and rules (one call), then the template around them."""
    from dockitchen.backends import BackendError
    try:
        p = _prompt(docs)
        reply = backend().complete(p.system, p.user, model())
    except (BackendError, ValueError, OSError) as e:
        _bad(f"the model call failed, nothing written: {e}")
    shape, rules = _parse(reply.text)
    return _assemble(name, docs[0], FROM_BRIEF, list(FROM_INPUTS), shape, rules, docs, extends, {})


def _write(plan: dict, doc_note: str) -> dict:
    """Write and commit (template_cli's writer and gitsync); every file goes again on a failure."""
    from dockitchen import gitsync
    from dockitchen.engine import template_cli as tc
    root = tl.templates_root()
    if root.resolve() != content_dir("templates").resolve():
        _bad(f"refused: the templates in use ({root}) are not this workspace's own")
    with tc.templates_lock():
        tc._before_change()
        if (root / plan["name"]).exists():      # checked again under the lock
            _bad(f"a template named {plan['name']} already exists")
        try:
            written = tc._write_edit(plan)
            tl.load(plan["name"])
            out = tc._commit(written, f"Template: {plan['name']} v1 (new, saved from {doc_note})")
        except (tl.TemplateError, gitsync.SyncError) as e:
            shutil.rmtree(root / plan["name"], ignore_errors=True)
            tc._git("reset", "-q", "--", str(root / plan["name"]), check=False)
            _bad(f"refused, nothing saved: {e}")
    return out


def cmd_save_template(args) -> int:
    names = list(args.names)
    if args.from_docs:
        if args.input or args.inputs_file:
            _bad("--input and --inputs-file work with one document; --from asks the model for the shape and rules")
        if len(names) < 3:
            _bad("--from needs at least two documents and then the template's name")
        docs, name = names[:-1], names[-1]
        if len(set(docs)) != len(docs):
            _bad("--from names a document twice")
        for d in docs:
            _check_doc(d)
        _check_name(name)
        if args.extends:
            try:
                tl.raw_template(args.extends, parent=True)
            except tl.TemplateError as e:
                _bad(str(e))
        if not args.yes:
            print(f"1 model call ({model()}) reads {', '.join(docs)} and writes the shape and rules of {name}; "
                  f"nothing written; add --yes")
            return OK
        plan = plan_many(docs, name, args.extends)
        note = ", ".join(docs)
    else:
        if len(names) != 2:
            _bad("save-template takes <doc> <template> (or --from <d1> <d2>... <template>)")
        pairs = [f"{k}={v}" for k, v in read_inputs_file(args.inputs_file).items()] if args.inputs_file else []
        plan = plan_one(names[0], names[1], pairs + list(args.input or []), args.extends)
        note = names[0]
    text = yaml.safe_dump(plan["raw"], sort_keys=False, allow_unicode=True, width=120)
    if not args.yes:
        print(text, end="")
        print("# nothing written; add --yes")
        return OK
    out = _write(plan, note)
    jsonout.put(template=plan["name"], version=1, commit=out.get("commit") or "", pushed=bool(out.get("pushed")))
    print(text, end="")
    print(f"# saved template {plan['name']} v1 in {tl.templates_root() / plan['name']}; committed {out['commit']}"
          + (" and pushed" if out.get("pushed") else ""))
    return OK


def add_parser(sub) -> None:
    p = sub.add_parser("save-template", help="a new template from a document, or (--from) from several (plan; --yes)")
    p.add_argument("names", nargs="+", metavar="doc|template")
    p.add_argument("--from", dest="from_docs", action="store_true",
                   help="the names are documents, then the template: the model writes the shape and rules")
    p.add_argument("--input", action="append", metavar="KEY=TEXT",
                   help="replace TEXT in the seed with {KEY}, a required input (repeatable)")
    p.add_argument("--inputs-file", metavar="F", help="a YAML map KEY -> TEXT, the same as repeated --input")
    p.add_argument("--extends", metavar="T", help="the new template extends T")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_save_template)
