"""Helpers for the MCP tests (Task 19): an OAuth access token got through a served instance's real endpoints, the
`mcp` SDK client on it, and a raw streamable-HTTP client for the JSON-RPC-level checks."""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
from urllib.parse import parse_qs, urlparse

import httpx

from dockitchen.server import sessions
from dockitchen.server.models import Account

REDIRECT = "http://127.0.0.1:53682/callback"
VERIFIER = "v" * 64
CSRF = "X-DocKitchen-CSRF"
ACCEPT = "application/json, text/event-stream"
PROTOCOL = "2025-06-18"


def _verify(url: str) -> bool:
    """Check the certificate, except a `served_team` instance's own self-signed one (https on 127.0.0.1)."""
    return not url.startswith("https://127.0.0.1:")


def s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def token_for(s: dict, account_id=None, resource: str | None = None) -> str:
    """An access token for `account_id` (default: the owner) on served instance `s`, through its own register,
    consent (a live session and its CSRF token) and token endpoints, as Claude Code gets one."""
    app, url = s["app"], s["url"]
    account_id = account_id or s["owner"].id
    with app.state.sessionmaker() as db:
        cookie, csrf = sessions.issue(db, db.get(Account, account_id), app.state.keys.session)
        db.commit()
    with httpx.Client(base_url=url, timeout=30, verify=_verify(url)) as c:
        r = c.post("/oauth/register", json={"client_name": "Claude Code (test)", "redirect_uris": [REDIRECT],
                                            "token_endpoint_auth_method": "none"})
        assert r.status_code == 201, r.text
        cid = r.json()["client_id"]
        params = {"response_type": "code", "client_id": cid, "redirect_uri": REDIRECT, "state": "st",
                  "code_challenge": s256(VERIFIER), "code_challenge_method": "S256",
                  "resource": resource or url + "/mcp"}
        r = c.post("/oauth/authorize", json={**params, "decision": "allow"},
                   headers={"Cookie": f"{s['cfg'].session_cookie}={cookie}", "Origin": url, CSRF: csrf})
        assert r.status_code == 200, r.text
        code = parse_qs(urlparse(r.json()["redirect"]).query)["code"][0]
        r = c.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
                                         "code_verifier": VERIFIER, "client_id": cid,
                                         "resource": resource or url + "/mcp"})
        assert r.status_code == 200, r.text
        return r.json()["access_token"]


@contextlib.asynccontextmanager
async def sdk_session(url: str, token: str, *, verify: bool = True, elicitation_callback=None):
    """An initialized `mcp` SDK `ClientSession` on `url`/mcp with the bearer `token`; yields (session, init).
    `verify=False` accepts a self-signed certificate (`served_team`); `elicitation_callback`, when given, makes the
    client advertise elicitation and answer it."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    extra = {"elicitation_callback": elicitation_callback} if elicitation_callback is not None else {}
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60, verify=verify) as http, \
            streamable_http_client(url + "/mcp", http_client=http) as (read, write, _), \
            ClientSession(read, write, **extra) as session:
        init = await session.initialize()
        yield session, init


def sse_messages(text: str) -> list[dict]:
    """The JSON-RPC messages in an SSE body (each event's `data:` lines)."""
    out, data = [], []
    for line in text.splitlines() + [""]:
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
        elif not line.strip():
            if data and "".join(data).strip():
                out.append(json.loads("\n".join(data)))
            data = []
    return out


class Raw:
    """A raw streamable-HTTP MCP client: one POST per JSON-RPC message, the answer read from JSON or SSE."""

    def __init__(self, url: str, token: str | None):
        self.url = url + "/mcp"
        self.http = httpx.Client(timeout=120, verify=_verify(url))
        self.token = token
        self.session_id: str | None = None
        self.n = 0
        self.responses: list[httpx.Response] = []

    def headers(self, **extra) -> dict:
        h = {"Accept": ACCEPT, "Content-Type": "application/json"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
            h["Mcp-Protocol-Version"] = PROTOCOL
        return {**h, **extra}

    def post(self, body, **headers) -> httpx.Response:
        content = body if isinstance(body, (str, bytes)) else json.dumps(body)
        r = self.http.post(self.url, content=content, headers=self.headers(**headers))
        self.responses.append(r)
        return r

    @staticmethod
    def messages(r: httpx.Response) -> list[dict]:
        if r.headers.get("content-type", "").startswith("text/event-stream"):
            return sse_messages(r.text)
        return [r.json()] if r.content else []

    def answer(self, body) -> dict:
        r = self.post(body)
        msgs = self.messages(r)
        assert len(msgs) == 1, (r.status_code, r.text)
        return msgs[0]

    def request(self, method: str, params: dict | None = None) -> dict:
        self.n += 1
        a = self.answer({"jsonrpc": "2.0", "id": self.n, "method": method, **({"params": params} if params else {})})
        assert a.get("id") == self.n, a
        return a

    def initialize(self, version: str = PROTOCOL) -> dict:
        self.n += 1
        r = self.post({"jsonrpc": "2.0", "id": self.n, "method": "initialize",
                       "params": {"protocolVersion": version, "capabilities": {},
                                  "clientInfo": {"name": "raw", "version": "1"}}})
        assert r.status_code == 200, r.text
        self.session_id = r.headers["mcp-session-id"]
        init = self.messages(r)[0]
        self.notify("notifications/initialized")
        return init

    def notify(self, method: str, params: dict | None = None) -> httpx.Response:
        r = self.post({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})})
        assert r.status_code == 202, (r.status_code, r.text)
        return r

    def tool(self, name: str, **arguments) -> dict:
        return self.request("tools/call", {"name": name, "arguments": arguments})["result"]

    def wait(self, job: str, timeout: float = 120) -> dict:
        import time
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            st = self.tool("job_status", job=job)["structuredContent"]
            if st.get("status") not in ("running", "queued"):
                return st
            time.sleep(0.2)
        raise AssertionError(f"job {job} still running")

    def close(self) -> None:
        self.http.close()


class VersionedRaw(Raw):
    """`Raw` for tests that are not about the version: a write that names a document but no version gets the document's
    current one first (a `status` read), as a client that had just read the document would send."""

    def tool(self, name: str, **arguments) -> dict:
        from dockitchen import mcp_tools
        tool = mcp_tools.TOOLS.get(name)
        doc = arguments.get("doc")
        if tool is not None and tool.version_key and tool.version_key not in arguments and isinstance(doc, str):
            main = super().tool("status", doc=doc)["structuredContent"].get("main")
            if main:
                arguments[tool.version_key] = main
        return super().tool(name, **arguments)
