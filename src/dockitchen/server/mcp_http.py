# Ported from dataops-testgen testgen/mcp/server.py (Apache-2.0, DataKitchen, Inc.)
"""The MCP over streamable HTTP at `/mcp`: `build(cfg, verifier, executor)` gives the Starlette app (mounted at ""
after every web route, as the original server's app factory mounts its own) and its `StreamableHTTPSessionManager`
(run by the FastAPI lifespan).

The tools are `mcp_tools`, served by the SDK's low-level `Server` (their JSON schemas are hand-written and
`mcp_tools.check` enforces them, so FastMCP's signature-built schemas do not fit). Around it, the pieces
`FastMCP.streamable_http_app()` assembles at mcp 1.30.0:

- `AuthenticationMiddleware` with a `BearerAuthBackend` on `AccessVerifier` (the token's audience is checked again
  against this instance's `/mcp` URL), then `AuthContextMiddleware`;
- `RequireAuthMiddleware` on `/mcp`: no valid token is a 401 whose `WWW-Authenticate` names the protected-resource
  metadata Task 18 serves (RFC 9728), which is what makes Claude Code offer its sign-in link. A live token whose
  account is pending or disabled is a 403 (signing in again cannot help);
- `TransportSecuritySettings` allowing only this instance's Host and Origin values (`gate.allowed_hosts`,
  `gate.allowed_origins`).

Failed bearer attempts are limited per client address (`BEARER_FAILURES` in `BEARER_WINDOW_S`, then 429). Every call
is authenticated; the account (role included) is read from the database on every request, never from the token or
the client. A tool runs on a worker thread as that account (`Requester`, via "mcp"); a job tool goes to the server's
executor (`submit`), and its busy or over-budget answer comes back as a normal tool result. On a team server an admin
also gets the four `admin_*` tools (`mcp_admin`, Task 31); anyone else neither sees them nor may call one (refused,
audited as `denied`). A single-user server, with its one account, has none. Every result names the instance. Every result also carries
`tool_set` (`tool_set()`), the fingerprint the instructions were sent with, and `workspace` lists the caller's tools:
a client that kept its tool list across an upgrade's restart (which answers the old session id 404) can tell. Long-lived SSE streams carry a keep-alive comment every `SSE_KEEPALIVE_S` seconds, so a proxy does not
close an idle stream. Tokens never reach a log.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import threading
from importlib import resources

import anyio

import mcp.types as types
from mcp.server.auth.middleware.auth_context import AuthContextMiddleware
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser, BearerAuthBackend, RequireAuthMiddleware
from mcp.server.auth.routes import build_resource_metadata_url
from mcp.server.fastmcp.server import StreamableHTTPASGIApp
from mcp.server import streamable_http
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import McpError
from pydantic import AnyHttpUrl
from sse_starlette.sse import EventSourceResponse
from starlette.applications import Starlette
from starlette.authentication import AuthenticationError
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.routing import Route

from dockitchen import __version__, mcp_tools
from dockitchen.identity import Requester, normalize
from dockitchen.server import gate, mcp_admin, middleware, publish, ratelimit, workers
from dockitchen.server.busy import BudgetExceeded, Busy
from dockitchen.server.config import ServerConfig, resolved_backend
from dockitchen.server.mcp_errors import MCPPermissionDenied, MCPUserError, mcp_error_handler
from dockitchen.server.verifier import AccessVerifier, AccountInactive, CallingAccount, current_account

LOG = logging.getLogger("dockitchen.server.mcp")
# sse-starlette logs every chunk it sends at DEBUG, which is tool output: never let that reach the server's log.
logging.getLogger("sse_starlette").setLevel(logging.INFO)

MCP_PATH = "/mcp"
SSE_KEEPALIVE_S = 30
BEARER_FAILURES = 30
BEARER_WINDOW_S = 60
ADMIN_PREFIX = "admin_"

TOOL_NOTES = (
    "Tools that make steps (draft, run_step, review, apply_points, make_image; branch, loop and replay with yes: "
    "true) queue a background job and return its id at once: call job_status until it says done or failed, then "
    "job_result for the step it made. A document busy with another job answers busy (who, since when): wait and try "
    "again. branch, loop and replay with yes: false only show the plan and its model calls: show it and ask before "
    "running it. Arguments are data: names must match their patterns, and free text (instructions, review points, "
    "comment bodies) is passed through files. A write on a document names its version (`version`: the document's "
    "`main` step from status, or from the last result): when the document has moved on it is refused, changing "
    "nothing, with \"read it again\". `edit` is checked per paragraph: `version` is the step you read the paragraph "
    "at, and only a paragraph that changed since answers {conflict: true, ...}; `edit_many` does the same for several "
    "paragraphs in one step and one job. Every result about a document "
    "carries its current `version`.")


def tool_set() -> str:
    """The fingerprint of the tools every caller is offered (`tools/list` without the admin tools): 12 hex digits of
    a hash over each tool's name and input schema. A tool's own description is left out, but its arguments'
    descriptions are part of its input schema and so count. It changes only when a tool is added, removed, takes other
    arguments or describes them differently, which takes a new release and so a restart."""
    shapes = sorted([t["name"], t["inputSchema"]] for t in mcp_tools.listing(versioned=True)
                    if not t["name"].startswith(ADMIN_PREFIX))
    return hashlib.sha256(json.dumps(shapes, sort_keys=True).encode()).hexdigest()[:12]


RECONNECT = ("reconnect the server (Claude Code: /mcp, pick it, Reconnect; or restart Claude Code; another client: "
             "restart it or its MCP connection)")


def skill_text(cfg: ServerConfig, tools: str | None = None) -> str:
    """The MCP instructions: the `dockitchen` skill (`SKILL.md`) as installed with this server's version, its front
    matter dropped, after a header naming the instance, the version, the tool set (`tool_set()`, or `tools`) and how
    the tools work."""
    tools = tools or tool_set()
    text = resources.files("dockitchen").joinpath("data/agents/SKILL.md").read_text(encoding="utf-8")
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            text = text[end + 4:].lstrip("\n")
    head = (f"DocKitchen server, instance {cfg.instance!r}, version {__version__}: every tool works in this "
            f"instance's workspace and every result names the instance ({cfg.instance}). This session's tool set is "
            f"{tools}: every result carries `tool_set`, and one that is not {tools} means the server was upgraded "
            f"after your client loaded its tools and these instructions, so tools may be missing or out of date: tell "
            f"the user to {RECONNECT}, then go on. {TOOL_NOTES}")
    return f"{head}\n\n{text}"


class _Limited(AuthenticationError):
    def __init__(self, wait: int):
        super().__init__("too many failed bearer attempts")
        self.wait = wait


class _Backend(BearerAuthBackend):
    """The SDK's bearer backend, with failed attempts limited per client address. A request with no bearer at all is
    not a failed attempt (it is how a client discovers the sign-in)."""

    def __init__(self, verifier, *, resource_server_url, limiter: ratelimit.RateLimiter):
        super().__init__(verifier, resource_server_url=resource_server_url)
        self.limiter = limiter

    async def authenticate(self, conn: HTTPConnection):
        header = conn.headers.get("authorization")
        if not header or not header.lower().startswith("bearer "):
            return None
        key = ratelimit.address_key(conn.client.host if conn.client else None)
        wait = self.limiter.retry_after(key)
        if wait:
            raise _Limited(wait)
        result = await super().authenticate(conn)
        if result is None and not self.limiter.allow(key):
            raise _Limited(self.limiter.retry_after(key) or 1)
        return result


_keepalive: contextvars.ContextVar[float] = contextvars.ContextVar("dk_mcp_keepalive", default=SSE_KEEPALIVE_S)
_stopping: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar("dk_mcp_stopping", default=None)
STOP_POLL_S = 0.1       # how often an open stream checks its app's stopping event


class _KeepAliveResponse(EventSourceResponse):
    """The SDK's SSE response with the keep-alive interval of the instance serving this request (`_keepalive`, set by
    `_PerApp`), so two apps in one process keep their own. It also ends, with a clean end of stream, once its app's
    stop begins (`_stopping`, which serve's signal handler sets) (0.7.2): uvicorn's graceful shutdown waits for every
    open connection, and an MCP client keeps its session's GET stream open for good. sse-starlette ends its streams on
    uvicorn's exit too, but only by patching uvicorn and reading its signal handler; this does not depend on that."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("ping", _keepalive.get())
        super().__init__(*args, **kwargs)
        self._dk_stopping = _stopping.get()

    async def _listen_for_exit_signal_with_grace(self) -> None:
        """sse-starlette's wait for the server's exit (its return ends the stream cleanly), or this app's stop."""
        stopping = self._dk_stopping
        if stopping is None:
            await super()._listen_for_exit_signal_with_grace()
            return
        library = super()._listen_for_exit_signal_with_grace
        async with anyio.create_task_group() as tg:
            async def server_exit() -> None:
                await library()
                tg.cancel_scope.cancel()
            tg.start_soon(server_exit)
            while not stopping.is_set():
                await anyio.sleep(STOP_POLL_S)
            tg.cancel_scope.cancel()


streamable_http.EventSourceResponse = _KeepAliveResponse     # the name the SDK's transport builds its streams with


class _PerApp:
    """Set this instance's keep-alive interval and stopping event for the request, then hand it on."""

    def __init__(self, app, keepalive_s: float, stopping: threading.Event | None = None) -> None:
        self.app = app
        self.keepalive_s = keepalive_s
        self.stopping = stopping

    async def __call__(self, scope, receive, send) -> None:
        token = _keepalive.set(self.keepalive_s)
        stop_token = _stopping.set(self.stopping)
        try:
            await self.app(scope, receive, send)
        finally:
            _stopping.reset(stop_token)
            _keepalive.reset(token)


class McpOnly:
    """The FastAPI router's fallback: `/mcp` (and below, which the MCP app redirects or refuses) goes to the MCP app;
    every other unknown path is the app's own 404, without touching the MCP's bearer check or its failure limit."""

    def __init__(self, mcp_app, not_found) -> None:
        self.mcp_app = mcp_app
        self.not_found = not_found

    async def __call__(self, scope, receive, send) -> None:
        path = scope.get("path", "")
        if scope["type"] == "http" and (path == MCP_PATH or path.startswith(MCP_PATH + "/")):
            await self.mcp_app(scope, receive, send)
        else:
            await self.not_found(scope, receive, send)


class _JsonRpcGate:
    """In front of the SDK's transport, for a POST: a body that is not UTF-8 JSON is a parse error (-32700) and a
    JSON array (a batch, which this protocol version does not have) an invalid request (-32600), each with `id` null
    and status 400, before the SDK sees it (it would answer a bad byte with 500 and a non-standard id). Anything else
    goes on with its body replayed. The body is already bounded by `middleware.BodyLimit`."""

    def __init__(self, app) -> None:
        self.app = app

    @staticmethod
    async def _fail(send, code: int, message: str) -> None:
        body = json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": code, "message": message}}).encode()
        await send({"type": "http.response.start", "status": 400,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope.get("method") != "POST":
            await self.app(scope, receive, send)
            return
        chunks = []
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunks.append(message.get("body", b""))
            if not message.get("more_body"):
                break
        body = b"".join(chunks)
        try:
            parsed = json.loads(body.decode("utf-8"))
        except UnicodeDecodeError:
            await self._fail(send, types.PARSE_ERROR, "parse error: the body is not UTF-8")
            return
        except ValueError:
            await self._fail(send, types.PARSE_ERROR, "parse error: the body must hold one JSON object")
            return
        if isinstance(parsed, list):
            await self._fail(send, types.INVALID_REQUEST, "batches are not supported: send one JSON object per request")
            return
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


def _on_auth_error(_conn: HTTPConnection, exc: Exception) -> JSONResponse:
    if isinstance(exc, _Limited):
        return JSONResponse({"error": "too many failed sign-in attempts: try again later"}, 429,
                            headers={"retry-after": str(exc.wait)})
    if isinstance(exc, AccountInactive):
        return JSONResponse({"error": "account not active"}, 403)
    return JSONResponse({"error": "invalid token"}, 401)


def requester_for(who: CallingAccount | None, agent: str = "") -> Requester:
    """The `Requester` a job of `who` runs as: `account` is the account's unique user id (budgets and job rows key
    on it), `user_id` its short normalized form (step ids, DOCKITCHEN_USER), and name and email the git author and
    Requested-by trailer. Raises MCPUserError when there is no account, its id normalizes to nothing, or a field
    cannot be one (fail closed; never a shared fallback id)."""
    if who is None:
        raise MCPUserError("this call has no signed-in account")
    short = normalize(who.user_id)
    if not short:
        LOG.warning("account %r cannot run jobs: its id has no letter or digit", who.user_id)
        raise MCPUserError("this account cannot run jobs: its user id has no letter or digit; ask an admin to fix it")
    try:
        return Requester(user_id=short, name=who.name or who.user_id, email=who.email, via="mcp",
                         account=who.user_id, voice=who.voice, agent=agent)
    except ValueError as e:
        LOG.warning("account %s cannot run jobs: %s", who.user_id, e)
        raise MCPUserError("this account cannot run jobs: ask an admin to fix its name or email") from None


def client_name(server: Server) -> str:
    """The MCP client's own name for itself (`clientInfo.name` from its initialize, such as `claude-code`), cleaned
    to plain characters; "" when it gave none. Only a label for the record: who is calling is the account."""
    import re
    try:
        info = server.request_context.session.client_params.clientInfo
    except (LookupError, AttributeError):
        return ""
    raw = f"{getattr(info, 'name', '') or ''} {getattr(info, 'version', '') or ''}".strip()
    return re.sub(r"[^A-Za-z0-9 ._()/-]", "", raw)[:64].strip()


def _audit_pack_request(who: CallingAccount, rec) -> None:
    """A `pack_requested` audit row for an agent's pack request (never raises)."""
    if not isinstance(rec, dict):
        return
    try:
        from dockitchen.server import audit, db
        with db.session() as s:
            audit.record(s, "pack_requested", who, via="mcp", request=rec.get("id"), pack_action=rec.get("action"),
                         name=rec.get("name"), source=rec.get("source"), ref=rec.get("ref"), commit=rec.get("commit"),
                         agent=rec.get("agent"))
    except Exception:  # noqa: BLE001 - an audit row that cannot be written never costs the caller their result
        LOG.exception("could not audit a pack request")


def _caller(server: Server) -> CallingAccount | None:
    """The account the transport authenticated for the request carrying this message."""
    try:
        request = server.request_context.request
    except LookupError:
        request = None
    user = request.scope.get("user") if request is not None else None
    if not isinstance(user, AuthenticatedUser):
        return None
    info = (user.access_token.claims or {}).get("account")
    return CallingAccount(**info) if isinstance(info, dict) else None


class _Table:
    """The jobs table for one caller: `mcp_tools.call`'s `table`. Cancel is the executor's, with this caller's role."""

    def __init__(self, executor, admin: bool):
        self.executor, self.admin = executor, admin

    def view(self, job: str):
        return self.executor.view(job)

    def busy_answer(self, doc: str):
        return self.executor.busy_answer(doc)

    def cancel(self, job: str, by):
        return self.executor.cancel(job, by, is_admin=self.admin)

    def cli_cancel_allowed(self) -> bool:
        return self.admin


REVIEW_TOOLS = ("request_review", "reviews_waiting", "review_cancel", "review_move")


def _review_tool(cfg: ServerConfig, name: str, arguments: dict, who: CallingAccount, requester) -> dict:
    """A human review tool on a team server (0.7): its arguments checked as every tool's, then server/human_review.py,
    so the reviewer is an account here, the request is audited and Slack tags the reviewer. MCP never accepts."""
    from pathlib import Path

    from sqlalchemy import select

    from dockitchen.server import db, human_review as srv
    from dockitchen.server.models import Account
    tool = mcp_tools.TOOLS[name]
    try:
        mcp_tools.check(tool, arguments or {}, True)
    except mcp_tools.ArgError as e:
        return mcp_tools.result({"error": str(e), "code": 2})
    a = arguments or {}
    root = Path(cfg.workspace)
    try:
        if name == "reviews_waiting":
            return mcp_tools.result({"code": 0, **srv.waiting(requester.user_id, root)})
        with db.session() as session:
            account = session.scalar(select(Account).where(Account.user_id == who.user_id))
            if name == "request_review":
                c = srv.ask(cfg, root, session, requester, account, a["doc"], a["reviewer"], a["to"], due=a.get("due"),
                            note=a.get("note"), settings=a.get("settings") or {}, via="mcp")
                out = {"code": 0, "comment": c, "held": True}
            elif name == "review_cancel":
                out = {"code": 0, **srv.cancel(cfg, root, session, requester, account, a["doc"], a["id"], via="mcp")}
            else:
                out = {"code": 0, **srv.move(cfg, root, session, requester, account, a["doc"], a["id"], a["reviewer"],
                                             via="mcp")}
            session.commit()
        return mcp_tools.result(out)
    except srv.ReviewError as e:
        return mcp_tools.result({"error": e.message, "code": 2})


def build_server(cfg: ServerConfig, executor) -> Server:
    """The low-level MCP `Server` for one instance: `list_tools` and `call_tool` over `mcp_tools`."""
    fingerprint = tool_set()        # fixed for the process: the tools change only with a release, and so a restart
    server = Server(f"dockitchen-{cfg.instance}", version=__version__, instructions=skill_text(cfg, fingerprint))
    admin_tools = not cfg.single_user       # a single-user server has one account: no accounts to administer

    def submit(req):
        return publish.submit(executor, req)        # `request_publish` becomes a `publish` job (Task 24)

    def listed_for(who: CallingAccount | None) -> list[dict]:
        listed = [t for t in mcp_tools.listing(versioned=True) if not t["name"].startswith(ADMIN_PREFIX)]
        if who is not None and who.role == "admin" and admin_tools:
            listed += mcp_admin.listing()       # Task 31: the four admin tools, for an admin on a team server
        return listed

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        listed = listed_for(_caller(server))
        return [types.Tool(name=t["name"], description=t["description"], inputSchema=t["inputSchema"],
                           annotations=types.ToolAnnotations(**t["annotations"])) for t in listed]

    def run(name: str, arguments: dict, who: CallingAccount, agent: str = "") -> dict:
        token = current_account.set(who)
        try:
            requester = requester_for(who, agent)
            from dockitchen.server import human_review as _hr
            if name in REVIEW_TOOLS and _hr.team(cfg):     # 0.7: through server/human_review.py (accounts, audit, Slack)
                return _review_tool(cfg, name, arguments, who, requester)
            try:
                out = mcp_tools.call(name, arguments, cfg.workspace, requester=requester, submit=submit,
                                     instance=cfg.instance, backend=resolved_backend(getattr(executor, "cfg", cfg)),
                                     versioned=True,
                                     table=_Table(executor, who.role == "admin"), public_url=cfg.public_url)
                try:
                    lost = executor.report_lost(requester.key)
                except Exception:  # noqa: BLE001 - a report that cannot be made never costs the caller their result
                    LOG.exception("could not report lost jobs to %s", who.user_id)
                    lost = []
                if lost:        # Review Focus 3: told once, on the requester's next call after the restart
                    out = mcp_tools.result({**out["structuredContent"], "lost_jobs": lost})
                if name == "request_pack" and not out.get("isError"):     # 0.7: an agent's pack request is audited
                    _audit_pack_request(who, out["structuredContent"].get("request"))
                return out
            except (Busy, BudgetExceeded) as e:
                version = mcp_tools.version_for(arguments, cfg.workspace)
                return mcp_tools.result({**e.result, "instance": cfg.instance,
                                         **({"version": version} if version else {})})
        finally:
            current_account.reset(token)

    @server.call_tool(validate_input=False)     # mcp_tools.check enforces the schemas
    async def call_tool(name: str, arguments: dict) -> types.CallToolResult:
        res = await guarded(name, arguments)        # the server's own error results too: every result names it
        extra = {"instance": cfg.instance, "tool_set": fingerprint}
        if name == "workspace" and not res.get("isError"):
            # 0.7.1: what this caller is offered, so an agent can see a tool its client has not loaded
            extra["tools"] = [t["name"] for t in listed_for(_caller(server))]
        return types.CallToolResult.model_validate(mcp_tools.result({**res["structuredContent"], **extra}))

    @mcp_error_handler
    async def guarded(name: str, arguments: dict) -> dict:
        who = _caller(server)
        if who is None:
            raise MCPUserError("this call has no signed-in account")
        if name.startswith(ADMIN_PREFIX) and who.role != "admin":
            from dockitchen.server import audit, db
            await workers.run_on_worker_thread(
                lambda: audit.record_denied(db._require(), who, reason="admin tool without the admin role", tool=name,
                                            via="mcp"))
            raise MCPPermissionDenied(f"{name} needs the admin role")
        if name in mcp_admin.TOOLS:
            from dockitchen.server import db
            ctx = server.request_context
            return await mcp_admin.call(name, arguments or {}, who, db._require(), ctx.session,
                                        instance=cfg.instance, related_request_id=ctx.request_id)
        LOG.info("tool %s called by %s", name, who.user_id)
        return await workers.run_on_worker_thread(run, name, arguments or {}, who, client_name(server))

    sdk_handler = server.request_handlers[types.CallToolRequest]

    async def checked(req: types.CallToolRequest):
        """An unknown tool is a JSON-RPC error (-32602), not a tool result."""
        if req.params.name not in mcp_tools.TOOLS and not (admin_tools and req.params.name in mcp_admin.TOOLS):
            raise McpError(types.ErrorData(code=types.INVALID_PARAMS, message=f"unknown tool: {req.params.name}"))
        return await sdk_handler(req)

    server.request_handlers[types.CallToolRequest] = checked
    return server


def build(cfg: ServerConfig, verifier: AccessVerifier, executor, *,
          keepalive_s: float = SSE_KEEPALIVE_S) -> tuple[Starlette, StreamableHTTPSessionManager]:
    """The MCP app and its session manager for one instance. `keepalive_s` is the SSE keep-alive interval (tests
    shorten it); it applies to this app's streams only. Setting the app's `state.stopping` ends its open streams."""
    security = TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                         allowed_hosts=sorted(gate.allowed_hosts(cfg)),
                                         allowed_origins=sorted(gate.allowed_origins(cfg)))
    manager = StreamableHTTPSessionManager(app=build_server(cfg, executor), security_settings=security,
                                           max_request_body_size=middleware.MAX_BODY)
    resource = AnyHttpUrl(cfg.mcp_url)
    routes = [Route(MCP_PATH, endpoint=RequireAuthMiddleware(_JsonRpcGate(StreamableHTTPASGIApp(manager)), [],
                                                             build_resource_metadata_url(resource)))]
    limiter = ratelimit.RateLimiter(BEARER_FAILURES, BEARER_WINDOW_S)
    stack = [
        Middleware(AuthenticationMiddleware, backend=_Backend(verifier, resource_server_url=resource, limiter=limiter),
                   on_error=_on_auth_error),
        Middleware(AuthContextMiddleware),
    ]
    stopping = threading.Event()        # set when the server's stop begins: open streams end (`_KeepAliveResponse`)
    stack.insert(0, Middleware(_PerApp, keepalive_s=keepalive_s, stopping=stopping))
    app = Starlette(routes=routes, middleware=stack)
    app.state.bearer_limiter = limiter
    app.state.stopping = stopping
    return app, manager
