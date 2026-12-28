"""0.7 (P12): Settings, Packs, Browse. The API searches the indexes as `dockitchen search` does and previews a pack at
its newest tag (the safe fetch: nothing installed); the page shows each result with its sample and links Add to the
Packs page (P13). Local bare repos only: no network."""
from __future__ import annotations

import pytest

import json_cases as jc
from dockitchen import workspace
from dockitchen.packs import index

from test_pack_index import LEGAL_ENTRY, PACK_ENTRY, PLUGIN_ENTRY, index_repo
from test_packs import bare_repo, pack_files
from .browser import app_server, open_app
from .http import get, post, running

SAMPLE = "The title does not say what a searcher would type."


@pytest.fixture
def f(tmp_path, monkeypatch) -> jc.Fixture:
    fx = jc.build(tmp_path)
    for k, v in fx.env.items():
        monkeypatch.setenv(k, v)
    for k in jc.UNSET:
        monkeypatch.delenv(k, raising=False)
    workspace._load.cache_clear()
    seo = bare_repo(tmp_path, pack_files(), tag="v1.0.0", name="seo")
    entry = dict(PACK_ENTRY, repo=seo.as_uri(), samples={"reviewers/seo-editor": SAMPLE}, sample_model="fake:model")
    _, bare = index_repo(tmp_path, [entry, PLUGIN_ENTRY, LEGAL_ENTRY])
    monkeypatch.setenv(index.PUBLIC_ENV, str(bare))
    fx.env[index.PUBLIC_ENV] = str(bare)
    return fx


@pytest.fixture
def api(f):
    with running(f.root) as app:
        yield app


def test_browse_searches_the_indexes(api):
    r = get(api, "/api/packs/browse?q=seo")
    assert r.status == 200, r.text
    data = r.json()
    assert [x["name"] for x in data["results"]] == ["seo"]
    seo = data["results"][0]
    assert seo["latest"]["tag"] == "v1.0.0" and seo["samples"]["reviewers/seo-editor"] == SAMPLE
    assert seo["index"] == "public" and seo["add"] == "dockitchen pack add seo"
    assert "release notes" in data["sample_text"]
    assert data["indexes"][0]["name"] == "public" and data["indexes"][0]["error"] == ""
    assert [x["name"] for x in get(api, "/api/packs/browse?kind=plugin").json()["results"]] == ["ghost"]
    assert get(api, "/api/packs/browse?q=legal").json()["results"] == []          # withdrawn: not offered
    assert get(api, "/api/packs/browse?kind=theme").status == 400
    for path in ("/settings/packs/browse", "/static/pages/browse.js", "/static/pages/browse.css"):
        assert get(api, path).status == 200, path


def test_preview_fetches_the_pack_safely_and_installs_nothing(api, f):
    r = post(api, "/api/packs/browse/preview", {"name": "seo", "index": "public"})
    assert r.status == 200, r.text
    p = r.json()
    assert p["tag"] == "v1.0.0" and len(p["commit"]) == 40
    paths = [x["path"] for x in p["files"]]
    assert "dockitchen.pack.yaml" in paths and "personas/reviewers/seo-editor.md" in paths
    assert {x["key"] for x in p["personas"]} == {"reviewers/seo-editor", "writers/plain"}
    assert not (f.root / "packs.lock").exists()                                  # nothing added
    assert post(api, "/api/packs/browse/preview", {"name": "ghost", "index": "public"}).status == 404   # a plugin
    assert post(api, "/api/packs/browse/preview", {"name": "seo", "index": "nope"}).status == 404
    assert post(api, "/api/packs/browse/preview", {"name": "legal", "index": "public"}).status == 409   # withdrawn
    assert post(api, "/api/packs/browse/preview", {}).status == 400


def test_browse_in_a_browser(page, f):
    p = app_server(f.root, f.env)
    try:
        open_app(page, p, "/settings")
        page.click("a[href='/settings/packs/browse']")
        page.wait_for_selector(".pb-card[data-name='seo']")
        page.wait_for_selector(".pb-card[data-name='ghost']")
        page.fill("#pb-q", "seo")
        page.click("#pb-go")
        page.wait_for_selector(".pb-card[data-name='ghost']", state="detached")
        card = page.wait_for_selector(".pb-card[data-name='seo']")
        assert page.query_selector(".pb-card[data-name='ghost']") is None
        assert "v1.0.0" in card.inner_text()
        card.query_selector("summary").click()
        page.wait_for_selector(f".pb-card[data-name='seo'] .pb-text:text('{SAMPLE[:20]}')")
        assert page.get_attribute("a[aria-label='Add seo']", "href") == "/settings/packs?add=seo&index=public"
        page.click("button[aria-label='Preview seo']")
        page.wait_for_selector(".pb-files li:text('personas/reviewers/seo-editor.md')")
    finally:
        p.stop()
