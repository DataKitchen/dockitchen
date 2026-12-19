# Ported from dataops-testgen testgen/api/oauth/metadata.py (Apache-2.0, DataKitchen, Inc.)
"""The two discovery documents an MCP client reads before it signs in:

- `/.well-known/oauth-protected-resource/mcp` (RFC 9728): the resource is this instance's `cfg.mcp_url`, and its
  authorization server is this instance itself. A `/mcp` answer of 401 points here (Task 19).
- `/.well-known/oauth-authorization-server` (RFC 8414): the endpoints, public clients only, PKCE S256 only.

Both are built from `cfg.public_url`, so an instance never names another's endpoints. There is no sign-out endpoint
here: signing out is the web app's `POST /signout`.
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from dockitchen.server.config import ServerConfig
from dockitchen.server.oauth.models import OAuth2ClientAuthMethod

AUTHORIZATION_SERVER_PATH = "/.well-known/oauth-authorization-server"
PROTECTED_RESOURCE_PATH = "/.well-known/oauth-protected-resource/mcp"


def authorization_server(cfg: ServerConfig) -> dict:
    base = cfg.public_url.rstrip("/")
    methods = [m.value for m in OAuth2ClientAuthMethod]
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "revocation_endpoint": f"{base}/oauth/revoke",
        "registration_endpoint": f"{base}/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_methods_supported": methods,
        "revocation_endpoint_auth_methods_supported": methods,
        "code_challenge_methods_supported": ["S256"],
    }


def protected_resource(cfg: ServerConfig) -> dict:
    return {
        "resource": cfg.mcp_url,
        "authorization_servers": [cfg.public_url.rstrip("/")],
        "bearer_methods_supported": ["header"],
        "resource_name": "DocKitchen" if cfg.instance == "default" else f"DocKitchen ({cfg.instance})",
    }


def mount(app: FastAPI, cfg: ServerConfig) -> None:
    """Add both metadata routes."""
    @app.get(AUTHORIZATION_SERVER_PATH)
    def authorization_server_metadata() -> JSONResponse:
        return JSONResponse(authorization_server(cfg))

    @app.get(PROTECTED_RESOURCE_PATH)
    def protected_resource_metadata() -> JSONResponse:
        return JSONResponse(protected_resource(cfg))
