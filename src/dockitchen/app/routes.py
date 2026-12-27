"""The app's routes (Step 2.5, Design calls 2 and 3): a registry the `api/` modules fill with `@route`.

    @route("GET", "/api/docs/{doc}/state")
    def doc_state(req: Request) -> dict: ...

A pattern's `{name}` is one path segment (`{path}` may hold `/`), percent-decoded, and must match `PARAMS[name]`:
a request whose segment fails its pattern gets 400 before any handler runs. A handler returns a `dict` (200, JSON),
a `(status, dict)` tuple, a `Raw` body (its content type; HTML gets the response's nonce on every `<script>`), or a
`Stream` (server-sent events); it raises `ApiError(status, message, **extra)` for `{"error": message, **extra}`.

`PAGES` are the paths that serve the shell (`index.html` with the CSRF token, the page assets and nonces). The browser
side registers itself the same way: the server injects a `<link>` for each `static/pages/*.css` and a `<script defer>`
for each `static/pages/*.js` at `<!--DK:PAGES-->`, and the canvas page injects `static/canvas/*` at its `</head>`
(`asset_tags`). Every module in `dockitchen.app.api` is imported at start (`load_api_modules`).
"""
from __future__ import annotations

import html
import importlib
import pkgutil
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import unquote

from dockitchen import mcp_tools

STATIC = Path(__file__).resolve().parent / "static"
MARKER = "<!--DK:PAGES-->"

# `template` names any template a document can start from (a pack's too: `seo:seo-post`); `new_template` names one the
# workspace is about to write (never a pack's)
PARAMS = {"doc": mcp_tools.DOC, "step": mcp_tools.STEP, "template": mcp_tools.TEMPLATE, "new_template": mcp_tools.DOC,
          "job": mcp_tools.JOB,
          "comment": mcp_tools.COMMENT, "version": mcp_tools.VERSION, "target": mcp_tools.DOC, "voice": mcp_tools.VOICE,
          "token_id": r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
          "account": r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
          "path": r"^(?!/)(?!.*\.\.)[A-Za-z0-9._/-]{1,300}$"}

PAGES = ("/", "/documents", "/templates", "/templates/{template}", "/settings", "/settings/tokens", "/settings/packs",
         "/settings/packs/browse", "/instructions",
         "/admin", "/new", "/setup", "/docs/{doc}", "/docs/{doc}/notes",
         "/docs/{doc}/steps/{step}")
LAPTOP_PAGES = ("/setup",)      # served only by a laptop-mode server (the key screen, 0.5.3); absent on every other one


@dataclass
class Request:
    method: str
    path: str
    params: dict
    query: dict
    body: dict | None
    server: Any             # the running server: root, port, static, site_url, stopping
    nonce: str = ""         # this response's CSP nonce (the server also adds it to every <script> of HTML it serves)
    range: str = ""         # the request's Range header (videos are served in parts)
    account: Any = None     # the signed-in server.models.Account; None for a call made outside a request
    session: Any = None     # the request's server.models.WebSession (its `id_hash`); None outside a request
    headers: Any = None     # the request's headers (case-insensitive `get`); None outside a request


@dataclass
class Raw:
    body: bytes
    content_type: str
    headers: dict = field(default_factory=dict)
    status: int = 200


@dataclass
class Stream:
    """A streamed body (server-sent events): the server writes each chunk as it comes, then closes."""
    chunks: Iterable[bytes]
    content_type: str = "text/event-stream; charset=utf-8"


class ApiError(Exception):
    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra

    def json(self) -> dict:
        return {"error": self.message, **self.extra}


@dataclass
class Route:
    method: str
    pattern: str
    regex: re.Pattern
    names: tuple[str, ...]
    handler: Callable[[Request], Any]
    role: str | None = None     # on a server, the role the signed-in account needs (one dependency, before the handler)
    laptop: bool = False        # mounted only by a laptop-mode server (`laptop: true`); absent on every other one


ROUTES: list[Route] = []
_SEGMENT = re.compile(r"\{([a-z_]+)\}")


def compile_pattern(pattern: str) -> tuple[re.Pattern, tuple[str, ...]]:
    if not pattern.startswith("/"):
        raise ValueError(f"a route pattern starts with /: {pattern!r}")
    names, out, pos = [], [], 0
    for m in _SEGMENT.finditer(pattern):
        name = m.group(1)
        if name not in PARAMS:
            raise ValueError(f"route {pattern}: no pattern for parameter {{{name}}} (routes.PARAMS)")
        out.append(re.escape(pattern[pos:m.start()]))
        out.append(f"(?P<{name}>.+)" if name == "path" else f"(?P<{name}>[^/]+)")
        names.append(name)
        pos = m.end()
    out.append(re.escape(pattern[pos:]))
    return re.compile("".join(out) + r"\Z"), tuple(names)


def route(method: str, pattern: str, role: str | None = None, laptop: bool = False):
    """Register the decorated function for `method` (GET, POST, ...) on `pattern`. `role` ("admin"): the server
    refuses the route, with 403 and a `denied` audit row, to any other account before the handler runs (B16 ruling
    13: the check is one dependency, `gate.require_role`, never a line inside the handler). `laptop`: only a
    laptop-mode server mounts the route; any other answers it as a path it does not have."""
    method = method.upper()

    def add(fn):
        regex, names = compile_pattern(pattern)
        for i, r in enumerate(ROUTES):
            if r.method == method and r.pattern == pattern:
                if (r.handler.__module__, r.handler.__qualname__) != (fn.__module__, fn.__qualname__):
                    raise ValueError(f"route {method} {pattern} is registered twice")
                ROUTES[i] = Route(method, pattern, regex, names, fn, role, laptop)       # the same module imported again
                return fn
        ROUTES.append(Route(method, pattern, regex, names, fn, role, laptop))
        return fn
    return add


def _params(m: re.Match, names: tuple[str, ...]) -> dict | None:
    """The match's parameters, percent-decoded; None when one fails its pattern."""
    out = {}
    for name in names:
        value = unquote(m.group(name), errors="strict") if "%" in m.group(name) else m.group(name)
        if not re.fullmatch(PARAMS[name], value):
            return None
        out[name] = value
    return out


def match(method: str, path: str) -> tuple[Callable, dict]:
    """The handler for `method` on `path` and its parameters. ApiError 400 (a parameter fails its pattern), 405 (the
    path is there for another method) or 404."""
    bad = wrong_method = False
    for r in ROUTES:
        m = r.regex.match(path)
        if not m:
            continue
        try:
            params = _params(m, r.names)
        except UnicodeDecodeError:
            params = None
        if params is None:
            bad = True
            continue
        if r.method != method and not (method == "HEAD" and r.method == "GET"):
            wrong_method = True
            continue
        return r.handler, params
    if bad:
        raise ApiError(400, "a name in the path is not valid")
    if wrong_method:
        raise ApiError(405, f"{method} is not allowed here")
    raise ApiError(404, f"nothing at {path}")


_PAGE_RES = [compile_pattern(p) for p in PAGES]


def page(path: str) -> dict | None:
    """The parameters when `path` is a page path (the shell serves it), else None. ApiError 400 when its document,
    step or template name is not valid."""
    for regex, names in _PAGE_RES:
        m = regex.match(path)
        if m:
            try:
                params = _params(m, names)
            except UnicodeDecodeError:
                params = None
            if params is None:
                raise ApiError(400, "a name in the path is not valid")
            return params
    return None


def asset_tags(sub: str, static: Path | None = None) -> str:
    """A `<link>` for each `static/<sub>/*.css` and a `<script defer>` for each `static/<sub>/*.js`, sorted by name."""
    folder = (static or STATIC) / sub
    if not folder.is_dir():
        return ""
    files = sorted(p.name for p in folder.iterdir() if p.is_file() and not p.name.startswith("."))
    tags = [f'<link rel="stylesheet" href="/static/{sub}/{html.escape(n)}">' for n in files if n.endswith(".css")]
    tags += [f'<script defer src="/static/{sub}/{html.escape(n)}"></script>' for n in files if n.endswith(".js")]
    return "\n".join(tags)


def load_api_modules() -> list[str]:
    """Import every module in `dockitchen.app.api` (each registers its routes): their names, sorted."""
    from dockitchen.app import api
    names = sorted(m.name for m in pkgutil.iter_modules(api.__path__) if not m.ispkg)
    for name in names:
        importlib.import_module(f"dockitchen.app.api.{name}")
    return names
