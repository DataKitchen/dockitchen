"""URL display (0.5.2): a published document's live page address, from published.json's `url` (https only, not an
unpublished entry), is a link on its Documents row and, as "Live: <host/path>", beside the latest draft's title on
the canvas. A document never published, or unpublished, shows none. The address is text, never markup."""
from __future__ import annotations

import json
import os
import subprocess

import pytest

from .browser import app_server, open_app, open_laptop
from .test_actions_page import open_settled, settled
from .test_doc_page import canvas
from .workspace import _drafted, build_app_ws

URL = "https://example.com/posts/live-one/"
LOOP = "http://127.0.0.1:8765/site/posts/loop/"


@pytest.fixture(scope="module")
def lws(tmp_path_factory):
    f = build_app_ws(tmp_path_factory.mktemp("liveurls"))
    pub = f.docs / f.docs_by_state["published"] / "published.json"
    recs = json.loads(pub.read_text())
    for rec in recs.values():
        rec["url"] = URL
    recs["hook"] = {"step": "s001", "at": "2000-01-01T00:00:00Z", "url": "https://example.com/<img src=x onerror=window.__pwn=1>"}
    pub.write_text(json.dumps(recs))
    _drafted(f, "gone")
    (f.docs / "gone" / "published.json").write_text(json.dumps({"site_draft": {
        "step": "s001", "url": "https://example.com/posts/gone/", "at": "2026-12-20T00:00:00Z",
        "unpublished": {"at": "2026-12-20T01:00:00Z", "by": "Ana"}}}))
    _drafted(f, "loop")         # 0.5.3: a loopback page address is a page only on a laptop server
    (f.docs / "loop" / "published.json").write_text(json.dumps({"local-site": {
        "step": "s001", "url": LOOP, "at": "2026-12-21T00:00:00Z", "local": True}}))
    env = {**os.environ, **f.env}
    for args in (("add", "-A"), ("commit", "-q", "-m", "live urls")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env=env)
    return f


@pytest.fixture(scope="module")
def lproc(_chromium, lws):
    p = app_server(lws.root, lws.env)
    yield p
    p.stop()


def links(scope, sel):
    return scope.eval_on_selector_all(sel, "(as) => as.map((a) => [a.textContent, a.getAttribute('href'), a.target, a.rel, a.title])")


def test_the_documents_row_links_each_live_page(page, lproc, lws):
    open_app(page, lproc, "/documents")
    page.wait_for_selector("#main tbody tr.row")
    doc = lws.docs_by_state["published"]
    got = links(page, f'#main tr.row[data-doc="{doc}"] a.live')
    assert [g[:4] for g in got] == [["example.com/posts/live-one", URL, "_blank", "noopener noreferrer"]]
    assert got[0][4].startswith(URL)
    for other in ("gone", "loop", lws.docs_by_state["draft-ready"]):       # loop: not a laptop server
        assert links(page, f'#main tr.row[data-doc="{other}"] a.live') == []
    assert page.evaluate("() => window.__pwn") is None


def test_the_canvas_shows_live_beside_the_latest_title(page, lproc, lws):
    f = open_settled(page, lproc, f"/docs/{lws.docs_by_state['published']}")
    f.wait_for_selector(".livebar")
    assert f.text_content(".livebar span") == "Live: "
    got = links(f, ".livebar a")
    assert [g[:4] for g in got] == [["example.com/posts/live-one", URL, "_blank", "noopener noreferrer"]]
    assert f.evaluate("() => window.__pwn") is None


def test_an_unpublished_document_shows_no_live_link_on_the_canvas(page, lproc):
    f = open_settled(page, lproc, "/docs/gone")
    page.wait_for_timeout(300)
    assert f.locator(".livebar").count() == 0


@pytest.fixture(scope="module")
def laptop_url(_chromium, lws, tmp_path_factory):
    import shutil
    root = tmp_path_factory.mktemp("liveurls-laptop") / "ws"     # its own copy: one server per workspace
    shutil.copytree(lws.root, root, symlinks=True)
    env = {k: (v.replace(str(lws.root), str(root)) if isinstance(v, str) else v) for k, v in lws.env.items()}
    p = app_server(root, env, laptop=True)
    yield p
    p.stop()


def test_documents_row_links_loopback_url(page, laptop_url):
    open_laptop(page, laptop_url, "/documents")
    page.wait_for_selector("#main tbody tr.row")
    got = links(page, '#main tr.row[data-doc="loop"] a.live')
    assert [g[:4] for g in got] == [["127.0.0.1:8765/site/posts/loop", LOOP, "_blank", "noopener noreferrer"]]
    page.goto(laptop_url.url + "/docs/loop")
    page.wait_for_selector("html[data-dk-ready]")
    f = canvas(page)
    settled(page)
    f.wait_for_selector(".livebar")
    assert [g[:2] for g in links(f, ".livebar a")] == [["127.0.0.1:8765/site/posts/loop", LOOP]]
