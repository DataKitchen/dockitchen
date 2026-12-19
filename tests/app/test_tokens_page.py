"""Personal access tokens in the web app (Step 2.6 M1, Task 20): the API (create shows the token once, list and page
never do, a token is its owner's alone, plain form posts are refused), and the page in a browser (B5: fetch with the
CSRF header, no inline script)."""
from __future__ import annotations

import re

import pytest

import json_cases as jc
from dockitchen import workspace
from dockitchen.server import accounts, pat
from dockitchen.server.models import Account

from .browser import app_server, open_app
from .http import CSRF, get, post, request, running, write_headers


@pytest.fixture
def f(tmp_path, monkeypatch) -> jc.Fixture:
    fx = jc.build(tmp_path)
    for k, v in fx.env.items():
        monkeypatch.setenv(k, v)
    for k in jc.UNSET:
        monkeypatch.delenv(k, raising=False)
    workspace._load.cache_clear()
    return fx


@pytest.fixture
def api(f):
    with running(f.root) as app:
        yield app


def test_token_shown_once_on_page(api):
    r = post(api, "/api/tokens.create", {"name": "laptop", "days": 10})
    assert r.status == 201, r.text
    body = r.json()
    token = body["token"]
    assert token.startswith("dkp_default_")
    assert body["summary"]["name"] == "laptop" and body["summary"]["status"] == "active"
    secret = token.split("_", 2)[2]
    listing = get(api, "/api/tokens")
    assert listing.status == 200
    assert secret not in listing.text and token not in listing.text
    data = listing.json()
    assert [t["name"] for t in data["tokens"]] == ["laptop"]
    assert (data["default_days"], data["max_days"], data["instance"]) == (30, 90, "default")
    assert set(data["tokens"][0]) == {"id", "name", "created", "expires", "last_used", "status", "revoked_by"}
    for path in ("/settings/tokens", "/settings", "/static/pages/tokens.js"):
        page = get(api, path)
        assert page.status == 200 and secret not in page.text


def test_create_validation(api):
    assert post(api, "/api/tokens.create", {"name": "", "days": 5}).status == 400
    assert post(api, "/api/tokens.create", {"name": "x", "days": 91}).status == 400
    assert post(api, "/api/tokens.create", {"name": "x", "days": "7"}).status == 400
    assert post(api, "/api/tokens.create", {}).status == 400
    assert post(api, "/api/tokens.create", {"name": "ok"}).status == 201            # 30 days by default
    assert len(get(api, "/api/tokens").json()["tokens"]) == 1


def test_revoke_and_other_accounts_tokens(api):
    mine = post(api, "/api/tokens.create", {"name": "mine"}).json()
    sm = api.app.state.sessionmaker
    with sm() as d:
        other = accounts.create(d, "other@example.com", "Other", "password", "user", password="another horse battery",
                                approved_by="owner")
        _, theirs = pat.create(d, other, "theirs", instance="default")
    assert [t["name"] for t in get(api, "/api/tokens").json()["tokens"]] == ["mine"]        # theirs is not listed
    r = post(api, f"/api/tokens/{theirs.id}.revoke")
    assert r.status == 404
    with sm() as d:
        assert [t.status for t in pat.list_for(d, d.get(Account, other.id))] == ["active"]
    r = post(api, f"/api/tokens/{mine['summary']['id']}.revoke")
    assert r.status == 200 and r.json()["summary"]["status"] == "revoked"
    assert r.json()["summary"]["revoked_by"] == "pat"
    assert post(api, f"/api/tokens/{mine['summary']['id']}.revoke").status == 404       # again
    assert post(api, "/api/tokens/not-a-uuid.revoke").status == 400


def test_writes_need_the_csrf_header_and_json(api):
    for ctype in ("application/x-www-form-urlencoded", "text/plain", "multipart/form-data; b=x"):
        h = write_headers(api, **{"Content-Type": ctype})
        assert request(api.port, "POST", "/api/tokens.create", h, "name=x").status == 403
    h = write_headers(api)
    del h[CSRF]
    assert request(api.port, "POST", "/api/tokens.create", h, '{"name": "x"}').status == 403
    assert get(api, "/api/tokens").json()["tokens"] == []
    anon = request(api.port, "GET", "/api/tokens")
    assert anon.status == 401


def test_tokens_page_is_a_page_with_nonced_scripts(api):
    r = get(api, "/settings/tokens")
    assert r.status == 200 and "tokens.js" in r.text
    nonce = re.search(r"nonce-([A-Za-z0-9+/=_-]+)", r.header("Content-Security-Policy") or "").group(1)
    scripts = re.findall(r"<script\b[^>]*>", r.text)
    assert scripts and all(f'nonce="{nonce}"' in s for s in scripts)


def test_tokens_in_a_browser(page, f):
    p = app_server(f.root, f.env)
    try:
        open_app(page, p, "/settings/tokens")
        page.wait_for_selector("#tk-name")
        page.fill("#tk-name", "browser token")
        page.fill("#tk-days", "5")
        page.click("#tk-create")
        token = page.wait_for_selector("#tk-token").input_value()
        assert token.startswith("dkp_default_")
        page.wait_for_selector(".tk-table td:text('browser token')")
        page.reload()
        page.wait_for_selector(".tk-table td:text('browser token')")
        assert page.query_selector("#tk-token") is None                        # shown once
        assert token not in page.content()
        page.click("button[aria-label='Revoke browser token']")
        page.wait_for_selector(".tk-table td:text('revoked by pat')")
        assert page.query_selector("button[aria-label='Revoke browser token']") is None
        page.goto(p.url + "/settings")
        page.wait_for_selector("a[href='/settings/tokens']")
    finally:
        p.stop()
