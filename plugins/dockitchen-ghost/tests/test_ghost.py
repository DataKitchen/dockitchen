"""The ghost destination against recorded Ghost Admin API answers (dockitchen.testing.recorded): no network, no
account. The tapes are in src/dockitchen_ghost/tapes/, written by hand from the Ghost Admin API docs."""
import importlib.util
import json

import pytest

pytest.importorskip("dockitchen_ghost")     # the DocKitchen repo's own suite skips this file unless it is installed

import jwt  # noqa: E402 - PyJWT, a DocKitchen dependency: an independent check of the token
from dockitchen.engine.document import Document  # noqa: E402
from dockitchen.testing import contract, recorded  # noqa: E402

from dockitchen_ghost import plugin  # noqa: E402
from dockitchen_ghost.plugin import DESTINATION, NAME, TAPES, admin_token, split_key  # noqa: E402

KEY_ID = "6489c0ffee00000000000001"
KEY_SECRET = "a1" * 32                       # gitleaks:allow - a made-up test key
KEY = f"{KEY_ID}:{KEY_SECRET}"
SITE = "https://ghost.example.com"
POST_ID = "6489a1b2c3d4e5f601234567"
POSTS = f"{SITE}/ghost/api/admin/posts/"
EDITOR = f"{SITE}/ghost/#/editor/post/{POST_ID}"
IMAGE_URL = f"{SITE}/content/images/2026/12/hero.png"


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("PUBLISH_GHOST_KEY", KEY)


@pytest.fixture
def root(tmp_path):
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "hero.png").write_bytes(b"\x89PNG fake image bytes")
    return tmp_path


def doc(image=True, title="Hello team"):
    text = f"# {title}\n\nA first paragraph.\n"
    return Document.parse(text + ("\n![A hero](images/hero.png)\n" if image else ""))


def settings(root, **kw):
    return {"url": SITE, "secret": "PUBLISH_GHOST_KEY", "doc_root": str(root), **kw}


def ghost_post(status="draft", **kw):
    url = f"{SITE}/hello-team/" if status == "published" else f"{SITE}/p/2f1c6a7e/"
    return {"posts": [{"id": POST_ID, "slug": "hello-team", "status": status, "url": url,
                       "updated_at": "2026-12-27T10:00:00.000Z", **kw}]}


def claims(sent) -> dict:
    """The Ghost token on a request, verified with the key's secret by PyJWT."""
    scheme, token = sent.header("Authorization").split(" ", 1)
    assert scheme == "Ghost"
    assert jwt.get_unverified_header(token) == {"alg": "HS256", "typ": "JWT", "kid": KEY_ID}
    return jwt.decode(token, bytes.fromhex(KEY_SECRET), algorithms=["HS256"], audience="/admin/")


# -- the contract, and the package's two ways in ----------------------------------------------------------------------

def test_contract():
    assert contract.check_destination(NAME) == []
    assert contract.notes(NAME, "destination") == []


def test_the_manifest_loads_the_same_destination_by_path():
    spec = importlib.util.spec_from_file_location("ghost_by_path", TAPES.parent / "plugin.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.DESTINATION.name == "ghost" and mod.KIND == "destination"
    text = (TAPES.parent / "plugin.yaml").read_text()
    assert "module: plugin.py" in text and "drafts: true" in text


# -- the token ---------------------------------------------------------------------------------------------------------

def test_the_token_is_a_five_minute_hs256_jwt_for_the_admin_api():
    token = admin_token(KEY, now=1_700_000_000)
    assert jwt.get_unverified_header(token) == {"alg": "HS256", "typ": "JWT", "kid": KEY_ID}
    got = jwt.decode(token, bytes.fromhex(KEY_SECRET), algorithms=["HS256"], audience="/admin/",
                     options={"verify_exp": False})
    assert got == {"iat": 1_700_000_000, "exp": 1_700_000_300, "aud": "/admin/"}
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(token, b"another secret, 32 bytes or more!", algorithms=["HS256"], audience="/admin/", options={"verify_exp": False})


@pytest.mark.parametrize("bad, why", [("no-colon-here", "<id>:<secret>"), (":abcd", "<id>:<secret>"),
                                      ("id:not-hex!", "hexadecimal")])
def test_a_key_of_the_wrong_shape_says_so_without_showing_it(bad, why):
    with pytest.raises(ValueError, match=why) as e:
        split_key(bad)
    assert bad not in str(e.value)


def test_a_content_api_key_fails_the_publish_before_anything_is_sent(monkeypatch, root):
    monkeypatch.setenv("PUBLISH_GHOST_KEY", "22444f78447824223cefc48062")      # a Content API key has no colon
    with recorded.replay([]), pytest.raises(ValueError, match="not a Ghost Admin API key") as e:
        DESTINATION().publish(doc(image=False), settings(root))
    assert "22444f78447824223cefc48062" not in str(e.value)


# -- settings, preview, dry run ----------------------------------------------------------------------------------------

def test_settings_are_checked():
    d = DESTINATION()
    assert d.validate({"url": SITE, "secret": "PUBLISH_GHOST_KEY"}) == []
    assert d.validate({"url": "http://localhost:2368", "secret": "PUBLISH_GHOST_KEY"}) == []
    assert d.validate({}) == ["ghost needs url: an http or https address",
                              "ghost needs secret: the name of the key that holds the Ghost Admin API key "
                              "(<id>:<secret>), such as PUBLISH_GHOST_KEY"]
    (http,) = d.validate({"url": "http://blog.example.com", "secret": "PUBLISH_GHOST_KEY"})
    assert "must be https" in http
    (api,) = d.validate({"url": f"{SITE}/ghost/api/admin/", "secret": "PUBLISH_GHOST_KEY"})
    assert "site's address" in api


def test_preview_and_dry_run_send_nothing(key, root):
    d = DESTINATION()
    with recorded.replay([]):
        line = d.preview(doc(), settings(root))
        assert d.publish(doc(), settings(root), dry_run=True).record == {}
    assert line == (f"would publish 'Hello team' to Ghost at {SITE} as a draft, with the key PUBLISH_GHOST_KEY; "
                    f"uploads 1 image")
    assert "live post (no email to members)" in d.preview(doc(image=False), settings(root, draft="false"))


# -- publish: a draft by default, the image, the record -----------------------------------------------------------------

def test_publish_uploads_the_image_and_makes_a_draft(key, root):
    with recorded.replay(TAPES / "publish.yaml") as tape:
        result = DESTINATION().publish(doc(), settings(root, tags="news, product", description="Short."))
    upload, create = tape.requests
    assert b"fake image bytes" in upload.body and b'name="purpose"\r\n\r\nimage' in upload.body
    assert claims(upload)["aud"] == "/admin/"
    sent = create.json["posts"][0]
    assert sent["status"] == "draft" and sent["title"] == "Hello team" and sent["slug"] == "hello-team"
    assert "<h1>" not in sent["html"] and f'src="{IMAGE_URL}"' in sent["html"]
    assert sent["tags"] == [{"name": "news"}, {"name": "product"}] and sent["custom_excerpt"] == "Short."
    assert "newsletter" not in create.url                     # a publish never emails members
    c = claims(create)
    assert c["exp"] - c["iat"] == 300
    assert result.target == "ghost"
    assert result.record == {"service": "Ghost", "id": POST_ID, "status": "draft", "draft": True, "slug": "hello-team",
                             "draft_url": EDITOR,
                             "uploads": {"images/hero.png": {"sha256": result.record["uploads"]["images/hero.png"]
                                                             ["sha256"], "url": IMAGE_URL}}}


def test_draft_false_publishes_live_and_records_the_live_url(key, root):
    tape = [{"request": {"method": "POST", "url": f"{POSTS}?source=html", "body_contains": '"status": "published"'},
             "response": {"status": 201, "json": ghost_post("published")}}]
    with recorded.replay(tape):
        rec = DESTINATION().publish(doc(image=False), settings(root, draft="false")).record
    assert rec["status"] == "published" and rec["draft"] is False
    assert rec["url"] == f"{SITE}/hello-team/" and rec["draft_url"] == EDITOR


def test_the_key_and_token_never_reach_the_record_or_an_error(key, root):
    with recorded.replay(TAPES / "publish.yaml") as tape:
        rec = DESTINATION().publish(doc(), settings(root)).record
    token = tape.requests[1].header("Authorization").split(" ", 1)[1]
    shown = json.dumps(rec)
    assert KEY_SECRET not in shown and token not in shown
    bad = [{"request": {"method": "POST", "url": f"{POSTS}?source=html"},
            "response": {"status": 401, "json": {"errors": [{"message": f"Invalid token {KEY_SECRET}",
                                                             "type": "UnauthorizedError"}]}}}]
    with recorded.replay(bad), pytest.raises(ValueError) as e:
        DESTINATION().publish(doc(image=False), settings(root))
    assert "answered 401: Invalid token ***" in str(e.value) and KEY_SECRET not in str(e.value)


# -- update: GET for updated_at, then PUT ------------------------------------------------------------------------------

def _first_record(root):
    with recorded.replay(TAPES / "publish.yaml"):
        return DESTINATION().publish(doc(), settings(root)).record


def test_a_republish_changes_the_same_post_with_its_current_updated_at(key, root):
    first = _first_record(root)
    with recorded.replay(TAPES / "update.yaml") as tape:          # same image bytes: no second upload
        rec = DESTINATION().update(doc(title="Hello team, again"), settings(root), first).record
    get, put = tape.requests
    assert put.json["posts"][0]["updated_at"] == "2026-12-27T10:05:00.000Z"
    assert put.json["posts"][0]["title"] == "Hello team, again" and put.json["posts"][0]["status"] == "draft"
    assert rec["id"] == POST_ID and rec["draft_url"] == EDITOR and "note" not in rec


def test_a_draft_republish_never_takes_a_live_post_down(key, root):
    first = _first_record(root)
    tape = [{"request": {"method": "GET", "url": f"{POSTS}{POST_ID}/"}, "response": {"json": ghost_post("published")}}]
    with recorded.replay(tape), pytest.raises(ValueError, match="published on Ghost, and a draft publish would take"):
        DESTINATION().update(doc(), settings(root), first)


def test_a_live_republish_keeps_an_email_only_post_off_the_site(key, root):
    """A post sent by email only (`sent`) is not on the site: a live republish leaves its status alone, unless the
    publish says publish_now: true (DocKitchen 0.7 review, as WordPress keeps a private post private)."""
    tape = [{"request": {"method": "GET", "url": f"{POSTS}{POST_ID}/"}, "response": {"json": ghost_post("sent")}},
            {"request": {"method": "PUT", "url": f"{POSTS}{POST_ID}/?source=html"},
             "response": {"json": ghost_post("sent")}}]
    rec = {"service": "Ghost", "id": POST_ID}
    with recorded.replay(tape) as t:
        DESTINATION().update(doc(image=False), settings(root, draft="false"), rec)
    assert "status" not in t.requests[-1].json["posts"][0]
    with recorded.replay(tape) as t:
        DESTINATION().update(doc(image=False), settings(root, draft="false", publish_now="true"), rec)
    assert t.requests[-1].json["posts"][0]["status"] == "published"
    assert DESTINATION.refuses_draft_over_live is True


def test_a_post_deleted_in_ghost_is_made_again_with_a_note(key, root):
    first = _first_record(root)
    tape = [{"request": {"method": "GET", "url": f"{POSTS}{POST_ID}/"},
             "response": {"status": 404, "json": {"errors": [{"message": "Post not found."}]}}},
            {"request": {"method": "POST", "url": f"{POSTS}?source=html"},
             "response": {"status": 201, "json": ghost_post(id="6489a1b2c3d4e5f6000000ff")}}]
    with recorded.replay(tape):
        rec = DESTINATION().update(doc(), settings(root), first).record
    assert rec["id"] == "6489a1b2c3d4e5f6000000ff" and "gone from Ghost" in rec["note"]


# -- unpublish: back to a draft ----------------------------------------------------------------------------------------

def test_unpublish_puts_the_post_back_to_a_draft(key, root):
    d = DESTINATION()
    assert d.can_unpublish(settings(root))
    with recorded.replay(TAPES / "unpublish.yaml") as tape:
        rec = d.unpublish(doc(), settings(root), {"service": "Ghost", "id": POST_ID}).record
    assert rec == {"service": "Ghost", "id": POST_ID, "status": "draft", "draft_url": EDITOR}
    assert claims(tape.requests[1])["aud"] == "/admin/"


def test_unpublish_of_a_draft_sends_no_change(key, root):
    tape = [{"request": {"method": "GET", "url": f"{POSTS}{POST_ID}/"}, "response": {"json": ghost_post("draft")}}]
    with recorded.replay(tape):
        rec = DESTINATION().unpublish(doc(), settings(root), {"service": "Ghost", "id": POST_ID}).record
    assert rec["status"] == "draft"


def test_unpublish_of_a_post_gone_from_ghost_counts_as_done(key, root):
    tape = [{"request": {"method": "GET", "url": f"{POSTS}{POST_ID}/"}, "response": {"status": 404}}]
    with recorded.replay(tape):
        rec = DESTINATION().unpublish(doc(), settings(root), {"service": "Ghost", "id": POST_ID}).record
    assert rec["status"] == "gone"


def test_a_rate_limit_is_waited_out(key, root, monkeypatch):
    from dockitchen.publishers import service
    waits = []
    monkeypatch.setattr(service, "SLEEP", waits.append)
    tape = [{"request": {"method": "POST", "url": f"{POSTS}?source=html"},
             "response": {"status": 429, "headers": {"Retry-After": "2"}, "json": {"errors": [{"message": "Slow"}]}}},
            {"request": {"method": "POST", "url": f"{POSTS}?source=html"},
             "response": {"status": 201, "json": ghost_post()}}]
    with recorded.replay(tape):
        assert DESTINATION().publish(doc(image=False), settings(root)).record["id"] == POST_ID
    assert waits == [2.0]
    assert plugin.ACCEPT == {"Accept-Version": "v5.0"}
