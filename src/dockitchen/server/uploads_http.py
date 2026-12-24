"""The image upload route (0.6.2): `PUT /mcp/upload/<id>`, where the curl command `image_upload` answers sends a file.

It takes no session and no MCP bearer token: the single-use upload token in the `X-DocKitchen-Upload-Token` header is
the whole of its authority. The route checks the id, the token (constant time) and the expiry (`uploads.check`)
before it reads a byte of the body, and answers 403 at once otherwise; too many 403s from one client address within
`FAILURE_WINDOW_S` get 429. Then it reads the body in chunks and stops with 413 past 10 MB, and `uploads.receive`
checks it all again and the bytes (PNG, JPEG, WebP or GIF by their first bytes; no SVG). Under `/mcp`, so the gates
treat it as a machine path: https only (`HttpsOnly`), no cookie, no CSRF header, no JSON content type, while a browser
request from another origin or site is still refused (`RequestGate`). `BodyLimit` lets its body be up to 10 MB of raw
bytes. The token is never in the URL, and never logged: the log line names the upload id only.
"""
from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from dockitchen import images_store, uploads
from dockitchen.server import ratelimit

LOG = logging.getLogger("dockitchen.server.uploads")

FAILURES = 20               # refused tokens one client address may send ...
FAILURE_WINDOW_S = 600      # ... in this many seconds, before it gets 429


def _too_large() -> JSONResponse:
    return JSONResponse({"error": f"the image is larger than {images_store._mb(images_store.MAX_IMAGE_BYTES)}"}, 413)


def _refused(upload_id: str, e: uploads.UploadError) -> JSONResponse:
    LOG.info("upload %s refused (%s)", upload_id if uploads.ID_RE.fullmatch(upload_id) else "?", e.status)
    return JSONResponse({"error": str(e)}, e.status)


def mount(app: FastAPI, workspace, limiter: ratelimit.RateLimiter | None = None) -> None:
    if limiter is None:             # (an empty RateLimiter is falsy: it has a length)
        limiter = ratelimit.RateLimiter(FAILURES, FAILURE_WINDOW_S)
    app.state.upload_limiter = limiter

    @app.put(uploads.PATH + "{upload_id}")
    async def upload(request: Request, upload_id: str) -> JSONResponse:
        token = request.headers.get(uploads.TOKEN_HEADER, "")
        key = ratelimit.address_key(request.client.host if request.client and request.client.host else None)
        wait = limiter.retry_after(key)
        if wait:
            return JSONResponse({"error": f"too many refused uploads from this address: try again in {wait} seconds"},
                                429, headers={"retry-after": str(wait)})
        try:                            # before any of the body is read
            await run_in_threadpool(uploads.check, workspace, upload_id, token)
        except uploads.UploadError as e:
            if e.status == 403:
                limiter.allow(key)      # counts the refusal
            return _refused(upload_id, e)
        chunks, size = [], 0
        try:
            async for chunk in request.stream():
                size += len(chunk)
                if size > images_store.MAX_IMAGE_BYTES:
                    return _too_large()
                chunks.append(chunk)
        except ClientDisconnect:        # BodyLimit cut a body with no Content-Length past the limit
            return _too_large()
        try:
            got = await run_in_threadpool(uploads.receive, workspace, upload_id, token, b"".join(chunks))
        except uploads.UploadError as e:
            return _refused(upload_id, e)
        LOG.info("upload %s received: %s, %d bytes", upload_id, got["type"], got["bytes"])
        return JSONResponse({"upload": upload_id, "type": got["type"], "bytes": got["bytes"],
                             "next": f"call add_image with upload: {upload_id} (it is for this document and you only)"})
