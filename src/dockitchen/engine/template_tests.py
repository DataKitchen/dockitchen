"""`dockitchen test`: template test cases made from finished documents, checked with no model (Step 2.3, Task 7).

A case is a folder `templates/<template>/tests/<case>/`, named after the document it came from:

- `case.yaml`: `from` (the document), `step` (the step whose text was approved), `template_version` (the template's
  version when the case was added: the version it was approved against), `added`, `draft_note` (the body of the
  document's first document-scope draft step) and `checks: {voice: pass|fail|none}` (the voice's check.py on the
  approved text when the case was added);
- `inputs.yaml`: the document's `recipe/inputs.yaml`, byte for byte;
- `approved.md`: the document's `main` text without id markers, so a PR diff reads cleanly;
- `sources/`: copied when the document has one.

Approved outputs come from finished documents only (`--add <doc>`, `--from-examples`); a better document replaces a
case with `--add <doc> --replace`. A case is checked by code, never word for word (model text never repeats): it fails
when its frozen inputs no longer fit the template, when the approved text fails the template's current required shape
or checks, or when the voice's check.py now fails on a text it passed when approved (a failure recorded then is a note).

Replay safety: a document's snapshot copies only the files the template names (templates_lib.files_of), so nothing
under `tests/` ever reaches `recipe/template/` or any hash.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

from dockitchen.engine import heads, store
from dockitchen.engine import templates_lib as tl
from dockitchen.engine.config import doc_paths
from dockitchen.engine import personas

CASES_DIR = "tests"
OK, STOPPED, BAD = 0, 1, 2


class CaseError(Exception):
    """A case can't be added; the message says why."""


@dataclass
class CaseResult:
    template: str
    case: str
    ok: bool
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _cases_root(template: str) -> Path:
    return tl.templates_root() / template / CASES_DIR


def cases(template: str) -> list[Path]:
    """The template's case folders, by name. A folder with no case.yaml is listed too, so check_case reports it rather
    than CI skipping it without a word; dot folders (an unfinished `--add`) are not cases."""
    root = _cases_root(template)
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))


def _shape(t: dict) -> tuple[list[str], list[str]]:
    """The template's required shape (with what its destinations require) and its shape checks."""
    return tl.required_shape(t, tl.resolve_destinations(t)), list((t.get("shape") or {}).get("checks") or [])


def _voice(t: dict, text: str) -> tuple[str, str]:
    """("pass" | "fail" | "timeout" | "none", the voice's ref): the template's voice check.py on the text; "none" when
    the template has no voice, the voice is missing or has no check.py; "timeout" when check.py ran past
    personas.CHECK_TIMEOUT."""
    ref = t.get("voice") or ""
    if not ref:
        return "none", ""
    try:
        persona = personas.load_persona(ref)
    except FileNotFoundError:
        return "none", ref
    if persona.check_script is None:
        return "none", ref
    ok, out = personas.run_check(persona, text)
    if not ok and out.startswith(personas.TIMED_OUT):
        return "timeout", ref
    return ("pass" if ok else "fail"), ref


def _links(folder: Path) -> list[str]:
    """Every symlink under `folder` (files and folders), relative, with `/`. Never followed."""
    out = []
    for d, dirs, files in os.walk(folder):
        for n in dirs + files:
            f = Path(d) / n
            if f.is_symlink():
                out.append(f.relative_to(folder).as_posix())
    return sorted(out)


def _draft_note(doc: str) -> str:
    from dockitchen.engine.steps import list_steps
    for s in list_steps(doc):
        if s.action == "draft" and s.scope == "document":
            return s.body.strip()
    return ""


def _approved_text(doc: str, template: str) -> tuple[str, str]:
    """(the step whose text `main` shows, that text without id markers); CaseError when `main` has no run."""
    sid = heads.shown_step(doc, heads.main(doc))
    d = store.latest_document(doc, sid) if sid != heads.SEED else None
    if d is None:
        raise CaseError(f"{doc} has no run on main yet; a test case is made from a finished document of {template}")
    return sid, d.render(markers=False)


def add_case(template: str, doc: str, *, replace: bool = False) -> Path:
    """Make `templates/<template>/tests/<doc>/` from the document's `main` text. Refuses a document made from another
    template, one with no run on main, an approved text that fails the template's shape, and an existing case
    without `replace`."""
    try:
        t = tl.resolve(template)
    except tl.TemplateError as e:
        raise CaseError(str(e))
    p = doc_paths(doc)
    if not p.root.is_dir():
        raise CaseError(f"no document {doc!r}")
    snap = tl.read_snapshot(doc)
    if snap is None:
        raise CaseError(f"{doc} has no template; only a document made from {template} can be its test case")
    if snap.name != template:
        raise CaseError(f"{doc} is made from {snap.name}, not {template}; only a document made from {template} "
                        f"can be its test case")
    inputs_f = p.recipe / "inputs.yaml"
    if not inputs_f.is_file():
        raise CaseError(f"{doc} has no recipe/inputs.yaml (it was not made with `dockitchen new --template`), so "
                        f"there are no inputs to freeze")
    step, text = _approved_text(doc, template)
    try:
        required, checks = _shape(t)
    except tl.TemplateError as e:
        raise CaseError(str(e))
    probs = tl.shape_problems(text, required, checks)
    if probs:
        raise CaseError(f"{doc} {step} does not fit {template}'s shape, so it can't be an approved output: "
                        + "; ".join(probs))
    out = _cases_root(template) / doc
    if out.exists() and not replace:
        raise CaseError(f"{template} already has the test case {doc}; add --replace to make it again from "
                        f"{doc}'s main")
    sources = p.root / "sources"
    if sources.is_symlink():
        raise CaseError(f"{doc}/sources is a symlink; a test case copies only real files (replace the link with the "
                        f"files)")
    links = _links(sources) if sources.is_dir() else []
    if links:
        raise CaseError(f"{doc}/sources holds symlinks ({', '.join(f'sources/{x}' for x in links)}); a test case "
                        f"copies only real files (replace each link with the file)")
    voice, ref = _voice(t, text)
    if voice == "timeout":
        raise CaseError(f"the voice check ({ref}) timed out after {personas.CHECK_TIMEOUT} s on {doc} {step}")
    case = {"from": doc, "step": step, "template_version": int(t["version"]),
            "added": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "draft_note": _draft_note(doc), "checks": {"voice": voice}}
    new = out.parent / f".{doc}.new"      # built beside the case, then swapped in: a failure keeps the old case
    shutil.rmtree(new, ignore_errors=True)
    new.mkdir(parents=True)
    try:
        (new / "case.yaml").write_bytes(yaml.safe_dump(case, sort_keys=False, allow_unicode=True).encode())
        shutil.copyfile(inputs_f, new / "inputs.yaml")
        (new / "approved.md").write_bytes(text.encode())       # bytes: LF on every OS, so a PR diff stays clean
        if sources.is_dir():
            shutil.copytree(sources, new / "sources")
        aside = out.parent / f".{doc}.old"
        shutil.rmtree(aside, ignore_errors=True)
        if out.exists():
            out.rename(aside)       # the old case is set aside, not deleted, until the new one is in place
        try:
            new.rename(out)
        except BaseException:
            if aside.exists() and not out.exists():
                aside.rename(out)
            raise
        shutil.rmtree(aside, ignore_errors=True)
    finally:
        shutil.rmtree(new, ignore_errors=True)
    return out


def _load_yaml(f: Path):
    return yaml.safe_load(f.read_text()) or {}


def check_case(template: str, case: Path) -> CaseResult:
    """Check one case against the template as it is now, with no model. Never raises: every problem is one line, and
    anything unforeseen is the problem "case could not be checked: <type>: <message>"."""
    case = Path(case)
    res = CaseResult(template=template, case=case.name, ok=False)
    try:
        _check(template, case, res)
    except Exception as e:      # one broken case must not stop the others (the CI gate reports every case)
        res.problems.append(f"case could not be checked: {type(e).__name__}: {e}")
    res.problems = [" ".join(p.split()) for p in res.problems]      # one line each (a YAML error spans several)
    res.ok = not res.problems
    return res


def _check(template: str, case: Path, res: CaseResult) -> None:
    if not (case / "case.yaml").is_file():
        res.problems.append("case.yaml is missing")
        return
    try:
        meta = _load_yaml(case / "case.yaml")
        given = _load_yaml(case / "inputs.yaml") if (case / "inputs.yaml").is_file() else {}
    except (OSError, yaml.YAMLError) as e:
        res.problems.append(f"the case's files do not parse: {e}")
        return
    if not isinstance(meta, dict) or not isinstance(given, dict):
        res.problems.append("case.yaml and inputs.yaml must each be a mapping")
        return
    if not (case / "approved.md").is_file():
        res.problems.append("approved.md is missing")
        return
    text = (case / "approved.md").read_text()
    try:
        t = tl.resolve(template)
    except tl.TemplateError as e:
        res.problems.append(f"template {template} does not load: {e}")
        return
    then, now = meta.get("template_version"), t.get("version")
    if then is not None and str(then) != str(now):
        res.notes.append(f"approved with v{then}, template now v{now}")
    try:
        inputs = tl.check_inputs(t, given)
    except tl.TemplateError as e:
        res.problems.append(f"inputs no longer fit {template}: {e}")
        inputs = None
    if inputs is not None:
        try:
            tl.assemble_seed(t, inputs)
        except tl.TemplateError as e:
            res.problems.append(f"the seed no longer assembles: {e}")
    try:
        required, checks = _shape(t)
        res.problems += [f"approved output: {p}" for p in tl.shape_problems(text, required, checks)]
    except tl.TemplateError as e:
        res.problems.append(f"the required shape can't be read: {e}")
    voice, ref = _voice(t, text)
    if voice == "timeout":
        res.problems.append(f"approved output: the voice check timed out ({ref}, {personas.CHECK_TIMEOUT} s)")
    elif voice == "fail":
        if (meta.get("checks") or {}).get("voice") == "fail":
            res.notes.append("voice check failed when approved (not counted)")
        else:
            res.problems.append(f"approved output: the voice check now fails ({ref})")


# -- the command ------------------------------------------------------------------------------------------------------

def _shown(path: Path) -> str:
    """A path for output: relative to the workspace root when inside it, always with `/`."""
    try:
        from dockitchen import workspace
        return path.resolve().relative_to(workspace.settings().root.resolve()).as_posix()
    except Exception:
        return path.as_posix()


def _cell(s: str) -> str:
    return s.replace("|", "\\|").replace("\n", " ")


def _report(f: str, results: list[CaseResult], empty: list[str]) -> None:
    failed = sum(1 for r in results if not r.ok)
    lines = ["", "## DocKitchen template tests", "", "| template | case | result | problems |", "|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r.template} | {r.case} | {'ok' if r.ok else 'FAIL'} | "
                     f"{'<br>'.join(_cell(p) for p in r.problems)} |")
    lines += ["", f"{len(results)} cases, {failed} failed"]
    if empty:
        lines += ["", "No test cases: " + ", ".join(empty)]
    with open(f, "a", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")


def _bad(msg: str):
    from dockitchen.engine.cli import BadInput
    raise BadInput(msg)


def _add(args, template: str) -> int:
    docs = list(args.add or [])
    if args.from_examples:
        docs += list(tl.resolve(template).get("examples") or [])
        if not docs:
            _bad(f"{template} has no examples (dockitchen example add {template} <doc>)")
    refused = 0
    for doc in dict.fromkeys(docs):
        try:
            print(_shown(add_case(template, doc, replace=args.replace)))
        except CaseError as e:
            print(f"error: {e}")
            refused += 1
        except Exception as e:      # one document's failure never stops the rest of the list
            print(f"error: {doc}: {type(e).__name__}: {e}")
            refused += 1
    return BAD if refused else OK


def cmd_test(args) -> int:
    known = tl.list_templates()
    unknown = [t for t in args.templates if t not in known]
    if unknown:
        _bad(f"no template {', '.join(unknown)} (templates: {', '.join(known) or 'none'})")
    if args.add or args.from_examples:
        if len(args.templates) != 1 or args.all:
            _bad("--add and --from-examples need exactly one template: dockitchen test <template> --add <doc>")
        try:
            return _add(args, args.templates[0])
        except tl.TemplateError as e:
            _bad(str(e))
    if not args.templates and not args.all:
        _bad("name a template or add --all: dockitchen test <template> | dockitchen test --all")
    names = known if args.all else list(dict.fromkeys(args.templates))
    results, empty = [], []
    for t in names:
        cs = cases(t)
        if args.case:
            cs = [c for c in cs if c.name == args.case]
        elif not cs:
            empty.append(t)
            if not args.json:
                print(f"{t}: no test cases (dockitchen test {t} --add <doc>)")
            continue
        for c in cs:
            r = check_case(t, c)
            results.append(r)
            if not args.json:
                print(f"{t}/{r.case}: {'ok' if r.ok else 'FAIL'}")
                for p in r.problems:
                    print(f"  {p}")
                for n in r.notes:
                    print(f"  note: {n}")
    if args.case and not results:
        _bad(f"no test case {args.case} in {', '.join(names)}")
    failed = sum(1 for r in results if not r.ok)
    if args.json:
        print(json.dumps({"cases": [asdict(r) for r in results], "failed": failed}, indent=1))
    else:
        print(f"{len(results)} cases, {failed} failed")
    if args.report:
        try:
            _report(args.report, results, empty)
        except OSError as e:
            print(f"error: can't write the report {args.report}: {e}", file=sys.stderr)
            return BAD
    return STOPPED if failed else OK


def add_parser(sub) -> None:
    p = sub.add_parser("test", help="check a template's test cases (approved outputs of finished documents) with "
                                    "no model; add cases with --add or --from-examples")
    p.add_argument("templates", nargs="*", metavar="template", help="the templates to test")
    p.add_argument("--all", action="store_true", help="test every template")
    p.add_argument("--add", nargs="+", metavar="DOC", help="add a test case from each finished document")
    p.add_argument("--replace", action="store_true", help="with --add: make an existing case again")
    p.add_argument("--from-examples", action="store_true", help="add a test case from each of the template's examples")
    p.add_argument("--case", metavar="NAME", help="check only this case")
    p.add_argument("--report", metavar="FILE", help="append a Markdown table of the results to FILE")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_test)
