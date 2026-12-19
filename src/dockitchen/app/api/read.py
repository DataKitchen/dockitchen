"""The read view (Task 34b): a document as one reading page, images inline, for the link an MCP result carries.

    GET /docs/{doc}/read                 the document's current version (its `main` step)
    GET /docs/{doc}/steps/{step}/read    the document as of that step (`seed`: the empty start)

The page is `engine.page.render_page`, the renderer behind `current.html`: it escapes the document's text itself,
and here its images point at the canvas's own image route (`/docs/{doc}/canvas/<path>`, which refuses anything
outside the document's folder). A slim header names the document and the step and links back to `/docs/{doc}`.
An unknown document or step is the app's 404.
"""
from __future__ import annotations

from urllib.parse import quote

from dockitchen.app import bridge
from dockitchen.app.api.doc import _existing
from dockitchen.app.routes import ApiError, Raw, Request, route
from dockitchen.engine import heads
from dockitchen.engine.page import render_page


def step_exists(root, step: str) -> bool:
    steps = root / "recipe" / "steps"
    return step == heads.SEED or (steps.is_dir() and any(steps.glob(f"{step}-*.md")))


def page_text(root, step: str) -> tuple[str, str]:
    """(the document as of `step`, the step whose run made it): the step's nearest ancestor with a run."""
    shown = heads.shown_step(root, step)
    path = heads._run_document(root, shown) if shown != heads.SEED else None
    return (path.read_text(encoding="utf-8") if path is not None else ""), shown


def _page(doc: str, step: str | None) -> Raw:
    with bridge.reads():
        root = _existing(doc)
        if step is None:
            step = heads.main(root)
        elif not step_exists(root, step):
            raise ApiError(404, f"no step {step} in {doc}")
        text, _shown = page_text(root, step)
        body = render_page(text, doc, step, image_base=f"/docs/{doc}/canvas", back=f"/docs/{quote(doc)}")
    return Raw(body.encode("utf-8"), "text/html; charset=utf-8", {"Cache-Control": "no-store"})


@route("GET", "/docs/{doc}/read")
def read_current(req: Request) -> Raw:
    return _page(req.params["doc"], None)


@route("GET", "/docs/{doc}/steps/{step}/read")
def read_step(req: Request) -> Raw:
    return _page(req.params["doc"], req.params["step"])
