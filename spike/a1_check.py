"""Spike A, check A1 (Step 2.6, Task 1): the mcp SDK client signs in through OAuth and calls list_documents.

Run with the spike server up (`python -m dockitchen.spike.app`):
    uv run python spike/a1_check.py
`mcp.client.auth.OAuthClientProvider` registers, Playwright signs in on the consent page and clicks Allow, then the
script calls `list_documents`. Pass: the workspace's documents come back. Also checks that `/mcp` with no token
answers 401 with `WWW-Authenticate: Bearer resource_metadata="..."`.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from urllib.parse import parse_qs, urlparse

import httpx
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken
from playwright.async_api import async_playwright

SERVER = os.environ.get("DK_SPIKE_URL", "http://127.0.0.1:8765")
MCP_URL = f"{SERVER}/mcp"
CALLBACK = "http://localhost:53682/callback"
USER = os.environ.get("DK_SPIKE_USER", "owner")
PASSWORD = os.environ.get("DK_SPIKE_PASSWORD", "spike-password-1")
EXPECT = os.environ.get("DK_SPIKE_EXPECT_DOC", "spike-hello-doc")


class MemoryStorage:
    def __init__(self):
        self.tokens: OAuthToken | None = None
        self.client: OAuthClientInformationFull | None = None

    async def get_tokens(self):
        return self.tokens

    async def set_tokens(self, tokens):
        self.tokens = tokens

    async def get_client_info(self):
        return self.client

    async def set_client_info(self, client_info):
        self.client = client_info


def check_401() -> None:
    r = httpx.get(MCP_URL)
    header = r.headers.get("www-authenticate", "")
    print(f"no token: {r.status_code} WWW-Authenticate: {header}")
    assert r.status_code == 401, r.status_code
    assert header.startswith("Bearer ") and 'resource_metadata="' in header, header


async def main() -> int:
    check_401()
    loop = asyncio.get_running_loop()
    callback: asyncio.Future[tuple[str, str | None]] = loop.create_future()

    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()

        # The loopback callback is a real listener: Playwright's page.route sees only the first URL of a
        # redirect chain, and the consent page answers Allow with a 302 to this URL.
        async def on_callback(reader, writer):
            line = (await reader.readline()).decode()
            q = parse_qs(urlparse(line.split(" ")[1]).query)
            if not callback.done():
                if "code" in q:
                    callback.set_result((q["code"][0], q.get("state", [None])[0]))
                else:
                    callback.set_exception(RuntimeError(f"authorization failed: {q}"))
            writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 9\r\nconnection: close\r\n\r\nsigned in")
            await writer.drain()
            writer.close()

        listener = await asyncio.start_server(on_callback, ["127.0.0.1", "::1"], urlparse(CALLBACK).port)

        async def redirect_handler(url: str) -> None:
            q = parse_qs(urlparse(url).query)
            print(f"authorize: redirect_uri={q.get('redirect_uri')} resource={q.get('resource')}")
            await page.goto(url)
            await page.fill("input[name=username]", USER)
            await page.fill("input[name=password]", PASSWORD)
            await page.click("#signin")
            await page.wait_for_selector("#allow")
            print("consent page:", " ".join((await page.inner_text("p")).split()))
            await page.click("#allow")

        async def callback_handler() -> tuple[str, str | None]:
            return await asyncio.wait_for(callback, 30)

        auth = OAuthClientProvider(
            server_url=MCP_URL,
            client_metadata=OAuthClientMetadata(client_name="dockitchen spike A1", redirect_uris=[CALLBACK],
                                                grant_types=["authorization_code", "refresh_token"],
                                                response_types=["code"], token_endpoint_auth_method="none"),
            storage=MemoryStorage(),
            redirect_handler=redirect_handler,
            callback_handler=callback_handler,
        )
        async with httpx.AsyncClient(auth=auth, timeout=60) as http, \
                streamable_http_client(MCP_URL, http_client=http) as (read, write, _), \
                ClientSession(read, write) as session:
            init = await session.initialize()
            print(f"initialize: server {init.serverInfo.name} {init.serverInfo.version}")
            tools = await session.list_tools()
            print(f"tools: {len(tools.tools)}")
            result = await session.call_tool("list_documents", {})
        await browser.close()
        listener.close()

    obj = result.structuredContent or json.loads(result.content[0].text)
    names = [d["name"] for d in obj.get("documents", [])]
    print(f"list_documents: isError={result.isError} documents={names} instance={obj.get('instance')}")
    ok = not result.isError and EXPECT in names
    print("A1 PASS" if ok else "A1 FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
