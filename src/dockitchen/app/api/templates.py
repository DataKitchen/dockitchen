"""The Templates API (Step 2.5, Task 5).

    GET  /api/templates                          {templates: [summary], subscription: bool, subscription_backend}
    GET  /api/templates/{template}               summary + {rules, shape, steps, plugins, inputs, versions, documents, comments}
    GET  /api/templates/{template}/like/{target} {doc, template, inputs}: the inputs document `target` was made with
    POST /api/templates/{template}/start         {inputs: {key: text}, title?, notes?, voice?, draft: bool,
                                                 reviews: bool} -> {doc, job?, estimate_calls?}

A summary is `{name, label, version, description, category, destinations: [label], reviewers: [label], meta_line,
calls (the first draft's model calls), calls_text, calls_draft (the same without the review round), extends, sample,
used: {count, last_by}, title_key, notes_key, links_key, estimate_usd, voice, voice_locked}`; a template that does not load has `error` (and the same
keys, empty). `title_key` and `notes_key` are the inputs the New document page's title and notes go to
(`notes_inputs.title_and_notes_keys`; `notes_key` null when the template has no input for notes), `links_key` the
input a link added there goes to (an input keyed `links`, else null). `estimate_usd` (0.5.3): the first draft's
calls (`calls`, the review round included) priced at the server's models, each call at its own role's model
(providers.estimate_calls_usd), so the count and the dollars describe the same calls. Null when the backend bills a
subscription (`subscription: true`; `subscription_backend` names it, claude-cli or codex-cli, so the first page can say
"on your Claude plan" only for claude-cli), a model has no price, or the app has no server configuration.

Starting: `title` and `notes` (the New document page, Step 2.6 plan B17) fill the title and notes inputs over
`inputs`, unless `inputs` names the title input itself: then `title` only names the document (the first page sends
the whole prompt as the topic and its first sentence as the title); a template with no notes input is a 400. `reviews: false` runs the first draft with `--no-review` and
estimates the draft-only calls. `voice` (writers/<name>, 0.6.2) is the voice picked for the document (`new --voice`);
without it the person's favorite applies, else the template's; a template with `voice_locked` refuses another (400).
Reading writes nothing. Starting a document runs `dockitchen new` as a child
process with the inputs in a file (`--inputs-file={file:inputs.yaml}`), never in argv, then, with `draft`, a background
job: `add <doc> draft --scope=document --body-file={file:body.md}` and `run <doc> {step}`. A command error is a 400
with the command's own text (Design call 16f: the form shows it).
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from dockitchen import comments
from dockitchen.app import bridge, docstate
from dockitchen.app.notes_inputs import title_and_notes_keys
from dockitchen.app.routes import ApiError, Request, route
from dockitchen.engine import memo

MAX_SAMPLE = 280
MAX_SHAPE = 600
KEY = re.compile(r"^[a-z][a-z0-9_]*$")


def _tl():
    from dockitchen.engine import templates_lib
    return templates_lib


def _docs_root() -> Path:
    from dockitchen.engine.config import docs_root
    return docs_root()


def _humanize(name: str) -> str:
    text = re.sub(r"[-_]+", " ", str(name)).strip()
    return text[:1].upper() + text[1:]


def _calls_text(n: int) -> str:
    return "1 model call" if n == 1 else f"about {n} model calls"


def _meta_line(t: dict) -> str:
    from dockitchen.workspace import meta_defaults
    m = meta_defaults()
    m.update({k: v for k, v in ((t.get("review") or {}).get("meta") or {}).items() if v is not None})
    if not m.get("auto", True):
        return "It stops after the review so you can pick points"
    picks = m.get("max_picks")
    return "The meta-reviewer applies " + (f"up to {picks} picks" if picks else "its picks") + " on its own"


def _source(doc_dir: Path) -> dict | None:
    f = doc_dir / "recipe" / "template" / "source.yaml"
    try:
        data = memo.safe_load(f.read_text(encoding="utf-8")) if f.is_file() else None
    except (OSError, yaml.YAMLError):
        return None
    return data if isinstance(data, dict) else None


def _made_from() -> dict[str, list[dict]]:
    """{template name: [{doc, version, commit, at}]} from every document's template snapshot."""
    out: dict[str, list[dict]] = {}
    root = _docs_root()
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        src = _source(d)
        if not src or not src.get("template"):
            continue
        try:
            version = int(src.get("version") or 1)
        except (TypeError, ValueError):
            version = 1
        out.setdefault(str(src["template"]), []).append({"doc": d.name, "version": version,
                                                         "commit": str(src.get("commit") or ""),
                                                         "at": str(src.get("adopted_at") or "")})
    return out


def _last_by(docs: list[dict]) -> str | None:
    best = None
    for d in docs:
        who, when = docstate._last_change(_docs_root() / d["doc"])
        if who and when and (best is None or when > best[0]):
            best = (when, who)
    return best[1] if best else None


def _first_paragraph(text: str) -> str:
    text = re.sub(r"^<!--.*?-->\s*$\n?", "", text, flags=re.M)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    for para in re.split(r"\n\s*\n", text):
        para = " ".join(para.split())
        if para and not para.startswith("#"):
            if len(para) > MAX_SAMPLE:
                para = para[:MAX_SAMPLE].rsplit(" ", 1)[0].rstrip(",;:") + "…"
            return para
    return ""


def _sample(t: dict, docs: list[dict]) -> str:
    """The opening of a document made with this template: an example the template names, else the newest document
    that has a text. Empty when none has."""
    from dockitchen.engine import heads
    root = _docs_root()
    names = [n for n in t.get("examples") or [] if isinstance(n, str)]
    names += [d["doc"] for d in sorted(docs, key=lambda d: d["at"], reverse=True) if d["doc"] not in names]
    for n in names:
        folder = root / n
        if not (folder / "recipe" / "seed.md").is_file():
            continue
        try:
            got = _first_paragraph(heads.main_text(folder))
        except Exception:  # noqa: BLE001 - a document that does not read gives no sample, never an error
            continue
        if got:
            return got
    return ""


def _summary(name: str, made: dict[str, list[dict]], models: dict[str, str] | None = None) -> tuple[dict, dict | None]:
    tl = _tl()
    docs = made.get(name, [])
    used = {"count": len(docs), "last_by": _last_by(docs) if docs else None}
    try:
        t = tl.load(name)
        dests = [d.get("label") or d["name"] for d in tl.resolve_destinations(t)]
        panel = list((t.get("review") or {}).get("panel") or [])
        counted = tl.call_count(t)
        calls = counted["total"]
        calls_draft = tl.call_count(tl.draft_only(t))["total"]
        title_key, notes_key = title_and_notes_keys(t)
        return {"name": name, "label": t["label"], "version": t["version"], "description": t.get("description", ""),
                "category": tl.category(t),
                "destinations": dests, "reviewers": [_humanize(r.rsplit("/", 1)[-1]) for r in panel],
                "meta_line": _meta_line(t), "calls": calls, "calls_text": _calls_text(calls),
                "calls_draft": calls_draft, "estimate_usd": _estimate(models, counted),
                "extends": t.get("extends") or "", "sample": _sample(t, docs), "used": used,
                "title_key": title_key, "notes_key": notes_key, "links_key": _links_key(t),
                "voice": t.get("voice") or None, "voice_locked": bool(t.get("voice_locked") and t.get("voice"))}, t
    except tl.TemplateError as e:
        return {"name": name, "label": name, "version": None, "description": "", "category": "", "destinations": [],
                "reviewers": [], "meta_line": "", "calls": 0, "calls_text": "", "calls_draft": 0, "extends": "",
                "sample": "", "used": used, "title_key": None, "notes_key": None, "links_key": None,
                "estimate_usd": None, "voice": None, "voice_locked": False, "error": str(e)}, None


def _billing(req: Request | None) -> tuple[dict[str, str] | None, str | None]:
    """(role -> model the server's jobs use, the subscription backend it bills (claude-cli, codex-cli) or None);
    (None, None) with no server configuration."""
    cfg = getattr(getattr(req, "server", None), "cfg", None) if req is not None else None
    if cfg is None or not hasattr(cfg, "models"):
        return None, None
    import dataclasses

    from dockitchen import backends, providers
    from dockitchen.server import config as config_mod
    from dockitchen.server import settings_models
    try:
        setting = settings_models.effective(cfg)
        backend = config_mod.resolved_backend(dataclasses.replace(cfg, models=setting))
    except (ValueError, OSError):
        return None, None
    if backends._canon(backend) in providers.SUBSCRIPTION_BACKENDS:
        return None, backends._canon(backend)
    return {r: settings_models.model_for(setting, r) for r in backends.ROLES}, None


def _estimate(models: dict[str, str] | None, calls: dict) -> float | None:
    if not models:
        return None
    from dockitchen import providers
    try:
        return providers.estimate_calls_usd(models, calls)
    except Exception:  # noqa: BLE001 - a model string that does not parse gives no estimate, never an error
        return None


def _links_key(t: dict) -> str | None:
    return "links" if any(isinstance(i, dict) and i.get("key") == "links" for i in t.get("inputs") or []) else None


def _input(i: dict) -> dict:
    typ = i.get("type") or "line"
    hint = ""
    if i.get("ends_with"):
        hint = f"Ends with \"{i['ends_with']}\""
    elif typ == "file":
        hint = "A path to a file in this workspace"
    elif typ in ("list", "files"):
        hint = "One per line" + ("" if i.get("required") else ". Optional") + "."
    if typ == "files":
        hint = "One path or URL per line"
    return {"key": i["key"], "label": i["label"], "type": typ, "required": bool(i.get("required")), "hint": hint}


def _steps(t: dict, reviewers: list[str], destinations: list[str]) -> list[str]:
    out = ["Draft from the brief"]
    for s in t.get("steps") or []:
        out.append(str(s.get("label") or s.get("id") or s.get("action") or "Step"))
    tl = _tl()
    if reviewers and not tl.has_loop(t):
        out.append("Review by " + _plain_list(reviewers))
        if (((t.get("review") or {}).get("meta") or {}).get("auto", True)):
            out += ["Meta-reviewer picks the points", "Apply the picks"]
        else:
            out.append("You pick the points")
    if destinations:
        out.append("Publish to " + _plain_list(destinations))
    return out


def _plain_list(items: list[str]) -> str:
    return ", ".join(items[:-1]) + " and " + items[-1] if len(items) > 1 else (items[0] if items else "")


def _plugins(t: dict) -> list[str]:
    out = []
    for s in t.get("steps") or []:
        name = s.get("plugin") or (Path(s["run"]).name if str(s.get("run", "")).startswith("plugins/") else "")
        if name and name not in out:
            out.append(str(name))
    return out


def _shape(t: dict) -> str:
    tl = _tl()
    g = (t.get("shape") or {}).get("guidance")
    text = ""
    if g:
        try:
            text = " ".join(tl.read_part(g).split())
        except tl.TemplateError:
            text = ""
    if not text:
        req = tl.required_shape(t)
        text = "Required: " + ", ".join(req) if req else ""
    return text if len(text) <= MAX_SHAPE else text[:MAX_SHAPE].rsplit(" ", 1)[0] + "…"


def _versions(docs: list[dict]) -> list[dict]:
    seen: dict[int, dict] = {}
    for d in docs:
        cur = seen.get(d["version"])
        if cur is None or d["at"] > cur["at"]:
            seen[d["version"]] = {"version": d["version"], "commit": d["commit"], "at": d["at"]}
    return [seen[v] for v in sorted(seen, reverse=True)]


def _documents(docs: list[dict]) -> tuple[list[dict], list[dict]]:
    """(the documents made from it, their open comments grouped by document)."""
    out, notes = [], []
    with memo.scope():          # read-only: the workspace's signature and the jobs are read once (engine/memo.py)
        jobs = docstate.running_jobs()
        for d in docs:
            s = docstate.state(d["doc"], live_jobs=jobs)
            out.append({"doc": d["doc"], "title": s.title, "version": d["version"], "status": s.word, "tone": s.tone})
            try:
                found = comments.list_comments(d["doc"], status="open")
            except Exception:  # noqa: BLE001 - comments that do not read are skipped, the page still shows
                found = []
            notes += [{"doc": d["doc"], "id": c.id, "author": c.author, "body": c.body, "step": c.step} for c in found]
    return out, notes


@route("GET", "/api/templates")
def list_all(req: Request) -> dict:
    tl = _tl()
    with bridge.reads():
        made = _made_from()
        models, sub = _billing(req)
        return {"templates": [_summary(n, made, models)[0] for n in tl.list_templates()], "subscription": sub is not None,
                "subscription_backend": sub}


@route("GET", "/api/templates/{template}")
def one(req: Request) -> dict:
    tl = _tl()
    name = req.params["template"]
    with bridge.reads():
        if name not in tl.list_templates():
            raise ApiError(404, f"There is no template {name}.")
        made = _made_from()
        out, t = _summary(name, made, _billing(req)[0])
        docs = made.get(name, [])
        documents, notes = _documents(docs)
        out.update({"rules": [], "shape": "", "steps": [], "plugins": [], "inputs": [], "versions": _versions(docs),
                    "documents": documents, "comments": notes})
        if t is not None:
            out.update({"rules": [str(r) for r in t.get("rules") or []], "shape": _shape(t),
                        "steps": _steps(t, out["reviewers"], out["destinations"]), "plugins": _plugins(t),
                        "inputs": [_input(i) for i in t.get("inputs") or []]})
        return out


@route("GET", "/api/templates/{template}/like/{target}")
def like(req: Request) -> dict:
    """The inputs `target` was made with, as text (a list one item per line), for "Make another like this"."""
    target = req.params["target"]
    with bridge.reads():
        f = _docs_root() / target / "recipe" / "inputs.yaml"
        try:
            data = memo.safe_load(f.read_text(encoding="utf-8")) if f.is_file() else None
        except (OSError, yaml.YAMLError):
            data = None
        if not isinstance(data, dict):
            raise ApiError(404, f"There are no inputs saved for {target}.")
        src = _source(_docs_root() / target) or {}
    inputs = {str(k): "\n".join(map(str, v)) if isinstance(v, list) else ("" if v is None else str(v))
              for k, v in data.items()}
    return {"doc": target, "template": str(src.get("template") or ""), "inputs": inputs}


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48].strip("-")
    return s or "document"


def free_name(base: str) -> str:
    """`base`, else `base-2`, `base-3`... the first that no document and no reserved folder uses."""
    root = _docs_root()
    taken = lambda n: n in _tl().RESERVED or (root / n).exists()      # noqa: E731
    if not taken(base):
        return base
    n = 2
    while taken(f"{base}-{n}"):
        n += 1
    return f"{base}-{n}"


@route("POST", "/api/templates/{template}/start")
def start(req: Request) -> dict:
    tl = _tl()
    name = req.params["template"]
    body = req.body if isinstance(req.body, dict) else {}
    given = body.get("inputs", {})
    if not isinstance(given, dict) or not all(isinstance(k, str) and KEY.match(k) and isinstance(v, str)
                                              for k, v in given.items()):
        raise ApiError(400, "inputs must be an object of text values")
    given = dict(given)
    draft, reviews = body.get("draft", False), body.get("reviews", True)
    if not isinstance(draft, bool):
        raise ApiError(400, "draft must be true or false")
    if not isinstance(reviews, bool):
        raise ApiError(400, "reviews must be true or false")
    title, notes = body.get("title"), body.get("notes")
    if any(v is not None and not isinstance(v, str) for v in (title, notes)):
        raise ApiError(400, "title and notes must be text")
    voice = body.get("voice") or None
    if voice is not None:
        bridge.check("voice", voice)
    if draft:
        bridge.require_model()
    with bridge.reads():
        if name not in tl.list_templates():
            raise ApiError(404, f"There is no template {name}.")
        try:
            t = tl.load(name)
        except tl.TemplateError as e:
            raise ApiError(400, str(e)) from None
        if title is not None or notes is not None:      # the New document page: a title and notes
            title_key, notes_key = title_and_notes_keys(t)
            if notes_key is None:
                raise ApiError(400, f"The template {t['label']} has no input for notes, so it cannot start from "
                                    "notes. Pick another template.")
            if title is not None and title_key not in given:
                given[title_key] = title
            if notes is not None:
                given[notes_key] = notes
        first = (t.get("inputs") or [{}])[0].get("key")
        doc = free_name(slug(title if title is not None else (given.get(first, "") if first else "")))
        calls = tl.call_count(t if reviews else tl.draft_only(t))["total"]
    bridge.check("doc", doc)
    inputs_text = yaml.safe_dump(dict(given), sort_keys=False, allow_unicode=True)
    bridge.run_cli(["new", doc, f"--template={name}", "--inputs-file={file:inputs.yaml}",
                    *([f"--voice={voice}"] if voice else [])], {"inputs.yaml": inputs_text})
    out: dict = {"doc": doc}
    if draft:
        from dockitchen.engine.batch import DRAFT_BODY
        run = ["run", doc, "{step}"] + ([] if reviews else ["--no-review"])
        try:
            job = bridge.start_job("draft", doc, [["add", doc, "draft", "--scope=document",
                                                   "--body-file={file:body.md}"], run],
                                   {"body.md": DRAFT_BODY}, calls)
        except ApiError as e:
            raise ApiError(e.status, f"{doc} was made, but its first draft did not start: {e.message}", doc=doc) from None
        out.update({"job": job["job"], "estimate_calls": calls})
    return out
