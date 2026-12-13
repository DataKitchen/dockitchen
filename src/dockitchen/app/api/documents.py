"""The Documents table's API (Step 2.5, Task 3).

    GET  /api/documents             {documents: [DocState + {template_label, deletable}], templates: [{name, label}],
                                    site_url}, newest change first (`site_url`: the local site's address or null)
    POST /api/docs/{doc}/delete     `dockitchen delete <doc> --yes`; a published document: 409

Listing reads in memory and writes nothing. A document that does not read is one row with `key` "broken" and its
`problem`; the others still list. A document with any publish record is not deletable from the app (the CLI's own rule
for a website; the app is stricter for a Google Doc copy too, so the confirm line "It was never published" is true).
"""
from __future__ import annotations

import datetime as dt
import json

from dockitchen.app import bridge, docstate, events
from dockitchen.app.routes import ApiError, Request, route


def _template_labels() -> dict[str, str]:
    from dockitchen.engine import templates_lib as tl
    out: dict[str, str] = {}
    for name in tl.list_templates():
        try:
            out[name] = str(tl.load(name).get("label") or name)
        except Exception:  # noqa: BLE001 - a template that does not read is listed by its name
            out[name] = name
    return out


def _when(s: dict) -> float:
    try:
        return dt.datetime.fromisoformat(s["changed_at"]).timestamp() if s.get("changed_at") else float("-inf")
    except ValueError:
        return float("-inf")


def _seed_title(doc: str) -> str | None:
    """The first line of the brief that is not a comment: a template's brief starts with `<!-- template:... -->`,
    which the flow's own title (its first line) shows for a document with no draft yet."""
    from dockitchen.engine.config import doc_paths
    try:
        lines = doc_paths(doc).seed.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    for line in lines:
        line = line.strip()
        if line and not (line.startswith("<!--") and line.endswith("-->")):
            return line.lstrip("# ").strip() or None
    return None


def listing() -> dict:
    from dockitchen.engine.template_cli import _docs
    labels = _template_labels()
    rows = []
    for doc in _docs():
        s = docstate.as_json(docstate.state(doc))
        if s["title"].lstrip().startswith("<!--"):
            s["title"] = _seed_title(doc) or doc
        tpl = s["template"]
        s["template_label"] = labels.get(tpl, tpl) if tpl else None
        s["deletable"] = s["published"] is None
        rows.append(s)
    rows.sort(key=lambda s: (-_when(s), s["doc"]) if _when(s) != float("-inf") else (float("inf"), s["doc"]))
    used = {r["template"] for r in rows if r["template"] and r["template"] not in labels}
    templates = [{"name": n, "label": l} for n, l in labels.items()] + [{"name": n, "label": n} for n in sorted(used)]
    return {"documents": rows, "templates": templates}


@route("GET", "/api/documents")
def documents(req: Request) -> dict:
    with bridge.reads():
        out = listing()
    out["site_url"] = req.server.site_url
    return out


def _has_publish_record(doc: str) -> bool:
    from dockitchen.engine.config import doc_paths
    f = doc_paths(doc).root / "published.json"
    if not f.is_file():
        return False
    try:
        recs = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False        # the CLI refuses a file it cannot read, and its message reaches the page
    return bool(recs)


@route("POST", "/api/docs/{doc}/delete")
def delete(req: Request) -> dict:
    doc = req.params["doc"]
    with bridge.reads():
        if _has_publish_record(doc):
            raise ApiError(409, "Published documents cannot be deleted")
    out = bridge.run_cli(["delete", doc, "--yes"])
    events.publish("docs")
    return {"deleted": doc, **({"warnings": out["warnings"]} if isinstance(out.get("warnings"), list) else {})}
