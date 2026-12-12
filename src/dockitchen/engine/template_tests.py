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
import difflib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

from dockitchen.engine import heads, store
from dockitchen.engine import ids as _ids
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


def _live_cases(args, names: list[str]) -> int:
    picked: list[tuple[str, Path]] = []
    for t in names:
        cs = [c for c in cases(t) if not args.case or c.name == args.case]
        if not cs and not args.case:
            print(f"{t}: no test cases (dockitchen test {t} --add <doc>)")
        picked += [(t, c) for c in cs]
    if args.case and not picked:
        _bad(f"no test case {args.case} in {', '.join(names)}")
    return _live(args, picked)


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
    if args.live:
        return _live_cases(args, names)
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


# -- live: the changed template, once more, on each case's frozen inputs -----------------------------------------------

DIFF_CAP = 4000
LIVE_TIMEOUT = 900          # seconds for one case's draft and review round
SEVERITIES = ("high", "medium", "low")


@dataclass
class LiveResult:
    case: str
    draft: str
    words: tuple[int, int]
    shape: list[str]
    voice_ok: bool | None
    points: dict[str, dict[str, int]]
    diff: str
    error: str | None = None


def _review_panel(t: dict) -> list[str]:
    """The reviewers a live run's review round uses: what `cli.review_panel` gives a document made from the template
    (its panel; with none, every prose reviewer less the other audiences' reviewers)."""
    panel = list((t.get("review") or {}).get("panel") or [])
    if panel:
        return panel
    from dockitchen import audiences
    from dockitchen.engine.improve import default_reviewers
    return audiences.filter_panel(default_reviewers(), audiences.for_kind(t.get("kind") or {}))


def live_calls(template: str) -> int:
    """Model calls of one live case: the draft + one per model reviewer of the panel the run will use (no
    meta-review, no template steps)."""
    return 1 + tl._model_count(_review_panel(tl.resolve(template)))


def _latest_dir(doc_root: Path, sid: str) -> Path | None:
    f = doc_root / "build" / sid / "latest"
    if not f.is_file():
        return None
    run = doc_root / "build" / sid / "runs" / f.read_text().strip()
    return run if run.is_dir() else None


def _live_env(copy: Path, rel: Path) -> dict:
    """The environment of every command: the copy as the workspace and its documents folder as $WRITER_DOCS (never
    the real one's), DOCKITCHEN_USER=test, the panel's review round on (the draft's review is what a live test reports)."""
    from dockitchen import workspace
    env = dict(os.environ)
    env.update({workspace.ENV: str(copy), "WRITER_DOCS": str(copy / rel), "DOCKITCHEN_USER": "test",
                "WRITER_AUTO_REVIEW": "1"})
    return env


def _tail(out: str) -> str:
    return " ".join("\n".join(out.strip().splitlines()[-6:]).split())


def _dockitchen(copy: Path, rel: Path, tmp: Path, *argv: str) -> tuple[bool, str]:
    """(ok, output) of `python -m dockitchen <argv>` against the workspace copy, run from `tmp` (outside the copy)."""
    from dockitchen.engine import replaycheck
    code, out = replaycheck._run_replay([sys.executable, "-m", "dockitchen", *argv], tmp, _live_env(copy, rel),
                                        LIVE_TIMEOUT)
    if code is None:
        return False, f"did not finish in {LIVE_TIMEOUT} s"
    lines = out.rstrip("\n").split("\n")
    if code in (0, 1) and lines and lines[-1].startswith("step ") and ": " in lines[-1]:
        out = "\n".join(lines[:-1]) + "\n"        # the step line (engine/stepcmd.py) is not part of an error's tail
    return code == 0, out


def _dockitchen_json(copy: Path, rel: Path, tmp: Path, *argv: str) -> tuple[bool, dict, str]:
    """(ok, its JSON object, its output) of `python -m dockitchen <argv> --json` against the workspace copy, run from
    `tmp`: stdout is the object; the output is stderr, then the error object's sentence when it failed."""
    from dockitchen import portable
    p = portable.popen_group([sys.executable, "-m", "dockitchen", *argv, "--json"], cwd=tmp, env=_live_env(copy, rel),
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out, err = p.communicate(timeout=LIVE_TIMEOUT)
    except subprocess.TimeoutExpired:
        portable.kill_group(p)
        p.communicate()
        return False, {}, f"did not finish in {LIVE_TIMEOUT} s"
    try:
        obj = json.loads(out or "")
    except ValueError:
        obj = {}
    obj = obj if isinstance(obj, dict) else {}
    text = "\n".join(x for x in ((err or "").strip(), f"error: {obj['error']}" if obj.get("error") else
                                  (out or "").strip()) if x)
    return p.returncode == 0, obj, text


def _live_copy(template: str, tmp: Path) -> Path:
    """The temp copy of the workspace inside `tmp` (made on first use, with its state and git sync contained)."""
    from dockitchen import workspace
    from dockitchen.engine import replaycheck
    copy = tmp / "ws"
    if not copy.is_dir():
        root = workspace.settings().root.resolve()
        replaycheck.copy_workspace(root, copy, workspace.settings(root).state)
        replaycheck._contain(copy)
        _copy_untracked(template, copy)
    return copy


def _copy_untracked(template: str, copy: Path) -> None:
    """The template folder's untracked, non-ignored files into the same place in the copy (copy_workspace copies only
    what git tracks, so a new brief or include not yet added would otherwise test the old template)."""
    from dockitchen import workspace
    root = workspace.settings().root.resolve()
    folder = (tl.templates_root() / template).resolve()
    try:
        rel = folder.relative_to(root)
    except ValueError:
        return          # a template outside the workspace is not in the copy: it is read where it is
    r = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--others", "--exclude-standard", "--",
                        rel.as_posix()], capture_output=True, timeout=60)
    if r.returncode != 0:
        return
    for name in (n for n in r.stdout.decode().split("\0") if n):
        src = root / name
        if src.is_file() and not src.is_symlink() and not name.startswith(f"{rel.as_posix()}/{CASES_DIR}/"):
            (copy / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, copy / name)


def live_case(template: str, case: Path, tmp: Path) -> LiveResult:
    """Run the template once more on the case's frozen inputs, in a temp copy of the workspace (never the real one):
    the case's draft_note as the draft, then the panel's review round, no meta-review and no template steps. Never
    raises: a failure is the result's `error`."""
    from dockitchen import workspace
    from dockitchen.engine import replaycheck
    from dockitchen.engine.document import Document
    case, tmp = Path(case), Path(tmp)
    res = LiveResult(case.name, "", (0, 0), [], None, {}, "", None)
    try:
        approved = (case / "approved.md").read_text()
        res.words = (len(approved.split()), 0)
        meta = _load_yaml(case / "case.yaml")
        t = tl.resolve(template)
        root = workspace.settings().root.resolve()
        rel = replaycheck._docs_rel(root)
        copy = _live_copy(template, tmp)
        doc = f"t-{case.name}"
        ok, out = _dockitchen(copy, rel, tmp, "new", doc, "--template", template, "--inputs-file",
                              str((case / "inputs.yaml").resolve()))
        if not ok:
            res.error = f"new: {_tail(out)}"
            return res
        if (case / "sources").is_dir():
            shutil.copytree(case / "sources", copy / rel / doc / "sources", dirs_exist_ok=True)
        ok, added, out = _dockitchen_json(copy, rel, tmp, "add", doc, "draft", "--scope", "document",
                                          "--body", str(meta.get("draft_note") or ""))
        sid = str(added.get("step") or "")
        if not ok or not _ids.is_step_id(sid):
            res.error = f"add: {_tail(out)}"
            return res
        ok, out = _dockitchen(copy, rel, tmp, "run", doc, sid, "--no-meta", "--no-steps")
        doc_root = copy / rel / doc
        run = _latest_dir(doc_root, sid)
        if not ok or run is None or not (run / "document.md").is_file():
            res.error = f"run: {_tail(out)}"
            return res
        res.draft = Document.parse((run / "document.md").read_text()).render(markers=False)
        res.words = (res.words[0], len(res.draft.split()))
        required, checks = _shape(t)
        res.shape = tl.shape_problems(res.draft, required, checks)
        voice, _ = _voice(t, res.draft)
        res.voice_ok = {"pass": True, "fail": False}.get(voice)
        diff = "".join(difflib.unified_diff(approved.splitlines(True), res.draft.splitlines(True),
                                            "approved", "new", n=2))
        res.diff = diff if len(diff) <= DIFF_CAP else diff[:DIFF_CAP] + "\n... (diff cut at 4000 characters)\n"
        from dockitchen.engine.reviews import parse_points
        for f in sorted((doc_root / "build").glob("*/runs/*/reviews/*.md")):      # the draft's review round
            counts = dict.fromkeys(SEVERITIES, 0)
            for p in parse_points(f.read_text(), f.stem):
                counts[p.severity] += 1
            res.points[f.stem] = counts
    except Exception as e:      # one case's failure never stops the others
        res.error = res.error or f"{type(e).__name__}: {e}"
    return res


def _live_lines(template: str, r: LiveResult) -> list[str]:
    if r.error:
        return [f"{template}/{r.case}: error: {r.error}"]
    voice = {True: "ok", False: "FAIL", None: "none"}[r.voice_ok]
    lines = [f"{template}/{r.case}: words {r.words[0]} -> {r.words[1]}",
             f"  shape: {'ok' if not r.shape else '; '.join(r.shape)}", f"  voice: {voice}"]
    for name, c in r.points.items():
        lines.append(f"  {name}: " + ", ".join(f"{s} {c[s]}" for s in SEVERITIES))
    lines.append("  diff:" if r.diff else "  diff: none")
    lines += ["    " + ln for ln in r.diff.splitlines()]
    return lines


def _live_report(f: str, rows: list[tuple[str, LiveResult]]) -> None:
    lines = ["", "## DocKitchen live template test", ""]
    for t, r in rows:
        lines.append(f"### {t}/{r.case}")
        lines.append("")
        if r.error:
            lines += [f"Error: {r.error}", ""]
            continue
        lines += [f"- words: {r.words[0]} -> {r.words[1]}",
                  f"- shape: {'ok' if not r.shape else '; '.join(r.shape)}",
                  f"- voice: {({True: 'ok', False: 'FAIL', None: 'none'})[r.voice_ok]}"]
        lines += [f"- {n}: " + ", ".join(f"{s} {c[s]}" for s in SEVERITIES) for n, c in r.points.items()]
        lines += ["", "```diff", r.diff.rstrip("\n") or "(no difference)", "```", ""]
    with open(f, "a", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")


def _live(args, picked: list[tuple[str, Path]]) -> int:
    calls = sum(live_calls(t) for t, _ in picked)
    if not args.yes:
        print(f"live test of {len(picked)} cases costs {calls} model calls; add --yes")
        return OK
    rows: list[tuple[str, LiveResult]] = []
    try:
        with tempfile.TemporaryDirectory(prefix="dockitchen-test-live-") as tmp:
            for t, c in picked:
                r = live_case(t, c, Path(tmp))
                rows.append((t, r))
                if not args.json:
                    print("\n".join(_live_lines(t, r)))
    finally:
        from dockitchen import workspace
        workspace._load.cache_clear()
    errors = sum(1 for _, r in rows if r.error)
    shape = sum(1 for _, r in rows if not r.error and r.shape)
    if args.json:
        print(json.dumps({"live": [{"template": t, **asdict(r)} for t, r in rows]}, indent=1))
    else:
        print(f"{len(rows)} cases, {errors} errors, {shape} with shape problems")
    if args.report:
        try:
            _live_report(args.report, rows)
        except OSError as e:
            print(f"error: can't write the report {args.report}: {e}", file=sys.stderr)
            return BAD
    return STOPPED if shape or (rows and errors == len(rows)) else OK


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
    p.add_argument("--live", action="store_true", help="run the template once more on each case's frozen inputs "
                                                       "(model calls) and report the draft diff, shape, voice and "
                                                       "the panel's points")
    p.add_argument("--yes", action="store_true", help="with --live: spend the model calls")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_test)
