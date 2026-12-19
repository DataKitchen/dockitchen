"""Step 2.6 M2, Task 34b: the whole document with its images, one click from an MCP result.

`GET /docs/{doc}/read` (the current version) and `/docs/{doc}/steps/{step}/read` (as of that step) are plain reading
pages: the title, every section, every image inline, a slim header. Every MCP result that made a step (job_result) or
changed the document at once (add_image, remove_image, new_document) carries `url`, built from the instance's
`public_url`; `open_document` answers one without a model call or a write."""
from __future__ import annotations

import base64
import json
import subprocess

import httpx
import pytest

from app.browser import _skip_if_no_browser  # noqa: F401  imported first: it pins Playwright's browser cache
from app.http import sign_in_raw
from dockitchen import portable
from server.harness import OWNER_EMAIL, OWNER_PASSWORD
from server.mcp_helpers import Raw, token_for

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

DOC = "draft-ready"
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")
REVISED = ("<text># A title\n\n## Intro\n\n<!-- p:p1 -->\nRevised words here.\n\n## FAQ\n\n<!-- p:p2 -->\n"
           "A question.\n</text>")


@pytest.fixture
def s(served):
    return served()


@pytest.fixture
def mcp(s):
    raw = Raw(s["url"], token_for(s))
    raw.initialize()
    yield raw
    raw.close()


@pytest.fixture
def web(s):
    cookies, csrf = sign_in_raw(s["port"], OWNER_EMAIL, OWNER_PASSWORD)
    with httpx.Client(base_url=s["url"], timeout=60, headers={"Cookie": cookies}) as c:
        yield c


@pytest.fixture
def browser():
    pw_mod = pytest.importorskip("playwright.sync_api")
    pw = pw_mod.sync_playwright().start()
    try:
        b = pw.chromium.launch()
    except Exception as e:
        pw.stop()
        _skip_if_no_browser(e)
        raise
    yield b
    b.close()
    pw.stop()


def answers(*texts: str) -> None:
    import os
    from pathlib import Path
    Path(os.environ["WRITER_FAKE_RESPONSES"]).write_text(json.dumps(list(texts)))


def tool(mcp, name, **args) -> dict:
    return mcp.tool(name, **args)["structuredContent"]


def main(mcp) -> str:
    return tool(mcp, "status", doc=DOC)["main"]


def add_image(mcp, target: str, alt: str) -> dict:
    out = tool(mcp, "add_image", doc=DOC, target=target, alt=alt, caption=f"Caption of {alt}",
               data=base64.b64encode(PNG).decode(), version=main(mcp))
    assert "error" not in out, out
    return out


def jobs_count(s) -> int:
    from dockitchen.server.models import Job
    with s["app"].state.sessionmaker() as db:
        return db.query(Job).count()


def head(s) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=s["cfg"].workspace, capture_output=True, text=True,
                          check=True).stdout.strip()


def test_read_view_shows_whole_document_with_images(s, mcp, browser):
    add_image(mcp, "p1", "hero picture")
    add_image(mcp, "p2", "section picture")
    cookies, _ = sign_in_raw(s["port"], OWNER_EMAIL, OWNER_PASSWORD)
    ctx = browser.new_context(viewport={"width": 1000, "height": 700})
    ctx.add_cookies([{"name": k, "value": v, "url": s["url"]} for k, v in (c.split("=", 1) for c in cookies.split("; "))])
    page = ctx.new_page()
    page.goto(f"{s['url']}/docs/{DOC}/read")
    page.wait_for_load_state("load")
    headings = page.locator("h1, h2").all_inner_texts()
    assert headings == ["A title", "Intro", "FAQ"], headings
    imgs = page.locator("img")
    assert imgs.count() == 2
    page.wait_for_function("() => [...document.images].every((i) => i.complete)")
    assert page.evaluate("() => [...document.images].map((i) => i.naturalWidth)") == [1, 1]
    assert "Caption of hero picture" in page.inner_text("body")
    assert page.locator("a", has_text="Back to the document").get_attribute("href") == f"/docs/{DOC}"
    # nothing of the step history or the canvas
    assert page.locator("iframe, canvas, #timeline, .cv, [data-dk-ready]").count() == 0
    ctx.close()


def test_step_read_view_shows_that_version(s, mcp, web):
    s1 = main(mcp)
    started = tool(mcp, "edit", doc=DOC, version=s1, paragraph="p1", text="Revised words here.")
    mcp.wait(started["job"])
    s2 = main(mcp)
    assert s2 != s1
    old = web.get(f"/docs/{DOC}/steps/{s1}/read")
    new = web.get(f"/docs/{DOC}/steps/{s2}/read")
    assert old.status_code == new.status_code == 200
    assert "Some words." in old.text and "Revised words here." not in old.text
    assert "Revised words here." in new.text and "Some words." not in new.text
    assert f"step {s1}" in old.text
    assert "Revised words here." in web.get(f"/docs/{DOC}/read").text


def test_read_view_requires_sign_in(s):
    with httpx.Client(base_url=s["url"], follow_redirects=False) as c:
        for path in (f"/docs/{DOC}/read", f"/docs/{DOC}/steps/seed/read"):
            r = c.get(path)
            assert r.status_code in (303, 302, 307, 401), (path, r.status_code)
            assert "Some words" not in r.text and "A title" not in r.text


def test_read_view_unknown_doc_404(web):
    assert web.get("/docs/no-such-doc/read").status_code == 404


def test_read_view_unknown_step_404(web):
    assert web.get(f"/docs/{DOC}/steps/s999/read").status_code == 404


def test_read_view_escapes_the_text(s, mcp, web):
    hostile = ("<script>alert(1)</script> [x](javascript:alert(1)) [y](https://example.com/a\"onmouseover=\"z)")
    mcp.wait(tool(mcp, "edit", doc=DOC, version=main(mcp), paragraph="p1", text=hostile)["job"])
    r = web.get(f"/docs/{DOC}/read")
    assert r.status_code == 200 and "&lt;script&gt;alert" in r.text
    assert "<script>alert" not in r.text and 'href="javascript' not in r.text and '"onmouseover' not in r.text


def test_job_result_carries_read_url(s, mcp):
    answers(REVISED)
    started = tool(mcp, "draft", doc=DOC, version=main(mcp), instruction="Write it.")
    mcp.wait(started["job"])
    res = tool(mcp, "job_result", job=started["job"])
    step = main(mcp)
    assert res["url"] == f"{s['cfg'].public_url}/docs/{DOC}/steps/{step}/read", res
    assert res["instance"] == s["cfg"].instance
    # a hostile Host header: refused at the door, or answered with the configured address, never its own
    r = mcp.post({"jsonrpc": "2.0", "id": 99, "method": "tools/call",
                  "params": {"name": "job_result", "arguments": {"job": started["job"]}}}, Host="evil.example.net")
    if r.status_code == 200:
        out = Raw.messages(r)[0]["result"]["structuredContent"]
        assert out["url"] == res["url"]
    else:
        assert r.status_code in (400, 403, 404, 421), r.status_code
    assert "evil.example.net" not in json.dumps(Raw.messages(r)) if r.status_code == 200 else True


def test_add_image_result_carries_read_url(s, mcp):
    out = add_image(mcp, "p1", "a dot")
    assert out["url"] == f"{s['cfg'].public_url}/docs/{DOC}/read"
    assert out["instance"] == s["cfg"].instance
    gone = tool(mcp, "remove_image", doc=DOC, target=out["image_id"] if "image_id" in out else "img:hero",
                version=main(mcp))
    if "error" not in gone:
        assert gone["url"] == f"{s['cfg'].public_url}/docs/{DOC}/read"


def test_new_document_result_carries_read_url(s, mcp):
    out = tool(mcp, "new_document", doc="fresh-one", template="post", inputs={"title": "Fresh", "audience": "devs"})
    assert "error" not in out, out
    assert out["url"] == f"{s['cfg'].public_url}/docs/fresh-one/read"


def test_open_document_tool(s, mcp):
    before_head, before_jobs = head(s), jobs_count(s)
    cur = main(mcp)
    out = tool(mcp, "open_document", doc=DOC)
    assert out["url"] == f"{s['cfg'].public_url}/docs/{DOC}/read"
    assert out["title"] and out["step"] == cur and out["instance"] == s["cfg"].instance
    at = tool(mcp, "open_document", doc=DOC, step="seed")
    assert at["url"] == f"{s['cfg'].public_url}/docs/{DOC}/steps/seed/read" and at["step"] == "seed"
    bad = mcp.tool("open_document", doc="Bad Name!")
    assert bad["isError"] and bad["structuredContent"]["instance"] == s["cfg"].instance
    assert mcp.tool("open_document", doc=DOC, step="x y")["isError"]
    missing = mcp.tool("open_document", doc="no-such-doc")
    assert missing["isError"] and "no document" in missing["structuredContent"]["error"]
    nostep = mcp.tool("open_document", doc=DOC, step="s999")
    assert nostep["isError"] and "step" in nostep["structuredContent"]["error"]
    assert head(s) == before_head and jobs_count(s) == before_jobs
    listed = mcp.request("tools/list")["result"]["tools"]
    tool_row = next(t for t in listed if t["name"] == "open_document")
    assert tool_row["annotations"]["readOnlyHint"] is True
    assert tool_row["description"].startswith("Get a link to the whole document, rendered with its images.")
