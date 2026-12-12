"""`dockitchen example add|remove <template> <doc>` and `example suggest <template>`: the published documents a
template shows its writer (`examples:` in template.yaml; templates_lib.example_texts reads each one's `main`).

`add` and `remove` are template edits: a `save` record with `parts.examples`, written, version-bumped and committed by
the `template apply-edit` writer (template_cli.apply_edit). `add` refuses a document made from another template.
`suggest` lists the newer documents made from the template whose latest `score` is at least the examples' best; it
writes nothing and makes no model calls.
"""
from __future__ import annotations

import json
import sys
from typing import Optional

from dockitchen import jsonout
from dockitchen.engine import ids
from dockitchen.engine import templates_lib as tl
from dockitchen.engine.config import doc_paths

OK, STOPPED, BAD = 0, 1, 2


def _bad(msg: str):
    from dockitchen.engine.cli import BadInput
    raise BadInput(msg)


def _raw(name: str) -> dict:
    try:
        return tl.raw_template(name)
    except tl.TemplateError as e:
        _bad(str(e))


def _examples(name: str) -> list[str]:
    try:
        return list(tl.resolve(name).get("examples") or [])
    except tl.TemplateError as e:
        _bad(str(e))


def _edit(name: str, examples: list[str]) -> dict:
    from dockitchen.engine.template_cli import apply_edit
    rec = {"action": "save", "template": name, "base_version": _raw(name)["version"],
           "parts": {"examples": examples}, "by": "chat", "store": "chat"}
    return apply_edit(rec, rebuild=False)      # examples change no document's snapshot: no canvas to rebuild


def _report(out: dict, doc: str) -> int:
    jsonout.put(template=out["template"], doc=doc, version=out["version"], examples=list(out.get("examples") or []),
                commit=out.get("commit") or "", pushed=bool(out.get("pushed")))
    print(f"{out['template']} v{out['version']}: examples {', '.join(out.get('examples') or []) or 'none'}")
    if out.get("commit"):
        print(f"committed {out['commit']}" + (" and pushed" if out.get("pushed") else ""))
    if out.get("push_error"):
        print(f"warning: {out['push_error']}", file=sys.stderr)
    return OK


def cmd_add(args) -> int:
    name, doc = args.template, args.doc
    _raw(name)
    snap = tl.read_snapshot(doc)
    if snap is None:
        _bad(f"{doc} has no template; only a document made from {name} can be its example")
    if snap.name != name:
        _bad(f"{doc} is made from {snap.name}, not {name}; only a document made from {name} can be its example")
    now = _examples(name)
    if doc in now:
        _bad(f"{doc} is already an example of {name}")
    out = _edit(name, now + [doc])
    out["examples"] = now + [doc]
    return _report(out, doc)


def cmd_remove(args) -> int:
    name, doc = args.template, args.doc
    now = _examples(name)
    if doc not in now:
        _bad(f"{doc} is not an example of {name} (examples: {', '.join(now) or 'none'})")
    rest = [x for x in now if x != doc]
    out = _edit(name, rest)
    out["examples"] = rest
    return _report(out, doc)


def latest_score(doc: str) -> Optional[float]:
    """The total of the document's latest score step that has one (steps in id order), or None."""
    from dockitchen.engine.runner import read_scores
    from dockitchen.engine.steps import list_steps
    for st in sorted((s for s in list_steps(doc) if s.action == "score"), key=lambda s: ids.order_key(s.id),
                     reverse=True):
        total = (read_scores(doc, st.id) or {}).get("total")
        if isinstance(total, (int, float)) and not isinstance(total, bool):
            return float(total)
    return None


def _made_at(doc: str) -> str:
    snap = tl.read_snapshot(doc)
    return str((snap.source.get("adopted_at") if snap is not None else "") or "")


def suggest(name: str) -> dict:
    """{"best": the examples' best score or None, "since": the newest example's adoption time or "",
    "docs": [(doc, score)] best first}."""
    from dockitchen.engine.template_cli import docs_on
    examples = [d for d in _examples(name) if doc_paths(d).state_file.is_file()]
    scores = [s for s in (latest_score(d) for d in examples) if s is not None]
    best = max(scores) if scores else None
    since = max((_made_at(d) for d in examples), default="")
    out = []
    for doc in docs_on(name):
        if doc in examples or _made_at(doc) < since:
            continue
        s = latest_score(doc)
        if s is not None and (best is None or s >= best):
            out.append((doc, s))
    out.sort(key=lambda x: (-x[1], x[0]))
    return {"best": best, "since": since, "docs": out}


def cmd_suggest(args) -> int:
    _raw(args.template)
    res = suggest(args.template)
    if args.json:
        print(json.dumps(res, indent=1))
        return OK
    best = "none" if res["best"] is None else f"{res['best']:g}"
    print(f"{args.template}: examples' best score {best}")
    if not res["docs"]:
        print("no newer document has a score yet" if res["best"] is None else
              "no newer document scores at least that")
        return OK
    for doc, s in res["docs"]:
        print(f"  {doc}  score {s:g}")
    print(f"add one with: dockitchen example add {args.template} <doc>")
    return OK


def add_parser(sub) -> None:
    p = sub.add_parser("example", help="a template's example documents: add, remove, suggest")
    es = p.add_subparsers(dest="ecmd", required=True)
    for op, fn, help in (("add", cmd_add, "make a document made from the template one of its examples"),
                         ("remove", cmd_remove, "stop showing a document as an example")):
        q = es.add_parser(op, help=help)
        q.add_argument("template")
        q.add_argument("doc")
        q.set_defaults(fn=fn, no_doc_check=op == "remove")     # a deleted document can still leave the examples
    q = es.add_parser("suggest", help="newer documents that score at least as well as the examples (no model calls)")
    q.add_argument("template")
    q.add_argument("--json", action="store_true")
    q.set_defaults(fn=cmd_suggest)
