"""`dockitchen batch <template> <inputs.csv|dir/> [--draft] [--yes]`: many documents from one template.

A CSV makes one document per row: its columns are the template's input keys, plus an optional `doc` (the document's
name; without it, a slug of the row's first required input). A folder makes one document per file (hidden files
skipped): the file's text becomes the `sources` input and its name, slugged, the document's.

Without --yes it prints the plan (`<n> documents; <m> model calls`) and creates nothing. With --yes it runs `new` for
each row and, with --draft, the first draft (`add <doc> draft` + `run`), one row at a time. Bad names (repeated,
taken, reserved) refuse the whole batch before anything is created; a row that fails later is reported and the rest
go on, and the command then exits 1.
"""
from __future__ import annotations

import csv
import re
import tempfile
from pathlib import Path

import yaml

from dockitchen import jsonout
from dockitchen.engine import templates_lib as tl
from dockitchen.engine.config import doc_paths

OK, STOPPED, BAD = 0, 1, 2
DRAFT_BODY = "Draft it."
SOURCES = "sources"
NAME_MAX = 60


def _bad(msg: str):
    from dockitchen.engine.cli import BadInput
    raise BadInput(msg)


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return s[:NAME_MAX].rstrip("-")


def _first_required(t: dict) -> str | None:
    req = [i["key"] for i in t.get("inputs") or [] if i.get("required")]
    return req[0] if req else None


def rows(t: dict, source: Path) -> list[dict]:
    """[{"doc": name, "inputs": {key: value}}] in file order."""
    if source.is_dir():
        if SOURCES not in [i["key"] for i in t.get("inputs") or []]:
            _bad(f"template {t['name']} has no `{SOURCES}` input, so a folder cannot fill it; use a CSV")
        files = sorted(f for f in source.iterdir() if f.is_file() and not f.name.startswith("."))
        return [{"doc": slug(f.stem), "inputs": {SOURCES: f.read_text()}} for f in files]
    if not source.is_file():
        _bad(f"no file or folder {source}")
    with source.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        data = [dict(r) for r in reader]
    key = _first_required(t)
    out = []
    for n, r in enumerate(data, start=2):       # line 1 is the header
        name = (r.pop("doc", None) or "").strip()
        inputs = {k: v for k, v in r.items() if k is not None and (v or "").strip()}
        if not name:
            if key is None:
                _bad(f"{source.name} line {n}: no `doc` column and {t['name']} has no required input to name it by")
            name = slug(inputs.get(key, ""))
        out.append({"doc": name, "inputs": inputs, "line": n})
    return out


def check_names(plan: list[dict]) -> list[str]:
    """Every problem with the names, so nothing is created until they are all good."""
    errs, seen = [], set()
    for r in plan:
        name = r["doc"]
        where = f"line {r['line']}: " if "line" in r else ""
        if not name:
            errs.append(f"{where}no name (empty `doc` and first required input)")
        elif name in tl.RESERVED or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
            errs.append(f"{where}{name!r} is not a document name (lowercase letters, digits and dashes)")
        elif name in seen:
            errs.append(f"{where}{name} is repeated")
        elif doc_paths(name).root.exists():
            errs.append(f"{where}{name} already exists")
        seen.add(name)
    return errs


def _draft(doc: str) -> int:
    from dockitchen.engine import cli
    from dockitchen.engine.steps import get_current
    code = cli.main(["add", doc, "draft", "--scope", "document", "--body", DRAFT_BODY])
    if code != OK:
        return code
    return cli.main(["run", doc, get_current(doc)])


def cmd_batch(args) -> int:
    from dockitchen.engine import cli
    try:
        t = tl.load(args.template)
    except tl.TemplateError as e:
        _bad(str(e))
    plan = rows(t, Path(args.source))
    if not plan:
        _bad(f"{args.source}: no rows")
    errs = check_names(plan)
    if errs:
        _bad("nothing created: " + "; ".join(errs))
    from dockitchen import onlywriter
    for r in plan:      # a team document is the server's: refuse the whole batch before anything is created
        onlywriter.refuse_local(r["doc"])
    calls = len(plan) * tl.call_count(t)["total"] if args.draft else 0
    for r in plan:
        print(f"  {r['doc']}")
    print(f"{len(plan)} documents; {calls} model calls")
    if not args.yes:
        print("nothing created; add --yes")
        return OK
    failed = []
    args.created = []           # the documents `new` made: engine/stepcmd.py links the step when there is one
    for r in plan:
        doc = r["doc"]
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
            yaml.safe_dump(r["inputs"], fh, sort_keys=False, allow_unicode=True)
        try:
            code = cli.main(["new", doc, "--template", args.template, "--inputs-file", fh.name])
        finally:
            Path(fh.name).unlink(missing_ok=True)
        if code == OK:
            args.created.append(doc)
        if code == OK and args.draft:
            code = _draft(doc)
        if code == OK:
            print(f"{doc}: done")
        else:
            failed.append(doc)
            print(f"{doc}: {'stopped' if code == STOPPED else 'failed'} (exit {code})")
    print(f"{len(plan) - len(failed)} done, {len(failed)} failed" + (f": {', '.join(failed)}" if failed else ""))
    jsonout.put(created=args.created, failed=failed)
    return STOPPED if failed else OK


def add_parser(sub) -> None:
    p = sub.add_parser("batch", help="many documents from one template: a CSV row or a file each (plan; --yes)")
    p.add_argument("template")
    p.add_argument("source", metavar="inputs.csv|dir/")
    p.add_argument("--draft", action="store_true", help="also run each document's first draft")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_batch)
