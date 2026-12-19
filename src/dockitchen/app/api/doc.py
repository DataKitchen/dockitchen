"""One document in the app (Step 2.5, Task 4; Design calls 7-9): its state and the canvas page, data and images.

    GET /api/docs/{doc}                     docstate.state(doc) as JSON + {comments_enabled, claims_enabled, busy}
                                            (`?step=<id>`: the step a step link names, which the canvas opens on)
    GET /docs/{doc}/canvas/                 flow_canvas.html in app mode: <html data-host="app">, the page title,
                                            static/canvas/* at its </head>, a nonce on every <script> (the server)
    GET /docs/{doc}/canvas/data.json        flow_canvas.build(doc), built in memory (no flow/ folder is written)
    GET /docs/{doc}/canvas/{path}           an image inside the document folder (.png .jpg .jpeg .webp .gif .svg),
                                            resolved, never through a symlink out; SVG sandboxed; anything else 404

The canvas page holds no workspace text but its title (escaped): the data comes from data.json, and the workspace's
Instructions fragment (raw HTML) and the template viewer are left out (the app has its own pages for both).
"""
from __future__ import annotations

import html
import re
from pathlib import Path

from dockitchen.app import bridge, docstate, routes
from dockitchen.app.routes import ApiError, Raw, Request, route

IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif",
          ".svg": "image/svg+xml"}
VIDEOS = {".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime"}
SVG_CSP = "sandbox; default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'"
_FONTS = re.compile(r'<link\b[^>]*fonts\.googleapis\.com[^>]*>\s*', re.I)
_APP_START = '<div class="app">'
_HEAD = ('<!DOCTYPE html>\n<html lang="en" data-host="app">\n<head>\n<meta charset="utf-8">\n'
         '<meta name="viewport" content="width=device-width,initial-scale=1">\n')


def _step(req: Request) -> str | None:
    step = req.query.get("step")
    return bridge.check("step", step) if step is not None else None


@route("GET", "/api/docs/{doc}")
def doc(req: Request) -> dict:
    step = _step(req)
    with bridge.reads():
        if not _doc_root(req.params["doc"]).is_dir():
            raise ApiError(404, f"no document {req.params['doc']}")
        s = docstate.state(req.params["doc"], step=step)
    out = docstate.as_json(s)
    writable = not s.read_only
    out.update(comments_enabled=writable, claims_enabled=writable, busy=bridge.busy(req.params["doc"]))
    return out


def _doc_root(doc: str) -> Path:
    from dockitchen.engine.config import doc_paths
    return doc_paths(doc).root


def _existing(doc: str) -> Path:
    root = _doc_root(doc)
    if not (root / "recipe" / "seed.md").is_file():
        raise ApiError(404, f"no document {doc}")
    return root


def canvas_html(doc: str, static: Path | None = None) -> str:
    """The canvas page for `doc` in app mode (no nonce yet: the server adds it to every <script>)."""
    from dockitchen import flow_canvas
    page = (flow_canvas.HERE / "flow_canvas.html").read_text(encoding="utf-8")
    page = page.replace("<!--INSTRUCTIONS-->", "", 1).replace("<!--TEMPLATE_VIEWER-->", "", 1)
    page = _FONTS.sub("", page, count=1)
    title = html.escape(flow_canvas.page_title(doc), quote=False)
    page = page.replace(flow_canvas.TITLE_TAG, f"<title>{title}</title>", 1)
    tags = routes.asset_tags("canvas", static)
    head, sep, body = page.partition(_APP_START)
    if not sep:
        raise RuntimeError("flow_canvas.html has no app element")
    return f"{_HEAD}{head}{tags}\n</head>\n<body>\n{sep}{body}\n</body>\n</html>\n"


@route("GET", "/docs/{doc}/canvas/")
def canvas(req: Request) -> Raw:
    with bridge.reads():
        _existing(req.params["doc"])
        page = canvas_html(req.params["doc"], req.server.static)
    return Raw(page.encode("utf-8"), "text/html; charset=utf-8", {"Cache-Control": "no-store"})


@route("GET", "/docs/{doc}/canvas/data.json")
def canvas_data(req: Request) -> Raw:
    with bridge.reads():
        _existing(req.params["doc"])
        body = docstate.canvas_json(req.params["doc"])      # built once per signature of the document's files
    return Raw(body, "application/json; charset=utf-8", {"Cache-Control": "no-store"})


@route("GET", "/docs/{doc}/canvas/{path}")
def canvas_file(req: Request) -> Raw:
    rel = req.params["path"]
    ext = Path(rel).suffix.lower()
    if ext not in IMAGES and ext not in VIDEOS:
        raise ApiError(404, "no such file")
    with bridge.reads():
        root = _existing(req.params["doc"]).resolve()
        target = (root / rel).resolve()
        if root not in target.parents or not target.is_file() or target.suffix.lower() != ext:
            raise ApiError(404, "no such file")
        body = target.read_bytes()
    headers = {"Cache-Control": "no-cache"}
    if ext in VIDEOS:
        return _video(body, VIDEOS[ext], req.range, headers)
    if ext == ".svg":
        headers["Content-Security-Policy"] = SVG_CSP
    return Raw(body, IMAGES[ext], headers)


def _video(body: bytes, ctype: str, rng: str, headers: dict) -> Raw:
    """A video, whole or one byte range (Safari plays an mp4 only from 206 answers; every browser needs them to seek)."""
    size = len(body)
    headers = {**headers, "Accept-Ranges": "bytes"}
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip())
    if not m or (m.group(1) == "" and m.group(2) == ""):
        return Raw(body, ctype, headers)
    if m.group(1) == "":                       # the last N bytes
        start, end = max(0, size - int(m.group(2))), size - 1
    else:
        start = int(m.group(1))
        end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
    if start >= size or start > end:
        return Raw(b"", ctype, {**headers, "Content-Range": f"bytes */{size}"}, status=416)
    return Raw(body[start:end + 1], ctype, {**headers, "Content-Range": f"bytes {start}-{end}/{size}"}, status=206)
