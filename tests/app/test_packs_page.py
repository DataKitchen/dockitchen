"""The Packs page's API (0.7, P13) on a running server, with packs from local bare repos (no network): preview then
add, Update available and its diff, Remove listing the documents that used it, an agent's request approved or
declined by a person, and an audit row for each change."""
from __future__ import annotations

import pytest
from sqlalchemy import select

import json_cases as jc
from dockitchen import packs, workspace
from dockitchen.server.models import AuditRecord

from .http import get, post, running


@pytest.fixture
def f(tmp_path, monkeypatch) -> jc.Fixture:
    fx = jc.build(tmp_path)
    for k, v in fx.env.items():
        monkeypatch.setenv(k, v)
    for k in jc.UNSET:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("DOCKITCHEN_AGENT", raising=False)
    workspace._load.cache_clear()
    return fx


@pytest.fixture
def api(f):
    # A server that is not in laptop mode takes packs only from trusted indexes (0.7): the admin lets the local test
    # repo through, as `packs: allow_urls:` would
    with running(f.root, pack_urls=(str(f.root.parent / "seo.git"),)) as app:
        yield app


def as_agent(f, *argv) -> tuple[int, dict, str]:
    """`dockitchen <argv> --json` as a command an MCP agent caused (Requested-by `(mcp)`, the client's name)."""
    import json
    import os
    import subprocess
    import sys
    env = {**os.environ, **f.env, "DOCKITCHEN_REQUESTED_BY": "Pat Person <pat@example.com> (mcp)",
           "DOCKITCHEN_AGENT": "claude-code"}
    env.pop("DOCKITCHEN_SERVER", None)      # the packs come from local folders here, which a server's agent may not name
    p = subprocess.run([sys.executable, "-m", "dockitchen", *map(str, argv), "--json"], cwd=f.root, env=env,
                       capture_output=True, text=True, encoding="utf-8")
    return p.returncode, json.loads(p.stdout), p.stderr


def audit_rows(app, action: str) -> list[dict]:
    with app.app.state.sessionmaker() as d:
        return [r.fields for r in d.scalars(select(AuditRecord).where(AuditRecord.action == action))]


def test_add_update_remove_and_audit(api, f):
    repo = jc._pack_repo(f, "v1", "v2")
    data = get(api, "/api/packs").json()
    assert data == {"packs": [], "requests": [], "can_change": True}
    r = post(api, "/api/packs/preview", {"source": str(repo), "ref": "v1"})
    assert r.status == 200, r.text
    pv = r.json()["preview"]
    assert pv["name"] == "seo" and pv["adds"] == ["seo:reviewers/seo-editor"] and pv["ref"] == "v1"
    assert any("not from an index" in w for w in pv["warnings"])
    assert packs.installed() == {}                                  # a preview changes nothing
    bad = post(api, "/api/packs/add", {"source": str(repo), "ref": "v1", "name": "seo", "commit": "f" * 40})
    assert bad.status == 409 and "look again" in bad.json()["error"]
    assert post(api, "/api/packs/add", {"source": "-x", "ref": "v1", "name": "seo", "commit": "f" * 40}).status == 400
    r = post(api, "/api/packs/add", {"source": str(repo), "ref": "v1", "name": "seo", "commit": pv["commit"]})
    assert r.status == 200, r.text
    entry = r.json()["entry"]
    assert entry["commit"] == pv["commit"] and "<" in entry["approved_by"] and entry["requested_by"] == ""
    [row] = audit_rows(api, "pack_added")
    assert row["name"] == "seo" and row["commit"] == pv["commit"] and row["via"] == "app"
    ups = get(api, "/api/packs/updates").json()["updates"]
    assert ups == [{**ups[0], "name": "seo", "tag": "v1", "newest": "v2", "update": True}]
    r = get(api, "/api/packs/update?name=seo")
    up = r.json()["preview"]
    assert up["from_ref"] == "v1" and up["ref"] == "v2" and "+You review for search (v2)." in up["diff"]
    r = post(api, "/api/packs/update", {"name": "seo", "ref": "v2", "commit": up["commit"]})
    assert r.status == 200, r.text
    assert packs.installed()["seo"].tag == "v2"
    [row] = audit_rows(api, "pack_updated")
    assert row["from_tag"] == "v1" and row["tag"] == "v2"
    assert get(api, "/api/packs/update?name=seo").json() == {"up_to_date": True}
    (f.docs / jc.DOC / "recipe" / "packs" / "seo").mkdir(parents=True)
    assert get(api, "/api/packs").json()["packs"][0]["used_by"] == [jc.DOC]
    r = post(api, "/api/packs/remove", {"name": "seo"})
    assert r.status == 200 and r.json()["used_by"] == [jc.DOC]
    assert packs.installed() == {}
    [row] = audit_rows(api, "pack_removed")
    assert row["used_by"] == [jc.DOC] and row["name"] == "seo"
    for path in ("/settings/packs", "/static/pages/packs.js", "/static/pages/packs.css"):
        assert get(api, path).status == 200


def test_an_agents_request_waits_for_a_person(api, f):
    repo = jc._pack_repo(f, "v1")
    code, out, err = as_agent(f, "pack", "add", repo, "--yes")
    assert code == 2 and "can only ask" in out["error"]
    code, out, err = as_agent(f, "pack", "request", "add", repo)
    assert code == 0, err
    rec = out["request"]
    data = get(api, "/api/packs").json()
    assert [r["id"] for r in data["requests"]] == [rec["id"]] and packs.installed() == {}
    shown = get(api, f"/api/packs/request?id={rec['id']}").json()
    assert shown["request"]["requested_by"] == "claude-code (for Pat Person <pat@example.com>)"
    assert shown["preview"]["commit"] == rec["commit"] and shown["preview"]["adds"] == ["seo:reviewers/seo-editor"]
    assert get(api, "/api/packs/request?id=r20260101-000000-abcdef").status == 404
    r = post(api, "/api/packs/approve", {"id": rec["id"], "commit": rec["commit"]})
    assert r.status == 200, r.text
    e = packs.installed()["seo"]
    assert e.requested_by == rec["requested_by"] and e.approved_by and "Pat" not in e.approved_by
    [row] = audit_rows(api, "pack_added")
    assert row["requested_by"] == rec["requested_by"] and row["agent"] == "claude-code" and row["request"] == rec["id"]
    assert get(api, "/api/packs").json()["requests"] == []
    rec = as_agent(f, "pack", "request", "remove", "seo")[1]["request"]
    r = post(api, "/api/packs/decline", {"id": rec["id"]})
    assert r.status == 200 and "seo" in packs.installed()
    [row] = audit_rows(api, "pack_declined")
    assert row["pack_action"] == "remove" and row["requested_by"] == rec["requested_by"]
    assert post(api, "/api/packs/approve", {"id": rec["id"]}).status == 409          # gone


def test_a_server_refuses_a_pack_no_trusted_index_lists(f):
    """0.7 (decision C): without packs: allow_urls:, a server (not laptop mode) refuses a pack by plain URL."""
    repo = jc._pack_repo(f, "v1")
    with running(f.root) as app:
        r = post(app, "/api/packs/preview", {"source": str(repo), "ref": "v1"})
    assert r.status == 400 and "trusted index" in r.text
