# Ported from dataops-testgen testgen/server/__init__.py and testgen/mcp/server.py (Apache-2.0, DataKitchen, Inc.)
"""Spike A server: FastAPI with the OAuth routes, and the low-level MCP `Server` serving `mcp_tools` mounted at "".

The MCP app is assembled from the same SDK pieces `FastMCP.streamable_http_app()` puts together at mcp 1.30.0:
`StreamableHTTPSessionManager` + `StreamableHTTPASGIApp`, `AuthenticationMiddleware(BearerAuthBackend)` +
`AuthContextMiddleware`, `RequireAuthMiddleware` on /mcp with the resource-metadata URL, the protected-resource
metadata route, and `TransportSecuritySettings`.
"""
from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

os.environ.setdefault("AUTHLIB_INSECURE_TRANSPORT", "1")   # http on loopback only (the single-user exception)

import anyio  # noqa: E402
import mcp.types as types  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from mcp.server.auth.middleware.auth_context import AuthContextMiddleware, get_access_token  # noqa: E402
from mcp.server.auth.middleware.bearer_auth import BearerAuthBackend, RequireAuthMiddleware  # noqa: E402
from mcp.server.auth.provider import AccessToken  # noqa: E402
from mcp.server.auth.routes import build_resource_metadata_url, create_protected_resource_routes  # noqa: E402
from mcp.server.fastmcp.server import StreamableHTTPASGIApp  # noqa: E402
from mcp.server.lowlevel import Server  # noqa: E402
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402
from pydantic import AnyHttpUrl  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.middleware import Middleware  # noqa: E402
from starlette.middleware.authentication import AuthenticationMiddleware  # noqa: E402
from starlette.routing import Route  # noqa: E402

import dockitchen  # noqa: E402
from dockitchen import mcp_tools  # noqa: E402
from dockitchen.spike import config, db  # noqa: E402
from dockitchen.spike.auth import AuthError, authorize_access_token  # noqa: E402
from dockitchen.spike.models import Base  # noqa: E402
from dockitchen.spike.oauth_routes import ensure_account, init_routes, metadata_router, router  # noqa: E402
from dockitchen.spike.oauth_server import create_authorization_server  # noqa: E402

LOG = logging.getLogger("dockitchen.spike")


class TokenVerifier:
    """DocKitchen's verifier: the JWT, its row by jti, and the account, checked on every call."""

    async def verify_token(self, token: str) -> AccessToken | None:
        def check():
            with db.database_session() as session:
                account, row, payload = authorize_access_token(token, session)
                return account.username, row.client_id, payload
        try:
            async with db.session_limiter():
                username, client_id, payload = await anyio.to_thread.run_sync(check)
        except AuthError as e:
            LOG.warning("MCP token refused: %s", e)
            return None
        return AccessToken(token=token, client_id=client_id, scopes=[], expires_at=int(payload["exp"]),
                           resource=payload["aud"], subject=username, claims={"iss": payload.get("iss")})


def build_mcp_server() -> Server:
    server = Server("dockitchen", version=dockitchen.__version__ if hasattr(dockitchen, "__version__") else None,
                    instructions="DocKitchen (spike A). Start with list_documents.")

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return [types.Tool(name=t["name"], description=t["description"], inputSchema=t["inputSchema"],
                           annotations=types.ToolAnnotations(**t["annotations"])) for t in mcp_tools.listing()]

    @server.call_tool(validate_input=False)    # mcp_tools.check enforces the schemas
    async def call_tool(name: str, arguments: dict) -> types.CallToolResult:
        user = get_access_token()
        LOG.info("tool %s called by %s", name, user.subject if user else None)
        if name not in mcp_tools.TOOLS:
            return types.CallToolResult(content=[types.TextContent(type="text", text=f"unknown tool {name}")],
                                        isError=True)
        res = await anyio.to_thread.run_sync(mcp_tools.call, name, arguments or {}, config.WORKSPACE)
        res["structuredContent"] = {**res["structuredContent"], "instance": "spike"}
        return types.CallToolResult.model_validate(res)

    return server


def build_mcp_app() -> tuple[Starlette, StreamableHTTPSessionManager]:
    """What FastMCP.streamable_http_app() assembles at 1.30.0, around a low-level Server."""
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[f"{config.HOST}:{config.PORT}", f"localhost:{config.PORT}"],
        allowed_origins=[config.BASE_URL, f"http://localhost:{config.PORT}"],
    )
    session_manager = StreamableHTTPSessionManager(app=build_mcp_server(), security_settings=security)
    resource_url = AnyHttpUrl(config.MCP_URL)
    routes = [Route("/mcp", endpoint=RequireAuthMiddleware(StreamableHTTPASGIApp(session_manager), [],
                                                           build_resource_metadata_url(resource_url)))]
    routes.extend(create_protected_resource_routes(resource_url=resource_url,
                                                   authorization_servers=[AnyHttpUrl(config.BASE_URL)],
                                                   resource_name="DocKitchen"))
    middleware = [
        Middleware(AuthenticationMiddleware,
                   backend=BearerAuthBackend(TokenVerifier(), resource_server_url=resource_url)),
        Middleware(AuthContextMiddleware),
    ]
    return Starlette(routes=routes, middleware=middleware), session_manager


def create_app() -> FastAPI:
    mcp_app, session_manager = build_mcp_app()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            async with session_manager.run():
                yield
        finally:
            # Here, not after uvicorn.run(): uvicorn re-raises SIGTERM/SIGINT once it has shut down, so code after
            # run() and atexit handlers never run, and the postmaster would be left behind.
            db.stop_server()

    app = FastAPI(title="DocKitchen spike A", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    init_routes(create_authorization_server())
    app.include_router(metadata_router)
    app.include_router(router)
    app.mount("", mcp_app)
    return app


def main() -> None:
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    db.start_server(config.PGDATA)
    LOG.info("postmaster pid %s", db.postmaster_pid())
    Base.metadata.create_all(db.engine)
    with db.database_session():
        ensure_account()
    try:
        uvicorn.run(create_app(), host=config.HOST, port=config.PORT, log_level="info")
    finally:
        db.stop_server()


if __name__ == "__main__":
    main()
