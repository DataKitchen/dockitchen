"""The image upload route (0.6.2): `PUT /mcp/upload/<id>`, where the curl command `image_upload` answers sends a file.

It takes no session and no MCP bearer token: the single-use upload token in the `X-DocKitchen-Upload-Token` header is
the whole of its authority, and `uploads.receive` checks it (constant time), the expiry, that it has not sent before,
and the bytes (10 MB, PNG, JPEG, WebP or GIF by their first bytes; no SVG). Under `/mcp`, so the gates treat it as a
machine path: https only (`HttpsOnly`), no cookie, no CSRF header, no JSON content type, while a browser request from
another origin or site is still refused (`RequestGate`). `BodyLimit` lets its body be up to 10 MB of raw bytes. The
token is never in the URL, and never logged: the log line names the upload id only.
"""
from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from dockitchen import images_store, uploads

LOG = logging.getLogger("dockitchen.server.uploads")


def mount(app: FastAPI, workspace) -> None:
    @app.put(uploads.PATH + "{upload_id}")
    async def upload(request: Request, upload_id: str) -> JSONResponse:
        token = request.headers.get(uploads.TOKEN_HEADER, "")
        try:
            data = await request.body()
        except ClientDisconnect:        # BodyLimit cut a body with no Content-Length past the limit
            return JSONResponse({"error": f"the image is larger than "
                                          f"{images_store._mb(images_store.MAX_IMAGE_BYTES)}"}, 413)
        try:
            got = await run_in_threadpool(uploads.receive, workspace, upload_id, token, data)
        except uploads.UploadError as e:
            LOG.info("upload %s refused (%s)", upload_id if uploads.ID_RE.fullmatch(upload_id) else "?", e.status)
            return JSONResponse({"error": str(e)}, e.status)
        LOG.info("upload %s received: %s, %d bytes", upload_id, got["type"], got["bytes"])
        return JSONResponse({"upload": upload_id, "type": got["type"], "bytes": got["bytes"],
                             "next": f"call add_image with upload: {upload_id} (it is for this document and you only)"})
