"""The consent page `GET /oauth/authorize` shows a signed-in person, and the page shown when an authorization request
is wrong.

The consent page names the client (its registered name, escaped), the day it registered, this instance and the
account, and the exact loopback host and port the browser goes back to. Allow and Deny post with `fetch` (a JSON body
and the session's CSRF token in `X-DocKitchen-CSRF`), then follow the redirect the answer names (C4). The authorize
parameters travel in a data attribute, HTML-escaped JSON, so no value can break out of the page. The page cannot be
framed: `middleware.NO_FRAME_PATHS` gives `/oauth/authorize` `frame-ancestors 'none'` and `X-Frame-Options: DENY`.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import re
from pathlib import Path

from fastapi.responses import HTMLResponse

from dockitchen.server.config import ServerConfig
from dockitchen.server.oauth import redirects

PAGE = Path(__file__).resolve().parent.parent.parent / "app" / "static" / "consent.html"
NO_STORE = {"cache-control": "no-store"}
_SLOT = re.compile(r"\{\{([a-z_]+)\}\}")     # a placeholder in consent.html
# An unknown client_id: almost always a registration housekeeping deleted (or another instance's), cached by the app.
CLIENT_GONE = ("This app's registration is gone. In Claude Code, run /mcp and sign in to this server again; if that "
               "brings you back here, remove the server and add it again (claude mcp remove, then claude mcp add).")


def _instance(cfg: ServerConfig) -> tuple[str, str]:
    """(title suffix, heading suffix): nothing for the default instance."""
    if cfg.instance == "default":
        return "", ""
    return f" ({cfg.instance})", f' <span class="dk-instance">{html.escape(cfg.instance)}</span>'


def account_label(account) -> str:
    name = (account.name or "").strip()
    return f"{name} ({account.email})" if name else account.email


def page(cfg: ServerConfig, *, client, account, params: dict, csrf: str, nonce: str) -> HTMLResponse:
    """The consent page for an authorization request already validated (`AuthorizationServer.consent_grant`)."""
    title, heading = _instance(cfg)
    registered = dt.datetime.fromtimestamp(client.client_id_issued_at, dt.UTC).strftime("%Y-%m-%d")
    values = {
        "csrf": csrf, "nonce": nonce, "instance_title": title,
        "client_name": client.client_metadata.get("client_name") or client.client_id,
        "registered": registered, "account": account_label(account),
        "redirect_host": redirects.host_port(params["redirect_uri"]),
        "params": json.dumps(params, separators=(",", ":")),
    }
    # One pass over the page: a value (the client's own name) holding `{{account}}` stays text, never filled in.
    fill = {k: html.escape(v, quote=True) for k, v in values.items()} | {"instance_heading": heading}
    out = _SLOT.sub(lambda m: fill.get(m.group(1), m.group(0)), PAGE.read_text(encoding="utf-8"))
    return HTMLResponse(out, headers=NO_STORE)


def error_page(cfg: ServerConfig, error: str, description: str | None, *, nonce: str, status: int = 400,
               advice: str | None = None) -> HTMLResponse:
    """A wrong authorization request: shown here, never sent to a redirect URI that may not be the client's. `advice`
    replaces the generic "start again" line."""
    title, heading = _instance(cfg)
    body = f"<code>{html.escape(error)}</code>" + (f": {html.escape(description)}" if description else "")
    return HTMLResponse(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Cannot sign in · DocKitchen{html.escape(title)}</title>
<style nonce="{html.escape(nonce)}">body {{ font: 15px/1.5 system-ui, sans-serif; max-width: 30rem; margin: 12vh auto;
padding: 0 1rem; color: #1d1d1b; }} .dk-instance {{ font-weight: 400; color: #6b6b66; }}</style></head>
<body><h1>Cannot sign in{heading}</h1><p>The app that sent you here made a request this server cannot accept:
{body}.</p><p>{html.escape(advice or "Start the sign-in again from the app.")}</p></body></html>""",
                        status_code=status, headers=NO_STORE)
