"""The Documents table's API (Step 2.5, Task 3).

    GET  /api/documents             {documents: [DocState + {template_label, deletable, delete_block, unpublish}],
                                    templates: [{name, label}], site_url}, newest change first (`site_url`: the site
                                    preview's path, `/preview/`, or null). `unpublish` (0.5.2): [{target, label, url,
                                    path, head, at}], the live publishes whose destination can unpublish (unpublish.py
                                    choices); empty when there is none, and then the row offers no Unpublish
    GET  /api/documents?per=N&page=P&q=&template=&published=yes|no
                                    One page of it (0.5.4): `per` is 10, 25 or 50, `page` counts from 1, and the page's
                                    filters run here: `q` (title or template label, any case), `template` (its name),
                                    `published`. Adds {total (rows that match), all (every document), page, per,
                                    pages}. Only the page's rows get `unpublish` and `delete_block`, the slow part.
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


PER_PAGE = (10, 25, 50)


def listing(page: dict | None = None) -> dict:
    """Every document, newest change first; with `page` ({per, page, q, template, published}) only the rows that match
    the filters and fall on that page."""
    from dockitchen.engine import memo
    with memo.scope():          # read-only: the workspace's signature, the jobs and the user are read once (engine/memo.py)
        return _listing(page)


def _matches(s: dict, q: str, template: str, published: str) -> bool:
    if q and q not in (str(s.get("title") or "") + " " + str(s.get("template_label") or "")).lower():
        return False
    if template and s.get("template") != template:
        return False
    if published == "yes" and not s.get("published"):
        return False
    return not (published == "no" and s.get("published"))


def _order(rows: list[dict]) -> None:
    rows.sort(key=lambda s: (-_when(s), s["doc"]) if _when(s) != float("-inf") else (float("inf"), s["doc"]))


def _templates(labels: dict[str, str], rows: list[dict]) -> list[dict]:
    used = {r["template"] for r in rows if r["template"] and r["template"] not in labels}
    return [{"name": n, "label": l} for n, l in labels.items()] + [{"name": n, "label": n} for n in sorted(used)]


def _full(doc: str, jobs: list[dict], labels: dict[str, str]) -> dict:
    s = docstate.as_json(docstate.state(doc, live_jobs=jobs))
    tpl = s["template"]
    s["template_label"] = labels.get(tpl, tpl) if tpl else None
    return s


def _agrees(keys: dict, s: dict) -> bool:
    """Do a row's list keys say what its state says? (A document the keys read but the state calls broken does not.)"""
    return (keys["changed_at"] == s["changed_at"] and keys["template"] == s["template"]
            and keys["published"] == (s["published"] is not None) and keys["broken"] == (s["key"] == "broken"))


def _listing(page: dict | None = None) -> dict:
    from dockitchen.engine.template_cli import _docs
    labels = _template_labels()
    jobs = docstate.running_jobs()
    docs = list(_docs())
    out: dict = {}
    if page is not None and not str(page.get("q") or "").strip():
        # 0.7.1: sort, filter and count on each document's list keys (docstate.list_keys: no canvas build), and build
        # the full state only for the page's rows. A row whose state disagrees with its keys (a document only the
        # full read finds broken) falls back to building every row, so the answer is always the full one's.
        keyed = [{"doc": d, **docstate.list_keys(d)} for d in docs]
        _order(keyed)
        hits = [r for r in keyed if _matches(r, "", str(page.get("template") or ""), str(page.get("published") or ""))]
        per = page["per"]
        pages = max(1, -(-len(hits) // per))
        at = min(max(1, page["page"]), pages)          # past the end (a delete, a narrower filter): the last page
        shown = []
        for r in hits[(at - 1) * per: at * per]:
            s = _full(r["doc"], jobs, labels)
            if not _agrees(r, s):
                shown = None
                break
            shown.append(s)
        if shown is not None:
            out.update(templates=_templates(labels, keyed), total=len(hits), all=len(keyed), page=at, per=per,
                       pages=pages)
            return _finish(out, shown)
    rows = [_full(doc, jobs, labels) for doc in docs]
    _order(rows)
    out["templates"] = _templates(labels, rows)
    shown = rows
    if page is not None:
        q = str(page.get("q") or "").strip().lower()
        hits = [r for r in rows if _matches(r, q, str(page.get("template") or ""), str(page.get("published") or ""))]
        per = page["per"]
        pages = max(1, -(-len(hits) // per))
        at = min(max(1, page["page"]), pages)          # past the end (a delete, a narrower filter): the last page
        shown = hits[(at - 1) * per: at * per]
        out.update(total=len(hits), all=len(rows), page=at, per=per, pages=pages)
    return _finish(out, shown)


def _finish(out: dict, shown: list[dict]) -> dict:
    for s in shown:                                    # the slow part, for the rows on the page only
        s["delete_block"] = block(s["doc"], s)
        s["deletable"] = s["delete_block"] is None
        s["unpublish"] = _unpublish_choices(s["doc"]) if s.get("published") else []
    out["documents"] = shown
    return out


def _page_args(query: dict) -> dict | None:
    if not query.get("per"):
        return None
    try:
        per, at = int(query["per"]), int(query.get("page") or 1)
    except ValueError:
        raise ApiError(400, "per and page are whole numbers") from None
    if per not in PER_PAGE:
        raise ApiError(400, "per is 10, 25 or 50")
    published = query.get("published") or ""
    if published not in ("", "yes", "no"):
        raise ApiError(400, "published is yes or no")
    return {"per": per, "page": at, "q": query.get("q") or "", "template": query.get("template") or "",
            "published": published}


@route("GET", "/api/documents")
def documents(req: Request) -> dict:
    page = _page_args(req.query)
    with bridge.reads():
        out = listing(page)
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
