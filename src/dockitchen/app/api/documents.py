"""The Documents table's API (Step 2.5, Task 3).

    GET  /api/documents             {documents: [DocState + {template_label, deletable, delete_block, unpublish}],
                                    templates: [{name, label}], site_url}, newest change first (`site_url`: the site
                                    preview's path, `/preview/`, or null). `unpublish` (0.5.2): [{target, label, url,
                                    path, head, at}], the live publishes whose destination can unpublish (unpublish.py
                                    choices); empty when there is none, and then the row offers no Unpublish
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


def listing() -> dict:
    from dockitchen.engine import memo
    with memo.scope():          # read-only: the workspace's signature, the jobs and the user are read once (engine/memo.py)
        return _listing()


def _listing() -> dict:
    from dockitchen.engine.template_cli import _docs
    labels = _template_labels()
    jobs = docstate.running_jobs()
    rows = []
    for doc in _docs():
        s = docstate.as_json(docstate.state(doc, live_jobs=jobs))
        tpl = s["template"]
        s["template_label"] = labels.get(tpl, tpl) if tpl else None
        s["delete_block"] = block(doc, s)
        s["deletable"] = s["delete_block"] is None
        s["unpublish"] = _unpublish_choices(doc) if s.get("published") else []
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


def _unpublish_choices(doc: str) -> list[dict]:
    from dockitchen import unpublish
    try:
        return unpublish.choices(doc)
    except Exception:  # noqa: BLE001 - a row that cannot say offers no Unpublish; the listing still lists
        return []


def _has_publish_record(doc: str) -> bool:
    from dockitchen.engine.config import doc_paths
    f = doc_paths(doc).root / "published.json"
    if not f.is_file():
        return False
    try:
        recs = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False        # the CLI refuses a file it cannot read, and its message reaches the page
    from dockitchen.unpublish import live
    return bool(live(recs))         # an unpublished entry (0.5.2) no longer blocks a delete


def block(doc: str, s: dict | None = None) -> str | None:
    """Why `doc` cannot be deleted now, or None: published, a live job, or claimed by someone else."""
    from dockitchen import claims, identity, jobs
    from dockitchen.workspace import settings
    if (s["published"] is not None) if s is not None else _has_publish_record(doc):
        return "Published documents cannot be deleted"
    live = (s["job"] is not None) if s is not None else any(
        j.get("doc") == doc and j.get("status") in jobs.LIVE for j in jobs.list_jobs(settings().root))
    if live:
        return f"A job is still running on {doc}."
    who = claims.holder(doc)
    if who and who != identity.user():
        return f"{who} is working on {doc}."
    return None


@route("POST", "/api/docs/{doc}/delete")
def delete(req: Request) -> dict:
    doc = req.params["doc"]
    with bridge.reads():
        why = block(doc)
    if why:
        raise ApiError(409, why)
    out = bridge.run_cli(["delete", doc, "--yes"])
    events.publish("docs")
    return {"deleted": doc, "warnings": out["warnings"] if isinstance(out.get("warnings"), list) else []}
