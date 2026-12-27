"""The destination base (0.7 P3, publishers/service.py): secrets through keys.get_for, HTTP through net.request, image
uploads, a draft record kept in published.json, update and unpublish, rate limits, redacted errors. The webhook is
built on it (its own tests are in test_destinations.py and test_publish_net.py)."""
from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

import pytest
import yaml

import json_cases as jc
from dockitchen.engine.document import Document
from dockitchen.publishers import net, service
from dockitchen.publishers.service import Client, NotFound, Remote, ServiceDestination, ServiceError
from dockitchen.publishers.webhook import WebhookDestination
from fake_service import FakeService

FIXTURE = Path(__file__).parent / "fixtures" / "service" / "fakeblog.py"
TOKEN = "fakeblog-canary-value"


def _fakeblog():
    spec = importlib.util.spec_from_file_location("_fakeblog_fixture", FIXTURE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.FakeBlog


FakeBlog = _fakeblog()


@pytest.fixture
def svc(monkeypatch):
    s = FakeService()
    monkeypatch.setenv("PUBLISH_FAKEBLOG", TOKEN)
    for k in ("DOCKITCHEN_SERVER", "DOCKITCHEN_SERVER_JOB", net.ENV_SECRET_HOSTS, net.ENV_LAPTOP):
        monkeypatch.delenv(k, raising=False)
    waits = []
    monkeypatch.setattr(service, "SLEEP", waits.append)
    s.waits = waits
    yield s
    s.close()


@pytest.fixture
def doc_root(tmp_path):
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "hero.png").write_bytes(b"\x89PNG fake image bytes")
    return tmp_path


def make_doc(image="images/hero.png"):
    text = "# A title\n\nSome words.\n"
    if image:
        text += f"\n![A hero]({image})\n"
    return Document.parse(text + "\n## More\n\nThe end.\n")


def settings(svc, doc_root, **kw):
    return {"url": svc.url, "secret": "PUBLISH_FAKEBLOG", "doc_root": str(doc_root), **kw}


# -- validate and preview -------------------------------------------------------------------------------------------

def test_validate_checks_url_and_secret(monkeypatch):
    d = FakeBlog()
    assert d.validate({}) == ["fakeblog needs url: an http or https address",
                              "fakeblog needs secret: the name of the key that holds the blog's token"]
    assert d.validate({"url": "ftp://x/", "secret": ""})[1].startswith("fakeblog secret must be the name of a key")
    assert d.validate({"url": "https://blog.example.com/", "secret": "PUBLISH_X"}) == []
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    assert "refused on a server" in d.validate({"url": "https://blog.example.com/", "secret": "ANTHROPIC_API_KEY"})[0]
    monkeypatch.setenv(net.ENV_SECRET_HOSTS, json.dumps({"PUBLISH_X": "blog.example.com"}))
    assert d.validate({"url": "https://blog.example.com/", "secret": "PUBLISH_X"}) == []
    assert "is bound to blog.example.com" in d.validate({"url": "https://evil.example.net/", "secret": "PUBLISH_X"})[0]


def test_preview_and_dry_run_send_nothing(svc, doc_root):
    d = FakeBlog()
    line = d.preview(make_doc(), settings(svc, doc_root))
    assert "would publish 'A title' to Fake Blog" in line and "as a draft" in line and "uploads 1 image" in line
    assert "PUBLISH_FAKEBLOG" in line and TOKEN not in line
    assert d.publish(make_doc(), settings(svc, doc_root), dry_run=True).record == {}
    assert svc.seen == []


def test_contract_check_passes(monkeypatch):
    from dockitchen.plugins import registry
    from dockitchen.testing import contract
    registry.all_plugins("destination")                                 # the bundled ones registered first
    monkeypatch.setitem(registry._bundled, ("destination", "fakeblog"),
                        registry.Plugin("fakeblog", "destination", registry.API_VERSION, "bundled", FakeBlog))
    assert contract.check_destination("fakeblog") == []
    assert contract.check_destination("webhook") == []


# -- publish: a draft, its record, images ----------------------------------------------------------------------------

def test_publish_makes_a_draft_and_records_it(svc, doc_root):
    r = FakeBlog().publish(make_doc(), settings(svc, doc_root, tags="a, b"))
    posts = [s for s in svc.seen if s["path"] == "/api/posts"]
    assert len(posts) == 1 and posts[0]["auth"] == f"Bearer {TOKEN}"
    body = posts[0]["body"]
    assert body["status"] == "draft" and body["slug"] == "a-title" and body["tags"] == ["a", "b"]
    assert "<h1>" not in body["html"] and f'src="{svc.url}content/img1.png"' in body["html"]   # body_html, uploaded
    rec = r.record
    assert r.target == "fakeblog"
    assert rec["service"] == "Fake Blog" and rec["id"] == "p1" and rec["status"] == "draft" and rec["draft"] is True
    assert rec["draft_url"] == f"{svc.url}edit/p1" and "url" not in rec and rec["slug"] == "a-title"
    assert rec["uploads"]["images/hero.png"]["url"] == f"{svc.url}content/img1.png"
    assert TOKEN not in json.dumps(rec)


def test_draft_false_publishes_live(svc, doc_root):
    rec = FakeBlog().publish(make_doc(image=None), settings(svc, doc_root, draft="false")).record
    assert rec["status"] == "published" and rec["draft"] is False and rec["url"] == f"{svc.url}p/a-title/"


def test_images_upload_once_and_stay_in_the_documents_folder(svc, doc_root):
    d = FakeBlog()
    first = d.publish(make_doc(), settings(svc, doc_root)).record
    up = [s for s in svc.seen if s["path"] == "/api/images"]
    assert len(up) == 1 and up[0]["ctype"].startswith("multipart/form-data")
    assert b'filename="hero.png"' in up[0]["body"] and b"fake image bytes" in up[0]["body"]
    d.update(make_doc(), settings(svc, doc_root), first)               # same bytes: no second upload
    assert len([s for s in svc.seen if s["path"] == "/api/images"]) == 1
    (doc_root / "images" / "hero.png").write_bytes(b"\x89PNG changed")
    d.update(make_doc(), settings(svc, doc_root), first)
    assert len([s for s in svc.seen if s["path"] == "/api/images"]) == 2
    (doc_root.parent / "secret.png").write_bytes(b"not yours")
    with pytest.raises(ValueError, match="outside the document's folder"):
        d.publish(make_doc("../secret.png"), settings(svc, doc_root))
    with pytest.raises(ValueError, match="is not there"):
        d.publish(make_doc("images/missing.png"), settings(svc, doc_root))
    (doc_root / "notes.txt").write_text("text")
    with pytest.raises(ValueError, match="is not an image file"):
        d.publish(make_doc("notes.txt"), settings(svc, doc_root))
    seen = len(svc.seen)
    d.publish(make_doc("https://cdn.example.com/x.png"), settings(svc, doc_root))   # a public URL stays as it is
    assert [s["path"] for s in svc.seen[seen:]] == ["/api/posts"]


def test_a_publisher_with_no_upload_refuses_local_images(svc, doc_root):
    class NoUploads(FakeBlog):
        upload_image = ServiceDestination.upload_image
    with pytest.raises(ValueError, match="takes no image uploads here, so images/hero.png must be at a public"):
        NoUploads().publish(make_doc(), settings(svc, doc_root))
    assert svc.seen == []


# -- update and unpublish -------------------------------------------------------------------------------------------

def test_update_changes_the_post_and_makes_a_new_one_when_it_is_gone(svc, doc_root):
    d = FakeBlog()
    rec = d.publish(make_doc(image=None), settings(svc, doc_root)).record
    again = d.update(make_doc(image=None), settings(svc, doc_root, draft="false"), rec).record
    assert svc.seen[-1]["method"] == "PUT" and svc.seen[-1]["path"] == "/api/posts/p1"
    assert again["id"] == "p1" and again["status"] == "published" and "note" not in again
    svc.posts.clear()                                                  # deleted in the service
    made = d.update(make_doc(image=None), settings(svc, doc_root), rec).record
    assert [s["method"] for s in svc.seen[-2:]] == ["PUT", "POST"]
    assert made["id"] == "p1" and "a new one was made" in made["note"]


def test_unpublish_takes_the_post_down(svc, doc_root):
    d = FakeBlog()
    assert d.can_unpublish({}) and not WebhookDestination().can_unpublish({})
    rec = d.publish(make_doc(image=None), settings(svc, doc_root, draft="false")).record
    down = d.unpublish(None, settings(svc, doc_root), rec).record
    assert svc.seen[-1]["path"] == "/api/posts/p1/unpublish"
    assert down == {"service": "Fake Blog", "id": "p1", "status": "draft", "draft_url": f"{svc.url}edit/p1"}
    svc.posts.clear()
    assert "already gone" in d.unpublish(None, settings(svc, doc_root), rec).record["note"]
    with pytest.raises(ValueError, match="no post id"):
        d.unpublish(None, settings(svc, doc_root), {})


# -- rate limits and redaction --------------------------------------------------------------------------------------

def test_rate_limit_waits_and_tries_again(svc, doc_root):
    svc.script = [(429, {"Retry-After": "2"}, b""), (503, {"Retry-After": "1"}, b""), (429, {}, b"")]
    rec = FakeBlog().publish(make_doc(image=None), settings(svc, doc_root)).record
    assert rec["id"] == "p1" and svc.waits == [2.0, 1.0, 4.0]


def test_rate_limit_too_long_or_too_often_fails_and_says_when(svc, doc_root):
    svc.script = [(429, {"Retry-After": "3600"}, b"")]
    with pytest.raises(ServiceError, match="is limiting requests .*answered 429.*try again in about 3600 seconds"):
        FakeBlog().publish(make_doc(image=None), settings(svc, doc_root))
    svc.script = [(429, {"Retry-After": "1"}, b"")] * 5
    with pytest.raises(ServiceError, match="limiting requests"):
        FakeBlog().publish(make_doc(image=None), settings(svc, doc_root))
    assert svc.waits == [1.0, 1.0, 1.0]
    svc.script = [(500, {"Retry-After": "1"}, b"")]                      # a 500 is not a rate limit
    with pytest.raises(ServiceError, match="answered 500$"):
        FakeBlog().publish(make_doc(image=None), settings(svc, doc_root))


def test_errors_never_show_the_secret(svc, doc_root):
    echo = json.dumps({"errors": [{"message": f"bad token Bearer {TOKEN} for you"}]}).encode()
    svc.script = [(401, {}, echo)]
    with pytest.raises(ServiceError) as e:
        FakeBlog().publish(make_doc(image=None), settings(svc, doc_root))
    assert "answered 401: bad token *** for you" in str(e.value) and TOKEN not in str(e.value)

    class Leaky(FakeBlog):
        def create(self, client, post, settings):
            raise RuntimeError(f"could not use {TOKEN}")
    with pytest.raises(ValueError) as e:
        Leaky().publish(make_doc(image=None), settings(svc, doc_root))
    assert str(e.value) == "fakeblog: RuntimeError: could not use ***"

    class Echo(FakeBlog):
        def create(self, client, post, settings):
            return Remote(id="1", status="draft", extra={"token": TOKEN})
    assert Echo().publish(make_doc(image=None), settings(svc, doc_root)).record["token"] == "***"


def test_each_half_of_an_id_secret_key_is_hidden(svc, doc_root, monkeypatch):
    """Ghost's shape, `<id>:<secret>`: a message or record that shows only one half hides it too."""
    kid, part = "64f0c0ffee0123456789abcd", "0123456789abcdef0123456789abcdef"
    monkeypatch.setenv("PUBLISH_FAKEBLOG", f"{kid}:{part}")
    assert service.key_parts(f"{kid}:{part}") == [kid, part]
    assert service.key_parts("no-colon-here") == [] and service.key_parts("ab:0123456789") == ["0123456789"]
    echo = json.dumps({"errors": [{"message": f"key id {kid} has no secret {part}"}]}).encode()
    svc.script = [(401, {}, echo)]
    with pytest.raises(ServiceError) as e:
        FakeBlog().publish(make_doc(image=None), settings(svc, doc_root))
    assert "key id *** has no secret ***" in str(e.value) and kid not in str(e.value) and part not in str(e.value)

    class Echo(FakeBlog):
        def create(self, client, post, settings):
            return Remote(id="1", status="draft", extra={"kid": kid, "note": f"signed with {part}"})
    rec = Echo().publish(make_doc(image=None), settings(svc, doc_root)).record
    assert rec["kid"] == "***" and rec["note"] == "signed with ***"


def test_the_secret_goes_only_to_the_destinations_host(svc):
    c = Client("fakeblog", svc.url, {"Authorization": f"Bearer {TOKEN}"}, [TOKEN])
    with pytest.raises(ValueError, match=r"the secret goes only to http://127\.0\.0\.1:\d+/ \(its scheme, host and "
                                         r"port\), not to https://elsewhere\.example\.com/x"):
        c.request("GET", "https://elsewhere.example.com/x")
    assert svc.seen == []
    with pytest.raises(NotFound):
        c.request("GET", "nothing/here")
    assert svc.seen[-1]["auth"] == f"Bearer {TOKEN}"


def test_missing_secret_and_bound_secret(svc, doc_root, monkeypatch):
    monkeypatch.delenv("PUBLISH_FAKEBLOG")
    with pytest.raises(ValueError, match="fakeblog secret PUBLISH_FAKEBLOG is not set"):
        FakeBlog().publish(make_doc(image=None), settings(svc, doc_root))
    monkeypatch.setenv("PUBLISH_FAKEBLOG", TOKEN)
    monkeypatch.setenv(net.ENV_SECRET_HOSTS, json.dumps({"PUBLISH_FAKEBLOG": "blog.example.com"}))
    with pytest.raises(ValueError, match="is bound to blog.example.com"):
        FakeBlog().publish(make_doc(image=None), settings(svc, doc_root))
    assert svc.seen == []


def test_on_a_team_server_loopback_is_refused(svc, doc_root, monkeypatch):
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    with pytest.raises(ValueError, match="fakeblog refused: 127.0.0.1 resolves to 127.0.0.1, a loopback address"):
        FakeBlog().publish(make_doc(image=None), settings(svc, doc_root))
    assert svc.seen == []


# -- end to end: a workspace destination file over a pack's publisher, through the engine ----------------------------

def _workspace(tmp_path, svc):
    f = jc.build(tmp_path / "w")
    pack = f.root / "org"
    plug = pack / "plugins" / "fakeblog"
    plug.mkdir(parents=True)
    shutil.copy(FIXTURE, plug / "fakeblog.py")
    (plug / "plugin.yaml").write_text(yaml.safe_dump(
        {"name": "fakeblog", "api_version": 1, "kind": "destination", "module": "fakeblog.py", "drafts": True}))
    (pack / "dockitchen.org.yaml").write_text("name: acme\nplugins: {fakeblog: plugins/fakeblog/plugin.yaml}\n")
    (pack / "destinations" / "fake.yaml").write_text(yaml.safe_dump(
        {"name": "fake", "label": "Fake Blog", "runs": "server-queue", "how": "fakeblog",
         "settings": {"url": svc.url, "secret": "PUBLISH_FAKEBLOG"}}))
    env = {**f.env, "DOCKITCHEN_TRUST": "all", "PUBLISH_FAKEBLOG": TOKEN}
    return f, env


def _run(f, env, *argv):
    code, out, err = jc.run_json([*argv, "--json"], env, f.root)
    obj = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
    return code, obj, out + err


def _published(f):
    p = f.docs / jc.DOC / "published.json"
    return json.loads(p.read_text()) if p.is_file() else {}


def test_publish_update_unpublish_through_the_engine(tmp_path, svc):
    f, env = _workspace(tmp_path, svc)
    code, obj, text = _run(f, env, "publish", jc.DOC, "--to", "fake")
    assert code == 0, text
    assert obj["record"]["draft_url"] == f"{svc.url}edit/p1" and obj["record"]["draft"] is True
    assert obj["record"]["service"] == "Fake Blog" and TOKEN not in text
    entry = _published(f)["fakeblog:fake"]
    assert entry["kind"] == "service" and entry["service"] == "Fake Blog" and entry["target"] == "fake"
    assert entry["id"] == "p1" and entry["draft_url"] == f"{svc.url}edit/p1" and entry["step"] and entry["draft"]

    code, obj, text = _run(f, env, "publish", jc.DOC, "--to", "fake", "--set", "draft=false")      # a person, live
    assert code == 0, text
    assert [s["method"] for s in svc.seen] == ["POST", "PUT"] and svc.seen[-1]["path"] == "/api/posts/p1"
    entry = _published(f)["fakeblog:fake"]
    assert entry["status"] == "published" and entry["draft"] is False and entry["url"] == f"{svc.url}p/alpha/"

    code, obj, text = _run(f, env, "unpublish", jc.DOC, "--from", "fake")
    assert code == 0, text
    assert svc.seen[-1]["path"] == "/api/posts/p1/unpublish" and svc.posts["p1"]["status"] == "draft"
    assert _published(f)["fakeblog:fake"]["unpublished"]["by"]

    code, obj, text = _run(f, env, "publish", jc.DOC, "--to", "fake")          # again: the same post, not a new one
    assert code == 0, text
    assert svc.seen[-1]["method"] == "PUT" and list(svc.posts) == ["p1"]
    assert "unpublished" not in _published(f)["fakeblog:fake"]


def test_an_agent_publishes_live_and_cannot_draft_over_a_live_post(tmp_path, svc):
    """main's rule (0.6.5): an agent's publish goes up as its settings say and records the agent; a draft over a live
    post is refused, including the destination's default draft (no `draft` setting)."""
    f, env = _workspace(tmp_path, svc)
    agent = {**env, "DOCKITCHEN_PERSON_ASKED": ""}
    code, obj, text = _run(f, agent, "publish", jc.DOC, "--to", "fake")
    assert code == 0 and svc.seen[-1]["body"]["status"] == "draft", text
    code, obj, text = _run(f, agent, "publish", jc.DOC, "--to", "fake", "--set", "draft=false")
    assert code == 0 and svc.seen[-1]["body"]["status"] == "published", text
    entry = _published(f)["fakeblog:fake"]
    assert entry["draft"] is False and entry["agent"]["name"] and entry["agent"]["step"]
    n = len(svc.seen)
    code, obj, text = _run(f, agent, "publish", jc.DOC, "--to", "fake")             # the default: a draft
    assert code != 0 and "use unpublish" in text and len(svc.seen) == n, text
    code, obj, text = _run(f, agent, "publish", jc.DOC, "--to", "fake", "--set", "draft=true")
    assert code != 0 and "use unpublish" in text and len(svc.seen) == n, text


def test_with_agents_live_false_an_agent_gets_a_draft_and_cannot_change_a_live_post(tmp_path, svc):
    f, env = _workspace(tmp_path, svc)
    agent = {**env, "DOCKITCHEN_PERSON_ASKED": "", "DOCKITCHEN_AGENTS_LIVE": "0"}
    code, obj, text = _run(f, agent, "publish", jc.DOC, "--to", "fake", "--set", "draft=false")
    assert code == 2 and "cannot publish live" in text, text
    code, obj, text = _run(f, agent, "publish", jc.DOC, "--to", "fake")
    assert code == 0 and svc.seen[-1]["body"]["status"] == "draft", text
    assert _run(f, env, "publish", jc.DOC, "--to", "fake", "--set", "draft=false")[0] == 0    # a person: live
    code, obj, text = _run(f, agent, "publish", jc.DOC, "--to", "fake")
    assert code == 2 and "is live on" in text, text
