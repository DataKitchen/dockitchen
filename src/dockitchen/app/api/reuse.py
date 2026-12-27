"""Re-use (Step 2.5, Task 13): make another document like this one, save one as a template, make a comment a rule.

    GET  /api/docs/{doc}/reuse          {doc, template, template_label, inputs: [{key, label, text, in_seed}], user}
                                        what the three dialogs need; `template` is "" for a document with none
    POST /api/docs/{doc}/again          {inputs: {key: text}, draft: bool} -> {doc, job?, estimate_calls?}
    POST /api/docs/{doc}/save-template  {template, inputs: {key: text}} -> {template, version, commit, pushed}
    POST /api/docs/{doc}/rule           {text} -> {template, version, commit, pushed}

Every write is a CLI command run as a child process; the text goes in the command's files, never in argv:
`again <doc> <new> --inputs-file={file:inputs.yaml}`, `save-template <doc> <t> --inputs-file={file:inputs.yaml} --yes`
and `template rule add <t> --rule-file={file:rule.md} --by=<user>`. A command's error is a 400 with its own text
(Design call 16f). `again` starts the first draft as a job with the same calls the Templates page uses.
"""
from __future__ import annotations

import re

import yaml

from dockitchen.app import bridge, events
from dockitchen.app.api import templates
from dockitchen.app.routes import ApiError, Request, route

KEY = re.compile(r"^[a-z][a-z0-9_]*$")
MAX_RULE = 2000


def _text_map(value, what: str = "inputs") -> dict[str, str]:
    if not isinstance(value, dict) or not all(isinstance(k, str) and KEY.match(k) and isinstance(v, str)
                                              for k, v in value.items()):
        raise ApiError(400, f"{what} must be an object of text values")
    return dict(value)


def _template_of(doc: str) -> str:
    src = templates._source(templates._docs_root() / doc) or {}
    return str(src.get("template") or "")


def _need_template(doc: str) -> str:
    name = _template_of(doc)
    if not name:
        raise ApiError(400, f"{doc} has no template. Attach one with Attach a template on its Notes view "
                            f"(/docs/{doc}/notes), then try again.")
    return name


@route("GET", "/api/docs/{doc}/reuse")
def info(req: Request) -> dict:
    from dockitchen import identity
    doc = req.params["doc"]
    tl = templates._tl()
    with bridge.reads():
        folder = templates._docs_root() / doc
        if not folder.is_dir():
            raise ApiError(404, f"There is no document {doc}.")
        name, label, rows = _template_of(doc), "", []
        if name:
            try:
                label = tl.load(name)["label"]
            except tl.TemplateError:
                label = name
        f = folder / "recipe" / "inputs.yaml"
        try:
            given = yaml.safe_load(f.read_text(encoding="utf-8")) if f.is_file() else None
        except (OSError, yaml.YAMLError):
            given = None
        try:
            seed = (folder / "recipe" / "seed.md").read_text(encoding="utf-8")
        except OSError:
            seed = ""
        for k, v in (given or {}).items() if isinstance(given, dict) else []:
            if isinstance(v, str) and v.strip() and KEY.match(str(k)):
                rows.append({"key": str(k), "label": templates._humanize(k), "text": v, "in_seed": v in seed})
    return {"doc": doc, "template": name, "template_label": label, "inputs": rows, "user": identity.user()}


@route("POST", "/api/docs/{doc}/again")
def again(req: Request) -> dict:
    tl = templates._tl()
    doc = req.params["doc"]
    body = req.body if isinstance(req.body, dict) else {}
    given = _text_map(body.get("inputs", {}))
    draft = body.get("draft", False)
    if not isinstance(draft, bool):
        raise ApiError(400, "draft must be true or false")
    with bridge.reads():
        name = _need_template(doc)
        try:
            t = tl.load(name)
        except tl.TemplateError as e:
            raise ApiError(400, str(e)) from None
        first = (t.get("inputs") or [{}])[0].get("key")
        new = templates.free_name(templates.slug(given.get(first, "") if first else ""))
        calls = tl.call_count(t)["total"]
    bridge.check("doc", new)
    bridge.run_cli(["again", doc, new, "--inputs-file={file:inputs.yaml}"],
                   {"inputs.yaml": yaml.safe_dump(given, sort_keys=False, allow_unicode=True)})
    events.publish("docs")
    out: dict = {"doc": new}
    if draft:
        from dockitchen.engine.batch import DRAFT_BODY
        try:
            job = bridge.start_job("draft", new, [["add", new, "draft", "--scope=document",
                                                   "--body-file={file:body.md}"], ["run", new, "{step}"]],
                                   {"body.md": DRAFT_BODY}, calls)
        except ApiError as e:
            raise ApiError(e.status, f"{new} was made, but its first draft did not start: {e.message}",
                           doc=new) from None
        out.update({"job": job["job"], "estimate_calls": calls})
    return out


def _result(out: dict) -> dict:
    return {k: out.get(k) for k in ("template", "version", "commit", "pushed")}


@route("POST", "/api/docs/{doc}/save-template")
def save_template(req: Request) -> dict:
    doc = req.params["doc"]
    body = req.body if isinstance(req.body, dict) else {}
    name = body.get("template")
    pairs = _text_map(body.get("inputs", {}))
    if not isinstance(name, str) or not name.strip():
        raise ApiError(400, "Name the new template.")
    bridge.check("new_template", name.strip())
    for k, v in pairs.items():
        if not v.strip():
            raise ApiError(400, f"The text for {k} is empty.")
    out = bridge.run_cli(["save-template", doc, name.strip(), "--inputs-file={file:inputs.yaml}", "--yes"],
                         {"inputs.yaml": yaml.safe_dump(pairs, sort_keys=False, allow_unicode=True)})
    events.publish("templates")
    return {"template": out.get("template") or name.strip(), "version": out.get("version"),
            "commit": out.get("commit"), "pushed": out.get("pushed")}


@route("POST", "/api/docs/{doc}/rule")
def rule(req: Request) -> dict:
    from dockitchen import identity
    doc = req.params["doc"]
    body = req.body if isinstance(req.body, dict) else {}
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ApiError(400, "The rule is empty.")
    if len(text) > MAX_RULE:
        raise ApiError(400, f"A rule is at most {MAX_RULE} characters.")
    with bridge.reads():
        name = _need_template(doc)
    by = identity.user()
    out = bridge.run_cli(["template", "rule", "add", name, "--rule-file={file:rule.md}", f"--by={by}"],
                         {"rule.md": text.strip()})
    events.publish("templates")
    return _result(out) | {"template": name}
