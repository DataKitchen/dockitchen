"""The web app on FastAPI (Step 2.6 M1, Task 16): the 2.5 app's routes and pages, served by `dockitchen serve`.

`mount_app_routes(app, cfg)` registers one FastAPI route per `routes.Route` (the `app/api/*` modules' `@route`
handlers, unchanged), a page route for each of `routes.PAGES` (the shell), and `/static`. Each route:

- requires a live session (`gate.require_session`: 401 for the API and any write, a 303 to `/signin?next=` for a page);
  every route also runs the app-wide `gate.require_csrf`, so a write carries the session's `X-DocKitchen-CSRF`;
- runs its handler on a worker thread with `bridge.current_requester` set to the signed-in account, `via="app"`;
- maps `Raw` to `Response`, `Stream` to `StreamingResponse`, `ApiError` to `JSONResponse(status, e.json())` and any
  other exception to a 500 that names only the exception's type.

The CSP, its nonce and every other security header are the middleware's (`middleware.SecurityHeaders`): this module
adds none, it only puts `request.state.csp_nonce` on the `<script>` tags of the HTML it serves. The shell carries
`<meta name="dk-csrf">` (the session's token, replacing 2.5's `dk-token`), `<meta name="dk-instance">` and
`<meta name="dk-role">` (the account's role: the header links `/admin` for an admin; the API, not the page, enforces
it). A route registered with `role=` (Task 30) also runs `gate.require_role(role)` as a route dependency, before its
handler and before its body is read.

The workspace's built site is previewed at `/preview/` (Task 33), in both modes, on this port: a signed-in
`/preview/<path>` is a 303 to the capability URL `/preview/c/<cap>/<path>` (`preview_cap`), which serves only files
inside the build folder (`preview_file`: no `..`, no absolute path, no dot-file, no symlink that leaves it), read
only, all under `middleware.PREVIEW_CSP`, a sandbox without `allow-same-origin`, so the site's own script never runs
as this origin. The capability is what lets the sandboxed page's own images, styles and scripts load: they arrive
cross-site without the session cookie (`add_preview`).

Laptop mode (`laptop: true`, 0.5.3) also serves the demo site at `/site/` (`add_site`): the build a `local-site`
publish makes in `<state dir>/site` (publishers/local_site.py), read only, for the signed-in owner, with the same
containment as the preview (`preview_file`: no listing, nothing outside the folder) and under `middleware.SITE_CSP`
(no script at all, so a page there can never use the session). A script file (`.js`, `.mjs`, `.wasm`, any script
type) is a 404 there, so the app's own `script-src 'self'` can never load one. `start` builds it once when the workspace has
`site/`. Off laptop `/site/` is a 404.

The files of `static/` need a session too (they are served by `StaticFiles` behind `_Static`; a dot-file or a name
outside `routes.PARAMS["path"]` is a 404, as in 2.5). The app's state is process-wide (`bridge` root, the event
queue, the watcher): one instance per process, which is what `dockitchen serve` is.
"""
from __future__ import annotations

import html
import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, quote

from fastapi import Depends, FastAPI, Request as HttpRequest
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect
from starlette.staticfiles import StaticFiles

from dockitchen.app import applink, bridge, routes, site, watch
from dockitchen.app.routes import ApiError, Raw, Request, Stream
from dockitchen.identity import Requester, normalize
from dockitchen.server import gate, preview_cap, sessions
from dockitchen.server.config import ServerConfig

LOG = logging.getLogger("dockitchen.server.web")

SAFE = ("GET", "HEAD")
PREVIEW = "/preview"
PREVIEW_CAP = PREVIEW + "/c"        # + "/<cap>/<path>": what the preview's pages and subresources are served from
SITE = "/site"                      # laptop mode's demo site (`add_site`)
# Root-relative URLs in a preview page (`href="/answers/x/"`, never `//host/...`): the site is built to be served at
# `/`, so the preview prefixes them with `/preview/c/<cap>` to keep the reader, and the page's own images, styles and
# scripts, inside it. Attributes, srcset candidates, and CSS url() in a style attribute, an inline <style> or a .css file.
_ROOT_LINK = re.compile(r"""(\s(?:href|src|action|formaction|poster)\s*=\s*["']?)/(?![/\\])""", re.I)
_SRCSET = re.compile(r"""(\ssrcset\s*=\s*)(["'])(.*?)\2""", re.I | re.S)
_SRCSET_URL = re.compile(r"""(^|,)(\s*)/(?![/\\])""")
_CSS_URL = re.compile(r"""(url\(\s*["']?)/(?![/\\])""", re.I)
_STYLE_BLOCK = re.compile(r"""(<style\b[^>]*>)(.*?)(</style\s*>)""", re.I | re.S)
_STYLE_ATTR = re.compile(r"""(\sstyle\s*=\s*)("[^"]*"|'[^']*')""", re.I)


def rewrite_css(text: str, prefix: str) -> str:
    """`url(/x)` in CSS, as `url(<prefix>/x)`."""
    return _CSS_URL.sub(lambda m: m.group(1) + prefix + "/", text)


def rewrite_html(text: str, prefix: str) -> str:
    """A preview page's root-relative URLs, with `prefix` (`/preview/c/<cap>`) in front (see `_ROOT_LINK`)."""
    text = _ROOT_LINK.sub(lambda m: m.group(1) + prefix + "/", text)
    text = _SRCSET.sub(lambda m: m.group(1) + m.group(2) + _SRCSET_URL.sub(
        lambda u: u.group(1) + u.group(2) + prefix + "/", m.group(3)) + m.group(2), text)
    text = _STYLE_BLOCK.sub(lambda m: m.group(1) + rewrite_css(m.group(2), prefix) + m.group(3), text)
    return _STYLE_ATTR.sub(lambda m: m.group(1) + rewrite_css(m.group(2), prefix), text)
_TOKEN_META = re.compile(r'<meta\s+name="dk-token"[^>]*>', re.I)
_SCRIPT = re.compile(r"<script\b([^>]*)>", re.I)
_NONCE_ATTR = re.compile(r"""\snonce\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.I)
FALLBACK_SHELL = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="dk-token"><title>DocKitchen</title>
<!--DK:PAGES--></head><body><main id="main"><p>DocKitchen's pages are not installed.</p></main></body></html>
"""


def add_nonce(text: str, nonce: str) -> str:
    """Every `<script ...>` tag with `nonce="<nonce>"` (a nonce it had is replaced)."""
    def one(m: re.Match) -> str:
        attrs = _NONCE_ATTR.sub("", m.group(1))
        slash = attrs.endswith("/")
        attrs = attrs[:-1] if slash else attrs
        return f'<script{attrs} nonce="{nonce}"' + ("/>" if slash else ">")
    return _SCRIPT.sub(one, text)


@dataclass
class Web:
    """What a handler's `req.server` is: this instance's workspace, its static folder, the stop flag the event stream
    watches and the site preview (a build of `site/` in `site_out`, served at `/preview/`)."""
    cfg: ServerConfig
    root: Path
    static: Path
    with_site: bool
    stopping: threading.Event = field(default_factory=threading.Event)
    site_root: Path | None = None
    site_out: Path | None = None
    previous: dict | None = None        # the app.json this server's own replaced
    executor: object = None             # this app's `Executor` while it runs (set in `start`, None after `stop`)
    sessionmaker: object | None = None
    keys: object = None                 # the instance's `statedir.Keys` (the TOTP routes seal and sign with them)
    backoff: object = None              # the app's `ratelimit.Backoff` (wrong TOTP codes count against it)
    demo_site: Path | None = None       # laptop mode: the folder served at `/site/` (`<state dir>/site`)
    app: object = None                  # the FastAPI app (laptop.apply_choice gives its state a new model setting)

    @property
    def port(self) -> int:
        return self.cfg.port

    @property
    def site_url(self) -> str | None:
        """Where the site preview is, on this server's own origin, or None when there is none."""
        return PREVIEW + "/" if self.site_out is not None else None


def requester_for(account) -> Requester:
    """The `Requester` of the signed-in account for a job or a command it starts (`via="app"`): `account` is its unique
    user id (budgets key on it), `user_id` the short normalized form. ApiError 403 when the id normalizes to nothing
    or a field cannot be one: fail closed, never a shared fallback identity."""
    short = normalize(account.user_id)
    if not short:
        LOG.warning("account %r cannot work here: its id has no letter or digit", account.user_id)
        raise ApiError(403, "this account cannot work here: its user id has no letter or digit; ask an admin to fix it")
    try:
        return Requester(user_id=short, name=account.name or account.user_id, email=account.email, via="app",
                         account=account.user_id, voice=getattr(account, "voice", None) or "")
    except ValueError as e:
        LOG.warning("account %s cannot work here: %s", account.user_id, e)
        raise ApiError(403, "this account cannot work here: ask an admin to fix its name or email") from None


def _query(request: HttpRequest) -> dict:
    return {k: v[0] for k, v in parse_qs(request.url.query, keep_blank_values=True).items()}


async def _body(request: HttpRequest) -> dict | None:
    if request.method in SAFE:
        return None
    try:
        raw = await request.body()
    except ClientDisconnect:        # BodyLimit stopped a body past its limit that came without a Content-Length
        raise ApiError(413, "the request body is too large") from None
    if not raw.strip():
        return None
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ApiError(400, "the body is not JSON") from None
    if not isinstance(body, dict):
        raise ApiError(400, "the body must be a JSON object")
    return body


def _params(request: HttpRequest, names: tuple[str, ...]) -> dict:
    """The path's parameters, each checked against `routes.PARAMS` before any handler runs: 400 when one fails."""
    out = {}
    for name in names:
        value = request.path_params.get(name)
        if not isinstance(value, str) or not re.fullmatch(routes.PARAMS[name], value):
            raise ApiError(400, "a name in the path is not valid")
        out[name] = value
    return out


def _chunks(chunks):
    """The stream's chunks one at a time on a worker thread, so a quiet stream holds no event loop; closed when the
    client goes away. A generator cannot be closed while a thread runs it ("generator already executing"): when the
    reader is cancelled while a worker thread makes the next chunk, the close waits for that chunk on a thread of its
    own, so the generator's `finally` (`events.stream` unsubscribes there) always runs."""
    it = iter(chunks)
    end = object()
    busy = threading.Lock()         # held while a thread is inside the generator

    def step():
        with busy:
            return next(it, end)

    def close_after_pending():
        with busy:
            close()

    close = getattr(it, "close", None)

    async def body():
        try:
            while True:
                chunk = await run_in_threadpool(step)
                if chunk is end:
                    return
                yield chunk
        finally:
            if close is not None:
                if busy.acquire(blocking=False):
                    try:
                        close()
                    finally:
                        busy.release()
                else:               # cancelled mid-chunk: close once the worker thread lets go
                    threading.Thread(target=close_after_pending, name="dockitchen-stream-close", daemon=True).start()
    return body()


def _response(out, request: HttpRequest) -> Response:
    nonce = request.state.csp_nonce
    if isinstance(out, Stream):
        if request.method == "HEAD":
            return Response(media_type=None, headers={"content-type": out.content_type})
        return StreamingResponse(_chunks(out.chunks), media_type=out.content_type,
                                 headers={"X-Accel-Buffering": "no"})
    if isinstance(out, Raw):
        body = out.body
        if out.content_type.startswith("text/html"):
            body = add_nonce(body.decode("utf-8"), nonce).encode("utf-8")
        return Response(body, status_code=out.status, headers={**out.headers, "content-type": out.content_type})
    if isinstance(out, tuple):
        status, obj = out
        return JSONResponse(obj, status)
    if isinstance(out, dict):
        return JSONResponse(out)
    raise TypeError(f"a handler returned {type(out).__name__}")


def _call(handler, req: Request, requester: Requester):
    bridge.current_requester.set(requester)      # on the worker thread: its own copy of the context
    bridge.current_server.set(req.server)
    return handler(req)


def _fastapi_path(pattern: str) -> str:
    return pattern.replace("{path}", "{path:path}")


def _methods(method: str) -> list[str]:
    return ["GET", "HEAD"] if method == "GET" else [method]


def add_route(app: FastAPI, r: routes.Route) -> None:
    """The FastAPI route of one `routes.Route`."""
    async def endpoint(request: HttpRequest, ws=Depends(gate.require_session)) -> Response:
        web: Web = request.app.state.web
        try:
            params = _params(request, r.names)
            body = await _body(request)
            requester = requester_for(ws.account)
            req = Request(request.method, request.url.path, params, _query(request), body, web,
                          request.state.csp_nonce, request.headers.get("range", ""), ws.account, ws,
                          request.headers)
            return _response(await run_in_threadpool(_call, r.handler, req, requester), request)
        except ApiError as e:
            return JSONResponse(e.json(), e.status)
        except Exception as e:  # noqa: BLE001 - a handler's bug is a 500 that names the type, never a dropped connection
            LOG.exception("%s %s failed", request.method, request.url.path)
            return JSONResponse({"error": f"internal error: {type(e).__name__}"}, 500)

    deps = [Depends(gate.require_role(r.role, route=f"{r.method} {r.pattern}"))] if r.role else None
    app.add_api_route(_fastapi_path(r.pattern), endpoint, methods=_methods(r.method), include_in_schema=False,
                      name=f"app:{r.method} {r.pattern}", dependencies=deps)


def shell(web: Web, csrf: str, instance: str, role: str = "user", user: str = "") -> str:
    """The page shell: `index.html` with the assets of `static/pages/` after `<!--DK:PAGES-->`, the session's CSRF
    token, the instance's name and the account's role as `<meta>` tags, and `dk-laptop` on a laptop-mode server, else
    `dk-user`, the signed-in person's name for the top bar's Sign out (0.6.2; in the shell, so the bar never shifts)."""
    f = web.static / "index.html"
    text = f.read_text(encoding="utf-8") if f.is_file() else FALLBACK_SHELL
    tags = routes.asset_tags("pages", web.static)
    text = text.replace(routes.MARKER, routes.MARKER + ("\n" + tags if tags else ""), 1)
    metas = (f'<meta name="dk-csrf" content="{html.escape(csrf, quote=True)}">\n'
             f'<meta name="dk-instance" content="{html.escape(instance, quote=True)}">\n'
             f'<meta name="dk-role" content="{html.escape(role, quote=True)}">')
    if getattr(web.cfg, "laptop", False):       # 0.5.3: the app checks for the key screen before its first page
        metas += '\n<meta name="dk-laptop" content="1">'
    elif user:
        metas += f'\n<meta name="dk-user" content="{html.escape(user, quote=True)}">'
    if _TOKEN_META.search(text):
        return _TOKEN_META.sub(lambda _m: metas, text, count=1)
    return text.replace("</head>", metas + "\n</head>", 1)


def add_page(app: FastAPI, pattern: str) -> None:
    regex, names = routes.compile_pattern(pattern)

    async def page(request: HttpRequest, ws=Depends(gate.require_session)) -> Response:
        web: Web = request.app.state.web
        try:
            _params(request, names)
        except ApiError as e:
            return JSONResponse(e.json(), e.status)
        key = request.app.state.keys.session
        csrf = sessions.csrf_for(request.cookies.get(web.cfg.session_cookie), key) or ""
        text = add_nonce(shell(web, csrf, web.cfg.instance, ws.account.role,
                                   ws.account.name or ws.account.username or ws.account.email or ""), request.state.csp_nonce)
        return Response(text, media_type="text/html", headers={"Cache-Control": "no-store"})

    app.add_api_route(_fastapi_path(pattern), page, methods=["GET", "HEAD"], include_in_schema=False,
                      name=f"page:{pattern}")


class _Files(StaticFiles):
    """`StaticFiles` with 2.5's rules: only names `routes.PARAMS["path"]` allows, never a dot-file, never cached
    without revalidation."""

    async def get_response(self, path: str, scope):
        # Starlette hands over the path in the OS's form (os.path.normpath): `pages\admin.css` on Windows. The rules
        # are about the URL's path, so check it with forward slashes, or every file in a subfolder is a 404 there.
        url_path = path.replace(os.sep, "/")
        if not re.fullmatch(routes.PARAMS["path"], url_path) or any(p.startswith(".") for p in url_path.split("/")):
            raise HTTPException(404, "no such file")
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


class _Static:
    """The static files, behind a session: 401 JSON without one."""

    def __init__(self, directory: Path) -> None:
        self.files = _Files(directory=directory)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http" and gate.current_session(HttpRequest(scope, receive)) is None:
            await JSONResponse({"error": "sign in first"}, 401)(scope, receive, send)
            return
        await self.files(scope, receive, send)


def preview_file(out: Path, rel: str) -> tuple[Path, bool] | None:
    """The file `/preview/<rel>` names inside the build folder `out`, and whether `rel` named a folder (its
    `index.html` is served); None when there is no such file or `rel` could reach outside `out`: an absolute path, a
    `.` or `..` segment, an empty segment, a dot-file, a backslash or NUL, or a symlink whose target leaves `out`."""
    if "\x00" in rel or "\\" in rel or rel.startswith("/"):
        return None
    parts = rel[:-1].split("/") if rel.endswith("/") else rel.split("/")
    if rel and any(not p or p.startswith(".") for p in parts):
        return None
    try:
        base = Path(out).resolve(strict=True)
        target = (base / rel).resolve()
    except (OSError, RuntimeError):         # a symlink loop
        return None
    if not target.is_relative_to(base):
        return None
    folder = target.is_dir()
    if folder:
        target = (target / "index.html").resolve()
        if not target.is_relative_to(base):
            return None
    return (target, folder) if target.is_file() else None


def _account_active(sessionmaker, account_id) -> bool:
    from dockitchen.server.models import Account
    with sessionmaker() as d:
        account = d.get(Account, account_id)
        return account is not None and account.state == "active"


def add_preview(app: FastAPI) -> None:
    """The site preview (Task 33; capability URLs since fix round 1, see `preview_cap`).

    - `GET|HEAD /preview/{path}` needs a session (a page without one is a 303 to `/signin`). For a file of the build it
      answers a 303 to `/preview/c/<cap>/{path}` (the query kept; a folder named without its slash gets it); anything
      else is a 404.
    - `GET|HEAD /preview/c/{cap}/{path}` needs no session, only a capability that verifies (this instance, not
      expired) for an account that is still active; any other cap is a 303 back to `/preview/{path}`, never content.
      A folder serves its `index.html` (a 307 adds a missing slash), HTML and CSS get their root-relative URLs prefixed
      (`rewrite_html`, `rewrite_css`), anything else goes out as it is. Nothing here takes a write: other methods are
      405 (and the gate refuses them cross-site).
    """
    def missing() -> Response:
        return JSONResponse({"error": "no such page in the site preview"}, 404)

    def redirect(url: str, status: int, query: str = "") -> Response:
        return RedirectResponse(url + (f"?{query}" if query else ""), status, headers={"Cache-Control": "no-store"})

    async def find(request: HttpRequest, path: str):
        out = request.app.state.web.site_out
        return await run_in_threadpool(_site_file, out, path) if out is not None else None

    async def preview(request: HttpRequest, path: str = "", ws=Depends(gate.require_session)) -> Response:
        found = await find(request, path)
        if found is None:
            return missing()
        slash = "/" if found[1] and path and not path.endswith("/") else ""
        cap = preview_cap.issue(request.app.state.keys.token, request.app.state.cfg.instance, ws.account.id)
        return redirect(f"{PREVIEW_CAP}/{cap}/{quote(path)}{slash}", 303, request.url.query)

    async def capable(request: HttpRequest, cap: str) -> bool:
        account = preview_cap.verify(request.app.state.keys.token, request.app.state.cfg.instance, cap)
        return account is not None and await run_in_threadpool(_account_active, request.app.state.sessionmaker,
                                                               account)

    async def by_cap(request: HttpRequest, cap: str, path: str = "") -> Response:
        if not await capable(request, cap):
            return redirect(f"{PREVIEW}/{quote(path)}", 303, request.url.query)
        found = await find(request, path)
        if found is None:
            return missing()
        target, folder = found
        prefix = f"{PREVIEW_CAP}/{cap}"
        if folder and path and not path.endswith("/"):
            return redirect(f"{prefix}/{quote(path)}/", 307, request.url.query)
        headers = {"Cache-Control": "private, no-cache"}
        suffix = target.suffix.lower()
        if suffix in (".html", ".htm", ".css"):
            try:
                text = await run_in_threadpool(target.read_text, encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                text = None
            if text is not None and suffix == ".css":
                return Response(rewrite_css(text, prefix), media_type="text/css; charset=utf-8", headers=headers)
            if text is not None:
                return Response(rewrite_html(text, prefix), media_type="text/html; charset=utf-8", headers=headers)
        return FileResponse(target, headers=headers)

    async def cap_bare(request: HttpRequest, cap: str) -> Response:
        if not await capable(request, cap):
            return redirect(PREVIEW + "/", 303)
        return redirect(f"{PREVIEW_CAP}/{cap}/", 307)

    async def bare(request: HttpRequest, ws=Depends(gate.require_session)) -> Response:
        return redirect(PREVIEW + "/", 307)

    opts = {"methods": ["GET", "HEAD"], "include_in_schema": False}
    app.add_api_route(PREVIEW_CAP + "/{cap}/{path:path}", by_cap, name="preview:cap", **opts)
    app.add_api_route(PREVIEW_CAP + "/{cap}", cap_bare, name="preview:cap-bare", **opts)
    app.add_api_route(PREVIEW + "/{path:path}", preview, name="preview", **opts)
    app.add_api_route(PREVIEW, bare, name="preview:bare", **opts)


def _site_file(out: Path, rel: str):
    """`preview_file` for the demo site (`/site/`) and the site preview (`/preview/`). A rebuild swaps the new site in
    with two renames (`local_site.swap_in`), so the folder can be missing, or replaced, during a look: "no such page"
    counts only when the same folder was there before and after it; otherwise look again (a few times)."""
    import time

    def ident():
        try:
            st = os.stat(out)
        except OSError:
            return None
        return (st.st_dev, st.st_ino, st.st_mtime_ns)

    from dockitchen.publishers.local_site import swapping
    for _ in range(50):
        before = ident()
        found = preview_file(out, rel)
        if found is not None or (before is not None and ident() == before):
            return found
        # no site at all, and no build swapping one in: no wait. The folder is looked for once more after `swapping`:
        # a swap that ended between the first look and `swapping` (the old folder already removed) left a site there
        # that the first look missed, and that was a "no such page" for a page that was there (0.7.3)
        if before is None and not swapping(out) and ident() is None:
            return None
        time.sleep(0.005)
    return None


_SCRIPT_SUFFIXES = {".js", ".mjs", ".cjs", ".jsx", ".ts", ".wasm", ".vbs", ".es"}


def _scriptable(target: Path) -> bool:
    """Would a browser take this file as a script (or WebAssembly)? Its suffix, or the type it would be served as."""
    import mimetypes
    if target.suffix.lower() in _SCRIPT_SUFFIXES:
        return True
    kind = (mimetypes.guess_type(target.name)[0] or "").lower()
    return "javascript" in kind or "ecmascript" in kind or kind in ("application/wasm", "text/jscript",
                                                                   "text/vbscript")


def add_site(app: FastAPI) -> None:
    """Laptop mode's demo site (0.5.3): `GET|HEAD /site/{path}` serves the file `path` names inside `web.demo_site`
    (`preview_file`'s rules: a folder serves its `index.html`, a 307 adds a missing slash, never a listing, nothing
    outside the folder) to a signed-in session (a page without one is a 303 to `/signin`). HTML and CSS get their
    root-relative URLs prefixed with `/site`, since the site is built to be served at `/`. Other methods are 405;
    `/site` is a 307 to `/site/`."""
    def missing() -> Response:
        return JSONResponse({"error": "no such page on your site"}, 404)

    async def page(request: HttpRequest, path: str = "", ws=Depends(gate.require_session)) -> Response:
        out = request.app.state.web.demo_site
        found = await run_in_threadpool(_site_file, out, path) if out is not None else None
        if found is None:
            return missing()
        target, folder = found
        if _scriptable(target):      # never anything the app's `script-src 'self'` could load as a script
            return missing()
        if folder and path and not path.endswith("/"):
            query = request.url.query
            return RedirectResponse(f"{SITE}/{quote(path)}/" + (f"?{query}" if query else ""), 307,
                                    headers={"Cache-Control": "no-store"})
        headers = {"Cache-Control": "private, no-cache"}
        suffix = target.suffix.lower()
        if suffix in (".html", ".htm", ".css"):
            try:
                text = await run_in_threadpool(target.read_text, encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                text = None
            if text is not None and suffix == ".css":
                return Response(rewrite_css(text, SITE), media_type="text/css; charset=utf-8", headers=headers)
            if text is not None:
                return Response(rewrite_html(text, SITE), media_type="text/html; charset=utf-8", headers=headers)
        return FileResponse(target, headers=headers)

    async def bare(request: HttpRequest, ws=Depends(gate.require_session)) -> Response:
        return RedirectResponse(SITE + "/", 307, headers={"Cache-Control": "no-store"})

    opts = {"methods": ["GET", "HEAD"], "include_in_schema": False}
    app.add_api_route(SITE + "/{path:path}", page, name="site", **opts)
    app.add_api_route(SITE, bare, name="site:bare", **opts)


def build_demo_site(web: Web) -> bool:
    """Laptop mode: build the workspace's `site/` into `web.demo_site` once (a `local-site` publish builds it again).
    False, with one log line, when there is no `site/` or it did not build."""
    from dockitchen import site_cli
    from dockitchen.publishers.local_site import rebuild_site
    src = web.root / site.SITE
    if web.demo_site is None or not src.is_dir():
        return False
    try:
        rebuild_site(src, web.demo_site)        # locked and swapped in, as a publish's rebuild is
    except (site_cli.SiteError, OSError, ValueError) as e:
        LOG.warning("your site did not build: %s", e)
        return False
    return True


def mount_app_routes(app: FastAPI, cfg: ServerConfig) -> None:
    """Add the web app's API routes, pages and `/static` to `app` (`app.state.web`). Call it before the MCP fallback
    is set; `start` and `stop` run in the app's lifespan."""
    routes.load_api_modules()
    static = routes.STATIC
    web = Web(cfg=cfg, root=Path(cfg.workspace).resolve(), static=static, with_site=True)
    web.keys = getattr(app.state, "keys", None)
    web.backoff = getattr(app.state, "backoff", None)
    web.app = app
    app.state.web = web
    bridge.set_root(web.root)
    for r in list(routes.ROUTES):
        if r.laptop and not cfg.laptop:     # as in 0.5.2: a server that is not a laptop's has no such path
            continue
        add_route(app, r)
    for pattern in routes.PAGES:
        if pattern in routes.LAPTOP_PAGES and not cfg.laptop:
            continue
        add_page(app, pattern)
    add_preview(app)
    if cfg.laptop:
        web.demo_site = Path(cfg.state_dir) / "site"
        add_site(app)
    app.mount("/static", _Static(static), name="static")


def start(app: FastAPI) -> None:
    """The lifespan's start: the site preview (when the workspace has `site/`, in both modes) and the folder
    watcher."""
    from dockitchen import workspace
    web: Web = app.state.web
    web.stopping.clear()
    web.executor = app.state.executor       # B2: this app's jobs go through its own executor (never a process-wide one)
    web.sessionmaker = app.state.sessionmaker
    os.environ[workspace.ENV] = str(web.root)       # in-process reads and every child command use this workspace
    if web.with_site and (web.root / site.SITE).is_dir():
        web.site_root = site.make_root()
        out = web.site_root / "site"
        if site.build(web.root, out):
            web.site_out = out
            site.preview(out)
    if web.demo_site is not None:   # laptop mode: `/site/` shows the site from the start
        build_demo_site(web)
    if web.cfg.single_user:         # `dockitchen add` and friends print a link to the running app (app.json)
        web.previous = applink.live_record(web.root)
        applink.write(web.root, web)
    watch.start(web.stopping)


def stop(app: FastAPI) -> None:
    web: Web = app.state.web
    web.stopping.set()
    web.executor = None                     # a handler still running gets 503 from the bridge, not a bare jobs.start
    if web.cfg.single_user:
        applink.remove(web.root, web, web.previous)
    if web.site_root is not None:
        site.stop(web.site_out, web.site_root)
        web.site_out = web.site_root = None
