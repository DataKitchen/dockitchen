"""0.6.2 G, your own voice, on a server: each account keeps a favorite voice (`GET/POST /api/me/voice`, 0012 adds the
column), a document the person starts (New document page, MCP `new_document`) is written in the voice they pick,
else their favorite, else the template's; a template with `voice_locked: true` refuses another voice. The engine half:
tests/test_own_voice.py."""
from __future__ import annotations

import shutil

import pytest
import yaml
from sqlalchemy import create_engine, text, update

from app.http import Live, get, post, sign_in_raw
from dockitchen import portable
from dockitchen.server import dbupgrade
from dockitchen.server.models import Account
from server.mcp_helpers import Raw, token_for

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")


@pytest.fixture
def s(served):
    s = served()
    root = s["cfg"].workspace
    for name in ("mine", "other"):
        d = root / "org" / "personas" / "writers" / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"# {name.capitalize()} voice\n\n{name} rules\n")
    return s


def signed_in(s) -> Live:
    cookies, csrf = sign_in_raw(s["port"])
    return Live(s["port"], cookies, csrf, s["cfg"].workspace, None, s)


def state(s, doc) -> dict:
    f = next(s["cfg"].workspace.rglob(f"{doc}/state.yaml"))
    return yaml.safe_load(f.read_text()) or {}


def lock(s, template="post"):
    f = s["cfg"].workspace / "org" / "templates" / template / "template.yaml"
    t = yaml.safe_load(f.read_text())
    t["voice_locked"] = True
    f.write_text(yaml.safe_dump(t, sort_keys=False))


def test_favorite_voice_is_set_read_and_cleared(s):
    app = signed_in(s)
    r = get(app, "/api/me/voice")
    assert r.status == 200 and r.json()["voice"] is None and r.json()["account"] is True
    names = [v["name"] for v in r.json()["voices"]]
    assert {"writers/house", "writers/mine", "writers/other"} <= set(names)
    assert {"name": "writers/mine", "label": "Mine voice"} in r.json()["voices"]
    assert post(app, "/api/me/voice", {"voice": "writers/mine"}).json() == {"voice": "writers/mine"}
    assert get(app, "/api/me/voice").json()["voice"] == "writers/mine"
    for bad in ({}, {"voice": "writers/nobody"}, {"voice": "../x"}, {"voice": 3}):
        assert post(app, "/api/me/voice", bad).status == 400, bad
    assert get(app, "/api/me/voice").json()["voice"] == "writers/mine"
    assert post(app, "/api/me/voice", {"voice": None}).json() == {"voice": None}
    assert get(app, "/api/me/voice").json()["voice"] is None


def test_start_uses_picked_then_favorite_then_template(s):
    app = signed_in(s)
    inputs = {"title": "One", "audience": "devs"}
    r = post(app, "/api/templates/post/start", {"inputs": inputs, "voice": "writers/other"})
    assert r.status == 200, r.body
    assert state(s, r.json()["doc"])["voice"] == "writers/other"
    assert state(s, r.json()["doc"])["voice_from"] == "document"
    r = post(app, "/api/templates/post/start", {"inputs": {**inputs, "title": "Two"}})
    assert "voice" not in state(s, r.json()["doc"])                       # no favorite: the template's
    post(app, "/api/me/voice", {"voice": "writers/mine"})
    r = post(app, "/api/templates/post/start", {"inputs": {**inputs, "title": "Three"}})
    assert state(s, r.json()["doc"])["voice"] == "writers/mine"
    assert state(s, r.json()["doc"])["voice_from"] == "favorite"
    assert post(app, "/api/templates/post/start", {"inputs": inputs, "voice": "writers/nobody"}).status == 400


def test_locked_template_says_so_and_refuses_another_voice(s):
    lock(s)
    app = signed_in(s)
    one = get(app, "/api/templates/post").json()
    assert one["voice"] == "writers/house" and one["voice_locked"] is True
    listed = {t["name"]: t for t in get(app, "/api/templates").json()["templates"]}
    assert listed["notes"]["voice_locked"] is False
    r = post(app, "/api/templates/post/start", {"inputs": {"title": "L", "audience": "x"}, "voice": "writers/mine"})
    assert r.status == 400 and "locks its voice" in r.json()["error"]
    post(app, "/api/me/voice", {"voice": "writers/mine"})
    r = post(app, "/api/templates/post/start", {"inputs": {"title": "L2", "audience": "x"}})
    assert r.status == 200 and "voice" not in state(s, r.json()["doc"])    # the favorite is passed over


def test_mcp_new_document_takes_a_voice_and_the_favorite(s):
    with s["app"].state.sessionmaker() as d:
        d.execute(update(Account).where(Account.id == s["owner"].id).values(voice="writers/mine"))
        d.commit()
    raw = Raw(s["url"], token_for(s))
    raw.initialize()
    try:
        out = raw.tool("new_document", doc="by-mcp", template="post",
                       inputs={"title": "M", "audience": "x"})["structuredContent"]
        assert "error" not in out, out
        assert state(s, "by-mcp")["voice"] == "writers/mine" and state(s, "by-mcp")["voice_from"] == "favorite"
        out = raw.tool("new_document", doc="by-mcp-2", template="post", inputs={"title": "M", "audience": "x"},
                       voice="writers/other")["structuredContent"]
        assert "error" not in out, out
        assert state(s, "by-mcp-2")["voice"] == "writers/other"
        assert "error" in raw.tool("new_document", doc="by-mcp-3", template="post", inputs={"title": "M"},
                                   voice="nope")["structuredContent"]
    finally:
        raw.close()


def test_voice_migration_on_existing_db(pg, tmp_path):
    """An account made at 0011 survives 0012 with no favorite voice."""
    engine = create_engine(pg)
    try:
        for f in sorted(dbupgrade.SCRIPTS.glob("*.sql")):
            if int(f.name[:4]) <= 11:
                shutil.copy(f, tmp_path / f.name)
        assert dbupgrade.upgrade(engine, tmp_path) == 11
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO account (id, user_id, email, name, method, role, state, password_hash) "
                              "VALUES (gen_random_uuid(), 'owner', 'owner@example.com', 'Owner', 'password', 'admin', "
                              "'active', 'h')"))
        assert dbupgrade.upgrade(engine) >= 12
        with engine.connect() as conn:
            row = conn.execute(text("SELECT user_id, password_hash, voice FROM account")).one()
        assert tuple(row) == ("owner", "h", None)
    finally:
        engine.dispose()
