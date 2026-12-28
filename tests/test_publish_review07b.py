"""DocKitchen 0.7's second code review, publishing: one test (or a few) per finding.

- B1: a post in a service is kept per destination, so a second WordPress or Ghost destination makes its own post and
  never changes the first one's; a record under the old key still serves the destination it names;
- M1: a destination that holds no drafts (a webhook) is live even when the settings say `draft: true`;
- M2: `--yes` answers the terminal's question with `publish: agents_live: false` too;
- M3: a live republish keeps a private WordPress post private (and an email-only Ghost post off the site);
- M4: a `plugins:` manifest that says `drafts: true` drafts by default;
- S1: a takedown refused (or a person's no) is `unpublish.Refused`; an MCP takedown of a post that is live in the
  service, though recorded as a draft, is audited as `unpublish_live_by_agent`, and one refused as `unpublish_refused`;
- S2: no "put this draft in its place?" question for WordPress or Ghost, whose `change` always refuses it."""
from __future__ import annotations

import json
import types

import pytest
import yaml

import json_cases as jc
from dockitchen import live_gate, unpublish
from dockitchen.engine.document import Document
from dockitchen.publishers import net, service
from dockitchen.publishers.wordpress import WordPressDestination
from dockitchen.testing import recorded
from tape_server import TapeServer

PASSWORD = "abcd efgh ijkl mnop qrst uvwx"
SITE = "https://blog.example.com/"
GHOST_KEY = "6489c0ffee00000000000001:" + "a1" * 32      # gitleaks:allow - a made-up test key


@pytest.fixture
def clean(monkeypatch):
    for k in (live_gate.ENV, live_gate.AGENT_ENV, live_gate.AGENT_FOR_ENV, live_gate.YES_ENV, live_gate.ENV_LIVE,
              "DOCKITCHEN_SERVER", "DOCKITCHEN_SERVER_JOB", net.ENV_SECRET_HOSTS, net.ENV_ALLOW_PRIVATE,
              net.ENV_LAPTOP):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PUBLISH_WORDPRESS", PASSWORD)
    monkeypatch.setattr(service, "SLEEP", lambda s: None)


def terminal(monkeypatch, answer: bool, agents_live: bool = True) -> list:
    asked = []
    monkeypatch.setattr(live_gate, "agents_live", lambda: agents_live)
    monkeypatch.setattr(live_gate, "can_prompt", lambda: True)
    monkeypatch.setattr(live_gate, "ask", lambda q: asked.append(q) or answer)
    return asked


def doc():
    return Document.parse("# Hello WordPress\n\nA first paragraph.\n")


def wp_settings(tmp_path, **kw):
    return {"url": SITE, "user": "editor", "secret": "PUBLISH_WORDPRESS", "doc_root": str(tmp_path), **kw}


# ---- B1: one post per destination ---------------------------------------------------------------------------------

def _run(f, env, *argv):
    code, out, err = jc.run_json([*argv, "--json"], env, f.root)
    return code, out + err


def _destination(f, name, how, url, **settings):
    (f.root / "org" / "destinations" / f"{name}.yaml").write_text(yaml.safe_dump(
        {"name": name, "label": name.upper(), "runs": "server-queue", "how": how,
         "settings": {"url": url, **settings}}))


def _published(f) -> dict:
    return json.loads((f.docs / jc.DOC / "published.json").read_text())


def _wp_post(srv, pid: int, status="draft"):
    return {"id": pid, "status": status, "slug": "alpha", "link": f"{srv.url}?p={pid}"}


def _wp_create(srv, pid):
    return {"request": {"method": "POST", "url": f"{srv.url}wp-json/wp/v2/posts"},
            "response": {"status": 201, "json": _wp_post(srv, pid)}}


def _wp_change(srv, pid):
    return [{"request": {"method": "GET", "url": f"{srv.url}wp-json/wp/v2/posts/{pid}?context=edit"},
             "response": {"json": _wp_post(srv, pid)}},
            {"request": {"method": "POST", "url": f"{srv.url}wp-json/wp/v2/posts/{pid}"},
             "response": {"json": _wp_post(srv, pid)}}]


def test_two_wordpress_destinations_each_keep_their_own_post(tmp_path):
    f = jc.build(tmp_path / "w")
    env = {**f.env, "DOCKITCHEN_TRUST": "all", "PUBLISH_WORDPRESS": PASSWORD}
    with TapeServer() as a, TapeServer() as b:
        _destination(f, "blog-a", "wordpress", a.url, user="editor", secret="PUBLISH_WORDPRESS")
        _destination(f, "blog-b", "wordpress", b.url, user="editor", secret="PUBLISH_WORDPRESS")
        a.tape.entries += [_wp_create(a, 41), *_wp_change(a, 41)]
        b.tape.entries += [_wp_create(b, 7),
                           {"request": {"method": "GET", "url": f"{b.url}wp-json/wp/v2/posts/7?context=edit"},
                            "response": {"json": _wp_post(b, 7)}},
                           {"request": {"method": "DELETE", "url": f"{b.url}wp-json/wp/v2/posts/7"},
                            "response": {"json": _wp_post(b, 7, "trash")}}]
        for argv in (("publish", jc.DOC, "--to", "blog-a"), ("publish", jc.DOC, "--to", "blog-b"),
                     ("publish", jc.DOC, "--to", "blog-a")):
            code, text = _run(f, env, *argv)
            assert code == 0, text
        recs = _published(f)
        assert {k: (v["target"], v["id"]) for k, v in recs.items() if v.get("service")} == {
            "wordpress:blog-a": ("blog-a", "41"), "wordpress:blog-b": ("blog-b", "7")}
        code, text = _run(f, env, "unpublish", jc.DOC, "--from", "blog-b")
        assert code == 0, text
        recs = _published(f)
        assert recs["wordpress:blog-b"].get("unpublished") and not recs["wordpress:blog-a"].get("unpublished")
        a.check()
        b.check()


def test_a_record_under_the_old_key_serves_only_the_destination_it_names(tmp_path):
    """A 0.7 pre-release record keyed `wordpress` (no `site:`): blog-a updates its post and the record moves to blog-a's
    key; blog-b makes a post of its own and never touches blog-a's."""
    f = jc.build(tmp_path / "w")
    env = {**f.env, "DOCKITCHEN_TRUST": "all", "PUBLISH_WORDPRESS": PASSWORD}
    with TapeServer() as a, TapeServer() as b:
        _destination(f, "blog-a", "wordpress", a.url, user="editor", secret="PUBLISH_WORDPRESS")
        _destination(f, "blog-b", "wordpress", b.url, user="editor", secret="PUBLISH_WORDPRESS")
        old = {"wordpress": {"kind": "service", "target": "blog-a", "step": "s1", "service": "WordPress", "id": "41",
                             "status": "draft", "draft": True, "slug": "alpha", "at": "2026-12-20T10:00+00:00"}}
        (f.docs / jc.DOC / "published.json").write_text(json.dumps(old))
        a.tape.entries += _wp_change(a, 41)
        b.tape.entries += [_wp_create(b, 7)]
        code, text = _run(f, env, "publish", jc.DOC, "--to", "blog-b")
        assert code == 0, text
        assert _published(f)["wordpress"]["id"] == "41"          # blog-a's record is left as it was
        code, text = _run(f, env, "publish", jc.DOC, "--to", "blog-a")
        assert code == 0, text
        recs = _published(f)
        assert "wordpress" not in recs
        assert recs["wordpress:blog-a"]["id"] == "41" and recs["wordpress:blog-b"]["id"] == "7"
        a.check()
        b.check()


def test_two_ghost_destinations_each_keep_their_own_post(tmp_path):
    pytest.importorskip("dockitchen_ghost")
    f = jc.build(tmp_path / "w")
    env = {**f.env, "DOCKITCHEN_TRUST": "all", "PUBLISH_GHOST_KEY": GHOST_KEY}
    ids = {"a": "6489a1b2c3d4e5f60123aaaa", "b": "6489a1b2c3d4e5f60123bbbb"}

    def post(srv, pid):
        return {"posts": [{"id": pid, "slug": "alpha", "status": "draft", "url": f"{srv.url}p/x/",
                           "updated_at": "2026-12-27T10:00:00.000Z"}]}

    with TapeServer() as a, TapeServer() as b:
        for name, srv in (("news-a", a), ("news-b", b)):
            _destination(f, name, "ghost", srv.url.rstrip("/"), secret="PUBLISH_GHOST_KEY")
        a.tape.entries += [
            {"request": {"method": "POST", "url": f"{a.url}ghost/api/admin/posts/?source=html"},
             "response": {"status": 201, "json": post(a, ids["a"])}},
            {"request": {"method": "GET", "url": f"{a.url}ghost/api/admin/posts/{ids['a']}/"},
             "response": {"json": post(a, ids["a"])}},
            {"request": {"method": "PUT", "url": f"{a.url}ghost/api/admin/posts/{ids['a']}/?source=html"},
             "response": {"json": post(a, ids["a"])}}]
        b.tape.entries += [
            {"request": {"method": "POST", "url": f"{b.url}ghost/api/admin/posts/?source=html"},
             "response": {"status": 201, "json": post(b, ids["b"])}}]
        for argv in (("publish", jc.DOC, "--to", "news-a"), ("publish", jc.DOC, "--to", "news-b"),
                     ("publish", jc.DOC, "--to", "news-a")):
            code, text = _run(f, env, *argv)
            assert code == 0, text
        recs = _published(f)
        assert {k: (v["target"], v["id"]) for k, v in recs.items() if v.get("service")} == {
            "ghost:news-a": ("news-a", ids["a"]), "ghost:news-b": ("news-b", ids["b"])}
        a.check()
        b.check()


def _recs(monkeypatch, recs: dict):
    monkeypatch.setattr(unpublish, "_read", lambda d: recs)


def test_the_live_check_and_the_lookup_name_the_destination(clean, monkeypatch):
    live_a = {"kind": "service", "target": "blog-a", "service": "WordPress", "id": "41", "draft": False}
    _recs(monkeypatch, {"wordpress": live_a})                      # the old key
    assert service.find("alpha", "wordpress", "blog-a", {}) == ("wordpress", live_a)
    assert service.find("alpha", "wordpress", "blog-b", {}) is None
    assert live_gate._over_live("alpha", "blog-a", "wordpress", {}) is True
    assert live_gate._over_live("alpha", "blog-b", "wordpress", {}) is False
    _recs(monkeypatch, {"wordpress:blog-a": live_a})               # the new key
    assert live_gate._over_live("alpha", "blog-a", "wordpress", {}) is True
    assert live_gate._over_live("alpha", "blog-b", "wordpress", {}) is False
    assert [k for k, _ in unpublish.entries("alpha", "blog-a", "wordpress", {})] == ["wordpress:blog-a"]
    assert unpublish.entries("alpha", "blog-b", "wordpress", {}) == []
    # `site:` does not change the key; a publish that names no destination keeps the publisher's
    assert service.key("wordpress", "blog-a", {"site": "main"}) == "wordpress:blog-a"
    assert service.key("wordpress", "wordpress", {}) == "wordpress"
    assert service.key("ghost", "news", {"head": "short"}) == "ghost:news@short"


def test_the_publish_box_shows_each_destination_its_own_publish(clean):
    from dockitchen.app.api import publish as apub
    history = [{"target": "wordpress:blog-a", "destination": "blog-a", "pending": False, "at": "2026-12-27T10:00"}]
    assert apub._published_at(history, "wordpress", None, "blog-a") == "2026-12-27T10:00"
    assert apub._published_at(history, "wordpress", None, "blog-b") is None


# ---- M1: no drafts, no draft --------------------------------------------------------------------------------------

def test_a_webhook_with_draft_true_is_live(clean, monkeypatch):
    from dockitchen.engine import cli as ecli
    from dockitchen.publishers.webhook import WebhookDestination
    assert live_gate.effective_draft("webhook", {"draft": "true"}) is False
    assert live_gate.effective_draft("webhook", {"draft": "true"}, WebhookDestination()) is False
    assert live_gate.effective_draft("wordpress", {"draft": "true"}) is True
    assert live_gate.effective_draft("no-such-destination", {"draft": "true"}) is True
    # at a terminal: asked, as for any live publish
    monkeypatch.setattr(live_gate, "_over_live", lambda *a, **k: False)
    asked = terminal(monkeypatch, True)
    st = types.SimpleNamespace(id="s9", publisher="webhook")
    ecli._agents_publish_drafts("alpha", st, WebhookDestination(), {"url": "https://hooks.example.com/x",
                                                                     "draft": "true"})
    assert asked == ["Publish alpha (s9) live to webhook?"]


def _mcp_case(monkeypatch, publisher: str, settings: dict, over_live: bool = False):
    from dockitchen import publish_queue
    from dockitchen.server import publish as spublish
    rows = []
    monkeypatch.setattr(publish_queue, "_infer_head", lambda doc, step: (None, step))
    monkeypatch.setattr(publish_queue, "resolve", lambda *a, **k: {"publisher": publisher, "settings": settings})
    monkeypatch.setattr(publish_queue, "_label", lambda t: "The target")
    monkeypatch.setattr(live_gate, "agents_live", lambda: True)
    monkeypatch.setattr(live_gate, "_over_live", lambda *a, **k: over_live)
    monkeypatch.setattr(spublish, "_account", lambda session, who: None)
    monkeypatch.setattr(spublish.audit, "record", lambda session, action, account, **f: rows.append((action, f)))
    req = types.SimpleNamespace(doc="alpha", files={}, requester=types.SimpleNamespace(name="Owner", key="u1",
                                                                                       via="mcp"))
    return spublish, req, rows


def test_an_mcp_webhook_publish_with_draft_true_is_audited_live(clean, monkeypatch):
    spublish, req, rows = _mcp_case(monkeypatch, "webhook", {"url": "https://hooks.example.com/x", "draft": "true"})
    assert spublish._refuse_live_publish(None, req, "hook", "s3") is False      # not a draft: publish_live_by_agent


# ---- M2: --yes with the switch off --------------------------------------------------------------------------------

def _no_question(q):
    raise AssertionError(f"asked {q!r} though --yes was given")


def test_yes_answers_for_a_publish_and_an_unpublish_with_the_switch_off(clean, monkeypatch):
    monkeypatch.setattr(live_gate, "agents_live", lambda: False)
    monkeypatch.setattr(live_gate, "can_prompt", lambda: True)
    monkeypatch.setattr(live_gate, "ask", _no_question)
    monkeypatch.setenv(live_gate.YES_ENV, "1")
    monkeypatch.setattr(live_gate, "_over_live", lambda *a, **k: False)
    assert live_gate.check("alpha", "web", "Web", "website", None, {}, "Publish alpha live to Web?") is True
    unpublish._person_for_a_live_post("alpha", "Web", [{"draft": False}])
    WordPressDestination().live_takedown({"draft": True}, "publish")
    # with no terminal, --yes is no person: an agent is still refused
    monkeypatch.setattr(live_gate, "can_prompt", lambda: False)
    with pytest.raises(unpublish.Refused):
        unpublish._person_for_a_live_post("alpha", "Web", [{"draft": False}])


# ---- M3: a private post stays private -----------------------------------------------------------------------------

def test_a_live_republish_keeps_a_private_wordpress_post_private(clean, tmp_path):
    get = {"request": {"method": "GET", "url": f"{SITE}wp-json/wp/v2/posts/41?context=edit"},
           "response": {"json": {"id": 41, "status": "private"}}}
    post = {"request": {"method": "POST", "url": f"{SITE}wp-json/wp/v2/posts/41"},
            "response": {"json": {"id": 41, "status": "private"}}}
    with recorded.replay([get, post]) as tape:
        WordPressDestination().update(doc(), wp_settings(tmp_path, draft="false"), {"id": "41"})
    assert tape.requests[-1].json["status"] == "private"
    with recorded.replay([get, {**post, "response": {"json": {"id": 41, "status": "publish"}}}]) as tape:
        WordPressDestination().update(doc(), wp_settings(tmp_path, draft="false", publish_now="true"), {"id": "41"})
    assert tape.requests[-1].json["status"] == "publish"


# ---- M4: a manifest's drafts: true drafts by default --------------------------------------------------------------

def test_a_manifest_destination_with_drafts_drafts_by_default(clean, monkeypatch):
    from dockitchen.plugins import registry
    monkeypatch.setattr(registry, "find", lambda kind, name: types.SimpleNamespace(
        obj={"name": name, "kind": "destination", "module": "plugin.py", "drafts": name == "ghost"}))
    assert live_gate.effective_draft("ghost", {}) is True
    assert live_gate.effective_draft("ghost", {"draft": "false"}) is False
    assert live_gate.effective_draft("plain", {}) is False
    spublish, req, rows = _mcp_case(monkeypatch, "ghost", {"url": "https://ghost.example.com"})
    monkeypatch.setattr(registry, "find", lambda kind, name: types.SimpleNamespace(
        obj={"name": name, "kind": "destination", "module": "plugin.py", "drafts": True}))
    assert spublish._refuse_live_publish(None, req, "news", "s3") is True        # audited as a draft


# ---- S1: takedowns refused the right way --------------------------------------------------------------------------

def _get(status):
    return {"request": {"method": "GET", "url": f"{SITE}wp-json/wp/v2/posts/41?context=edit"},
            "response": {"json": {"id": 41, "status": status}}}


def test_a_refused_takedown_is_unpublish_refused(clean, tmp_path, monkeypatch):
    rec = {"service": "WordPress", "id": "41", "draft": True}
    monkeypatch.setattr(live_gate, "agents_live", lambda: False)
    monkeypatch.setattr(live_gate, "can_prompt", lambda: False)
    with recorded.replay([_get("publish")]), pytest.raises(unpublish.Refused, match="An agent cannot take a live"):
        WordPressDestination().unpublish(doc(), wp_settings(tmp_path), rec)
    terminal(monkeypatch, False)                # a person's no at the terminal, the switch on
    with recorded.replay([_get("publish")]), pytest.raises(unpublish.Refused, match="answered no"):
        WordPressDestination().unpublish(doc(), wp_settings(tmp_path), rec)


def test_a_takedown_says_when_the_post_was_live_in_the_service(clean, tmp_path, monkeypatch):
    monkeypatch.setattr(live_gate, "agents_live", lambda: True)
    monkeypatch.setattr(live_gate, "can_prompt", lambda: False)
    trash = {"request": {"method": "DELETE", "url": f"{SITE}wp-json/wp/v2/posts/41"},
             "response": {"json": {"id": 41, "status": "trash"}}}
    with recorded.replay([_get("publish"), trash]):
        r = WordPressDestination().unpublish(doc(), wp_settings(tmp_path), {"id": "41", "draft": True}).record
    assert r["live_in_service"] == "publish"
    with recorded.replay([_get("draft"), trash]):
        r = WordPressDestination().unpublish(doc(), wp_settings(tmp_path), {"id": "41", "draft": True}).record
    assert "live_in_service" not in r


def _settled(tmp_path, monkeypatch, state, result, via="mcp"):
    from dockitchen.server import executor as ex
    rows = []
    monkeypatch.setattr(ex.audit, "record", lambda s, action, account, **f: rows.append((action, f)))
    d = tmp_path / "job"
    d.mkdir(exist_ok=True)
    (d / "result.json").write_text(json.dumps(result))
    row = types.SimpleNamespace(id="j1", tool="unpublish", via=via, doc="alpha", requester_id=None)
    job = {"calls": [["unpublish", "alpha", "--from=blog"]], "code": 2 if state == "failed" else 0}
    ex.Executor._audit_agent_unpublish(None, row, job, d, state)
    return rows


def test_the_server_audits_an_agents_takedown_by_what_the_service_said(tmp_path, monkeypatch):
    rows = _settled(tmp_path, monkeypatch, "done", {"record": {"status": "done", "live_in_service": "publish"}})
    assert [(a, f["target"], f["agent"]) for a, f in rows] == [("unpublish_live_by_agent", "blog", "mcp")]
    rows = _settled(tmp_path, monkeypatch, "failed", {"error": f"wordpress: the post is publish on WordPress. "
                                                               f"{live_gate.UNPUBLISH_REFUSED}", "code": 2})
    assert [(a, f["target"]) for a, f in rows] == [("unpublish_refused", "blog")]
    assert _settled(tmp_path, monkeypatch, "done", {"record": {"status": "done"}}) == []
    assert _settled(tmp_path, monkeypatch, "done", {"record": {"live_in_service": "publish"}}, via="app") == []


# ---- S2: no wasted question ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("agents_live", [True, False])
def test_no_question_about_a_draft_over_a_live_wordpress_post(clean, monkeypatch, agents_live):
    asked = terminal(monkeypatch, True, agents_live)
    monkeypatch.setattr(live_gate, "_over_live", lambda *a, **k: True)
    with pytest.raises(live_gate.Refused, match="a draft publish would take it off the site"):
        live_gate.check("alpha", "blog", "The blog", "wordpress", None, {"draft": "true"}, "Publish?")
    assert asked == []
    # a website destination can put a draft in a live page's place: asked, as before
    assert live_gate.check("alpha", "web", "Web", "website", None, {"draft": "true"}, "Publish?") is True
    assert asked == ["alpha is live on Web: put this draft in its place?"]
