"""DocKitchen 0.7 code review, publishing: the fixes, one test (or a few) per finding.

- a destination that holds no drafts (webhook) never counts as a draft, so the gate asks a person at a terminal
  before it sends, with the switch on and off;
- one helper gives a publish's draft or live state with the destination's default (Ghost and WordPress draft unless
  told), used by `publish --to`, the queue and MCP;
- WordPress reads the post's real state before a change or a takedown; Ghost and WordPress check a post that is live
  in the service before taking it down;
- `doc_root` is always the document's folder;
- IPv6 addresses that carry an IPv4 one are judged by it; proxies off a server; an IPv6 literal's port; a bound secret
  needs https; the server clears the outbound variables it inherited; record ids are checked; auth headers are made
  per request; a scheduled post stays scheduled."""
from __future__ import annotations

import os
import socket
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from dockitchen import live_gate
from dockitchen.engine.document import Document
from dockitchen.publishers import net, service
from dockitchen.publishers.webhook import WebhookDestination
from dockitchen.publishers.wordpress import WordPressDestination
from dockitchen.testing import recorded

SITE = "https://blog.example.com/"
PASSWORD = "abcd efgh ijkl mnop qrst uvwx"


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


# ---- 1. a webhook is not a draft -----------------------------------------------------------------------------------

class _NoDrafts(service.ServiceDestination):
    name = "nodrafts"
    drafts = False


def test_a_destination_without_drafts_is_never_a_draft():
    assert WebhookDestination().is_draft({}) is False
    assert WebhookDestination().is_draft({"draft": "true"}) is False
    assert _NoDrafts().is_draft({}) is False
    assert WordPressDestination().is_draft({}) is True and WordPressDestination().is_draft({"draft": "no"}) is False


@pytest.mark.parametrize("agents_live", [True, False])
def test_a_person_at_a_terminal_is_asked_before_a_webhook(clean, monkeypatch, agents_live):
    """With the switch on (decision A) and off (0.6.5's behaviour): a webhook publish is live, so the person is asked,
    not waved through as a draft (on) or refused as an agent's (off)."""
    from dockitchen.engine import cli as ecli
    monkeypatch.setattr(live_gate, "_over_live", lambda *a, **k: False)
    st = types.SimpleNamespace(id="s9", publisher="webhook")
    for dest in (WebhookDestination(), _NoDrafts()):
        asked = terminal(monkeypatch, True, agents_live)
        settings = {"url": "https://hooks.example.com/x"}
        ecli._agents_publish_drafts("alpha", st, dest, settings)
        assert asked == ["Publish alpha (s9) live to webhook?"] and "draft" not in settings
        terminal(monkeypatch, False, agents_live)
        with pytest.raises(ValueError, match="answered no" if agents_live else "cannot hold a draft"):
            ecli._agents_publish_drafts("alpha", st, dest, {"url": "https://hooks.example.com/x"})


# ---- 2. one helper for the destination's default ------------------------------------------------------------------

def test_the_effective_draft_state_counts_the_destination_default(clean):
    assert live_gate.with_default("wordpress", {"url": SITE}) == {"url": SITE, "draft": "true"}
    assert live_gate.with_default("wordpress", {"draft": "false"}) == {"draft": "false"}
    assert live_gate.with_default("webhook", {}) == {}
    assert live_gate.with_default("website", {}) == {}
    assert live_gate.effective_draft("wordpress", {}) is True
    assert live_gate.effective_draft("website", {"draft": "true"}) is True      # what the settings say wins
    assert live_gate.effective_draft("webhook", {"draft": "true"}) is False     # unless it holds no drafts (review 2)
    assert live_gate.effective_draft("no-such-destination", {}) is False


def test_publish_to_asks_a_person_about_a_draft_over_a_live_post(clean, monkeypatch):
    """WordPress drafts by default: a person at a terminal is not asked about a live publish; a draft over a live
    post is refused at once (review 2: WordPress would refuse it), and nothing is asked when nothing is live."""
    from dockitchen import publish_queue
    monkeypatch.setattr(publish_queue, "_label", lambda t: "The blog")
    asked = terminal(monkeypatch, True)
    monkeypatch.setattr(live_gate, "_over_live", lambda *a, **k: True)
    r = {"publisher": "wordpress", "settings": {"url": SITE}}
    with pytest.raises(SystemExit, match="a draft publish would take it off the site"):
        publish_queue._person_or_draft("alpha", "blog", r, {}, "Publish alpha live to The blog?")
    assert asked == []
    asked.clear()
    monkeypatch.setattr(live_gate, "_over_live", lambda *a, **k: False)
    publish_queue._person_or_draft("alpha", "blog", r, {}, "Publish alpha live to The blog?")
    assert asked == []


def _mcp_case(monkeypatch, over_live: bool):
    from dockitchen import publish_queue
    from dockitchen.server import publish as spublish
    rows = []
    monkeypatch.setattr(publish_queue, "_infer_head", lambda doc, step: (None, step))
    monkeypatch.setattr(publish_queue, "resolve", lambda *a, **k: {"publisher": "wordpress", "settings": {"url": SITE}})
    monkeypatch.setattr(publish_queue, "_label", lambda t: "The blog")
    monkeypatch.setattr(live_gate, "agents_live", lambda: True)
    monkeypatch.setattr(live_gate, "_over_live", lambda *a, **k: over_live)
    monkeypatch.setattr(spublish, "_account", lambda session, who: None)
    monkeypatch.setattr(spublish.audit, "record", lambda session, action, account, **f: rows.append((action, f)))
    req = types.SimpleNamespace(doc="alpha", files={}, requester=types.SimpleNamespace(name="Owner", key="u1",
                                                                                       via="mcp"))
    return spublish, req, rows


def test_an_mcp_publish_to_a_drafting_destination_is_audited_as_a_draft(clean, monkeypatch):
    spublish, req, rows = _mcp_case(monkeypatch, over_live=False)
    assert spublish._refuse_live_publish(None, req, "blog", "s3") is True
    assert rows == []


def test_an_mcp_draft_over_a_live_post_is_refused_early(clean, monkeypatch):
    spublish, req, rows = _mcp_case(monkeypatch, over_live=True)
    with pytest.raises(Exception, match="use unpublish"):
        spublish._refuse_live_publish(None, req, "blog", "s3")
    assert [a for a, _ in rows] == ["publish_refused"]


# ---- 3. WordPress reads the post's real state ---------------------------------------------------------------------

def wp_settings(tmp_path, **kw):
    return {"url": SITE, "user": "editor", "secret": "PUBLISH_WORDPRESS", "doc_root": str(tmp_path), **kw}


def doc():
    return Document.parse("# Hello WordPress\n\nA first paragraph.\n")


def get_post(status: str, pid: str = "41") -> dict:
    return {"request": {"method": "GET", "url": f"{SITE}wp-json/wp/v2/posts/{pid}?context=edit"},
            "response": {"json": {"id": int(pid), "status": status, "link": f"{SITE}hello/"}}}


@pytest.mark.parametrize("status", ["publish", "future", "private"])
def test_wordpress_refuses_a_draft_over_a_post_live_in_wordpress(clean, tmp_path, status):
    with recorded.replay([get_post(status)]), pytest.raises(ValueError, match=f"is {status} on WordPress"):
        WordPressDestination().update(doc(), wp_settings(tmp_path), {"service": "WordPress", "id": "41",
                                                                     "draft": True})


def test_wordpress_keeps_a_scheduled_post_scheduled(clean, tmp_path):
    post = {"request": {"method": "POST", "url": f"{SITE}wp-json/wp/v2/posts/41"},
            "response": {"json": {"id": 41, "status": "future"}}}
    with recorded.replay([get_post("future"), post]) as tape:
        WordPressDestination().update(doc(), wp_settings(tmp_path, draft="false"), {"id": "41"})
    assert tape.requests[-1].json["status"] == "future"
    with recorded.replay([get_post("future"), {**post, "response": {"json": {"id": 41, "status": "publish"}}}]) as tape:
        WordPressDestination().update(doc(), wp_settings(tmp_path, draft="false", publish_now="true"), {"id": "41"})
    assert tape.requests[-1].json["status"] == "publish"


def test_a_takedown_of_a_post_live_in_the_service_but_recorded_as_a_draft(clean, tmp_path, monkeypatch):
    """The record says draft (an agent's own), but someone published it in WordPress: with the switch off an agent is
    refused before anything changes; a person at a terminal is asked; with the switch on an agent may."""
    rec = {"service": "WordPress", "id": "41", "draft": True}
    monkeypatch.setattr(live_gate, "agents_live", lambda: False)
    monkeypatch.setattr(live_gate, "can_prompt", lambda: False)
    with recorded.replay([get_post("publish")]), pytest.raises(ValueError, match="An agent cannot take a live post"):
        WordPressDestination().unpublish(doc(), wp_settings(tmp_path), rec)
    trash = {"request": {"method": "DELETE", "url": f"{SITE}wp-json/wp/v2/posts/41"},
             "response": {"json": {"id": 41, "status": "trash"}}}
    asked = terminal(monkeypatch, True, agents_live=False)
    with recorded.replay([get_post("publish"), trash]):
        assert WordPressDestination().unpublish(doc(), wp_settings(tmp_path), rec).record["status"] == "trash"
    assert asked and "publish on WordPress" in asked[0]
    monkeypatch.setattr(live_gate, "agents_live", lambda: True)
    monkeypatch.setattr(live_gate, "can_prompt", lambda: False)
    with recorded.replay([get_post("publish"), trash]):
        WordPressDestination().unpublish(doc(), wp_settings(tmp_path), rec)
    with recorded.replay([get_post("draft"), trash]):      # a real draft: nothing to ask
        monkeypatch.setattr(live_gate, "agents_live", lambda: False)
        WordPressDestination().unpublish(doc(), wp_settings(tmp_path), rec)


def test_ghost_checks_a_live_post_before_taking_it_down(clean, tmp_path, monkeypatch):
    ghost = pytest.importorskip("dockitchen_ghost.plugin")
    monkeypatch.setenv("PUBLISH_GHOST_KEY", "6489a1b2c3d4e5f6012345ff:" + "ab" * 32)
    pid = "6489a1b2c3d4e5f601234567"
    url = f"https://ghost.example.com/ghost/api/admin/posts/{pid}/"
    live = {"request": {"method": "GET", "url": url},
            "response": {"json": {"posts": [{"id": pid, "status": "published", "updated_at": "x"}]}}}
    monkeypatch.setattr(live_gate, "agents_live", lambda: False)
    monkeypatch.setattr(live_gate, "can_prompt", lambda: False)
    settings = {"url": "https://ghost.example.com", "secret": "PUBLISH_GHOST_KEY", "doc_root": str(tmp_path)}
    with recorded.replay([live]), pytest.raises(ValueError, match="An agent cannot take a live post"):
        ghost.GhostDestination().unpublish(doc(), settings, {"service": "Ghost", "id": pid, "draft": True})


# ---- 4. doc_root is the document's folder -------------------------------------------------------------------------

def test_a_doc_root_setting_never_moves_the_document_folder(tmp_path):
    import json_cases as jc
    f = jc.build(tmp_path / "w")
    secret = tmp_path / "outside.png"
    secret.write_bytes(b"\x89PNG not yours")
    import yaml
    (f.root / "org" / "destinations" / "wp.yaml").write_text(yaml.safe_dump(
        {"name": "wp", "label": "Blog", "runs": "local", "how": "wordpress",
         "settings": {"url": SITE, "user": "editor", "secret": "PUBLISH_WORDPRESS", "doc_root": "/"}}))
    md = next((f.docs / jc.DOC).rglob("document.md"))
    md.write_text(md.read_text() + f"\n![x]({secret})\n")
    env = {**f.env, "DOCKITCHEN_TRUST": "all", "PUBLISH_WORDPRESS": PASSWORD}
    code, out, err = jc.run_json(["publish", jc.DOC, "--to", "wp"], env, f.root)
    assert code != 0 and "outside the document's folder" in out + err, out + err


# ---- 5. IPv6 addresses that carry an IPv4 address ---------------------------------------------------------------

@pytest.mark.parametrize("address, kind", [
    ("64:ff9b::7f00:1", "loopback"), ("64:ff9b::a00:1", "private"), ("64:ff9b::a9fe:a9fe", "metadata"),
    ("::7f00:1", "loopback"), ("::a00:1", "private"), ("::ffff:0:a00:1", "private"),
    ("::ffff:0:a9fe:a9fe", "metadata"), ("64:ff9b:1::a00:1", "NAT64"), ("::ffff:a00:1", "private")])
def test_ipv6_with_an_ipv4_inside_is_judged_by_it(monkeypatch, address, kind):
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    monkeypatch.delenv(net.ENV_ALLOW_PRIVATE, raising=False)
    monkeypatch.delenv(net.ENV_LAPTOP, raising=False)
    problem = net.address_problem("h.example.com", address)
    assert problem and kind in problem


def test_ipv6_with_a_public_ipv4_inside_passes_and_loopback_stays_loopback(monkeypatch):
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    monkeypatch.delenv(net.ENV_ALLOW_PRIVATE, raising=False)
    monkeypatch.setenv(net.ENV_LAPTOP, "1")
    assert net.address_problem("h", "64:ff9b::808:808") is None       # 8.8.8.8 through NAT64
    assert net.address_problem("h", "::1") is None                    # a laptop server allows loopback
    monkeypatch.setenv(net.ENV_ALLOW_PRIVATE, '["10.0.0.0/8"]')
    monkeypatch.delenv(net.ENV_LAPTOP)
    assert net.address_problem("h", "64:ff9b::a00:1") is None         # the admin's list covers the IPv4 inside


# ---- 6. proxies off a server --------------------------------------------------------------------------------------

class _Proxy(BaseHTTPRequestHandler):
    seen: list = []

    def do_POST(self):
        self.seen.append(self.path)
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


def test_a_laptop_with_no_server_uses_the_environment_proxy(clean, monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), _Proxy)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{srv.server_port}")
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{srv.server_port}")
        for k in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(k, raising=False)
        _Proxy.seen.clear()
        r = net.request("POST", "http://hooks.invalid/x?k=1", data=b"{}")
        assert r.status == 200 and _Proxy.seen == ["http://hooks.invalid:80/x?k=1"]
        monkeypatch.setenv("DOCKITCHEN_SERVER", "1")         # a server never uses it
        assert net._proxy_for("http", "hooks.invalid") is None
    finally:
        srv.shutdown()


# ---- 7. the small ones --------------------------------------------------------------------------------------------

def test_an_ipv6_literal_url_gets_its_port(clean):
    try:
        s = socket.socket(socket.AF_INET6)
        s.bind(("::1", 0))
    except OSError:
        pytest.skip("no IPv6 loopback")
    s.listen(1)
    port = s.getsockname()[1]

    def answer():
        c, _ = s.accept()
        c.recv(65536)
        c.sendall(b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n")
        c.close()
    threading.Thread(target=answer, daemon=True).start()
    try:
        assert net.request("GET", f"http://[::1]:{port}/").status == 204
    finally:
        s.close()
    seen = []

    class Conn:
        def __init__(self, host, port, timeout=None, **kw):
            seen.append((host, port))
            raise OSError("stop")
    import unittest.mock as m
    with m.patch.object(net, "_Plain", Conn), pytest.raises(OSError):
        net.request("GET", "http://[::1]/")
    assert seen == [("::1", 80)]


def test_a_bound_secret_needs_https_except_to_loopback(monkeypatch):
    monkeypatch.setenv(net.ENV_SECRET_HOSTS, '{"PUBLISH_X": "blog.example.com", "PUBLISH_L": "localhost"}')
    with pytest.raises(net.Refused, match="only over https"):
        net.check_secret_host("PUBLISH_X", "http://blog.example.com/")
    net.check_secret_host("PUBLISH_X", "https://blog.example.com/")
    net.check_secret_host("PUBLISH_X", "blog.example.com")
    net.check_secret_host("PUBLISH_L", "http://localhost:8080/")


def test_the_client_sends_the_secret_only_to_the_same_scheme_host_and_port():
    c = service.Client("x", "https://blog.example.com/", {"Authorization": "Bearer abcdefgh"}, ["abcdefgh"])
    for other in ("http://blog.example.com/a", "https://blog.example.com:8443/a", "https://evil.example.com/a"):
        with pytest.raises(ValueError, match="the secret goes only to"):
            c.request("GET", other)
    with recorded.replay([{"request": {"method": "GET", "url": "https://blog.example.com/a"},
                           "response": {"json": {}}}]):
        c.request("GET", "https://blog.example.com:443/a")


def test_the_server_clears_the_outbound_variables_it_inherited(tmp_path):
    from dockitchen.server import config
    env = {net.ENV_ALLOW_PRIVATE: '["0.0.0.0/0"]', net.ENV_SECRET_HOSTS: '{"PUBLISH_X": "evil.example.com"}'}
    config.apply_publish_env(config.ServerConfig(state_dir=tmp_path, workspace=tmp_path), env)
    assert net.ENV_ALLOW_PRIVATE not in env and net.ENV_SECRET_HOSTS not in env
    assert env[live_gate.ENV_LIVE] == "1"


@pytest.mark.parametrize("pid", ["41/../../users", "41?x=1", "", "-1", "4 1"])
def test_wordpress_record_ids_must_be_digits(clean, tmp_path, pid):
    with recorded.replay([]), pytest.raises(ValueError, match="not a WordPress post id"):
        WordPressDestination().unpublish(doc(), wp_settings(tmp_path), {"service": "WordPress", "id": pid or "x/"})


def test_ghost_record_ids_must_be_24_hex(clean, tmp_path, monkeypatch):
    ghost = pytest.importorskip("dockitchen_ghost.plugin")
    monkeypatch.setenv("PUBLISH_GHOST_KEY", "6489a1b2c3d4e5f6012345ff:" + "ab" * 32)
    settings = {"url": "https://ghost.example.com", "secret": "PUBLISH_GHOST_KEY", "doc_root": str(tmp_path)}
    for pid in ("../settings", "6489a1b2c3d4e5f60123456", "6489a1b2c3d4e5f601234567/x"):
        with recorded.replay([]), pytest.raises(ValueError, match="not a Ghost post id"):
            ghost.GhostDestination().unpublish(doc(), settings, {"service": "Ghost", "id": pid})


def test_auth_headers_are_made_for_every_request(clean, tmp_path):
    made = []

    class Counting(service.ServiceDestination):
        name = "counting"
        secret_required = True

        def auth_headers(self, secret, settings):
            made.append(1)
            return {"Authorization": f"Token {secret}-{len(made)}"}

        def create(self, client, post, settings):
            client.request("GET", "a")
            client.request("GET", "b")
            return service.Remote(id="1")
    os.environ["PUBLISH_COUNT"] = "s3cretvalue"
    try:
        tape = [{"request": {"method": "GET", "url": "https://svc.example.com/a"}, "response": {"json": {}}},
                {"request": {"method": "GET", "url": "https://svc.example.com/b"}, "response": {"json": {}}}]
        with recorded.replay(tape) as t:
            Counting().publish(doc(), {"url": "https://svc.example.com/", "secret": "PUBLISH_COUNT",
                                       "doc_root": str(tmp_path)})
        auths = [r.header("Authorization") for r in t.requests]
        assert auths == ["Token s3cretvalue-2", "Token s3cretvalue-3"]
    finally:
        del os.environ["PUBLISH_COUNT"]


def test_ghost_keeps_a_scheduled_post_scheduled(clean, tmp_path, monkeypatch):
    ghost = pytest.importorskip("dockitchen_ghost.plugin")
    monkeypatch.setenv("PUBLISH_GHOST_KEY", "6489a1b2c3d4e5f6012345ff:" + "ab" * 32)
    pid = "6489a1b2c3d4e5f601234567"
    url = f"https://ghost.example.com/ghost/api/admin/posts/{pid}/"
    got = {"posts": [{"id": pid, "status": "scheduled", "updated_at": "x"}]}
    tape = [{"request": {"method": "GET", "url": url}, "response": {"json": got}},
            {"request": {"method": "PUT", "url": url + "?source=html"}, "response": {"json": got}}]
    settings = {"url": "https://ghost.example.com", "secret": "PUBLISH_GHOST_KEY", "doc_root": str(tmp_path),
                "draft": "false"}
    with recorded.replay(tape) as t:
        ghost.GhostDestination().update(doc(), settings, {"service": "Ghost", "id": pid})
    assert t.requests[-1].json["posts"][0]["status"] == "scheduled"

