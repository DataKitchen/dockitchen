"""The built-in `wordpress` destination (0.7 P5), tested with no account: recorded HTTP (tests/tapes/wordpress, replayed
by dockitchen.testing.recorded), a local stand-in that serves the same tapes for a publish through the engine, and
`plugin check`, which runs its CONTRACT_TAPE. A run against a local WordPress in Docker is in
tests/test_wordpress_docker.py (skipped unless DOCKITCHEN_E2E_DOCKER=1)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

import json_cases as jc
from dockitchen.engine.document import Document
from dockitchen.publishers import get_publisher, net, service
from dockitchen.publishers.wordpress import WordPressDestination
from dockitchen.testing import recorded
from tape_server import TapeServer

TAPES = Path(__file__).parent / "tapes" / "wordpress"
PASSWORD = "abcd efgh ijkl mnop qrst uvwx"          # a made-up application password, as WordPress shows one
SITE = "https://blog.example.com/"
EDIT = f"{SITE}wp-admin/post.php?post=41&action=edit"
IMAGE_URL = f"{SITE}wp-content/uploads/2026/12/hero.png"
TEXT = "# Hello WordPress\n\nA first paragraph.\n\n![A hero](images/hero.png)\n\n## More\n\nThe end.\n"


@pytest.fixture
def waits(monkeypatch):
    monkeypatch.setenv("PUBLISH_WORDPRESS", PASSWORD)
    for k in ("DOCKITCHEN_SERVER", "DOCKITCHEN_SERVER_JOB", net.ENV_SECRET_HOSTS, net.ENV_LAPTOP):
        monkeypatch.delenv(k, raising=False)
    slept = []
    monkeypatch.setattr(service, "SLEEP", slept.append)
    return slept


@pytest.fixture
def root(tmp_path):
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "hero.png").write_bytes(b"\x89PNG\r\n\x1a\n not a real picture")
    return tmp_path


def doc(image=True):
    return Document.parse(TEXT if image else TEXT.replace("![A hero](images/hero.png)\n\n", ""))


def cfg(root, **kw):
    return {"url": SITE, "user": "editor", "secret": "PUBLISH_WORDPRESS", "doc_root": str(root), "description": "Short",
            **kw}


def publish_first(root):
    with recorded.replay(TAPES / "publish_draft_with_image.yaml"):
        return WordPressDestination().publish(doc(), cfg(root)).record


# -- it is built in -------------------------------------------------------------------------------------------------

def test_wordpress_is_a_bundled_destination_that_holds_drafts():
    d = get_publisher("wordpress")
    assert isinstance(d, WordPressDestination) and d.drafts is True and d.can_unpublish({})


def test_plugin_check_runs_its_contract_tape():
    from dockitchen.testing import contract
    assert WordPressDestination.CONTRACT_TAPE
    assert contract.check_destination("wordpress") == []


# -- settings -------------------------------------------------------------------------------------------------------

def test_validate_names_what_is_missing(monkeypatch):
    d = WordPressDestination()
    assert d.validate({}) == [
        "wordpress needs url: an http or https address",
        "wordpress needs secret: the name of the key that holds the user's application password (on a server, a "
        "PUBLISH_* variable)",
        "wordpress needs user: the WordPress user name the application password belongs to"]
    ok = {"url": SITE, "user": "editor", "secret": "PUBLISH_WORDPRESS"}
    assert d.validate(ok) == []
    assert d.validate({**ok, "user": "a:b"}) == ["wordpress user must be a WordPress user name (no ':')"]
    assert d.validate({**ok, "unpublish": "burn"}) == [
        "wordpress unpublish must be one of trash, draft, delete, not 'burn'"]
    assert "must be https" in d.validate({**ok, "url": "http://blog.example.com/"})[0]
    assert d.validate({**ok, "url": "http://localhost:8080/"}) == []          # a WordPress on this computer
    assert d.validate({**ok, "url": "http://127.0.0.1:8080/"}) == []
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    assert "refused on a server" in d.validate({**ok, "secret": "ANTHROPIC_API_KEY"})[0]


def test_preview_and_dry_run_send_nothing(waits, root):
    d = WordPressDestination()
    with recorded.replay([]):
        line = d.preview(doc(), cfg(root))
        assert d.publish(doc(), cfg(root), dry_run=True).record == {}
    assert line.startswith("would publish 'Hello WordPress' to WordPress at https://blog.example.com/ as a draft, "
                           "as user editor")
    assert "PUBLISH_WORDPRESS" in line and "uploads 1 image" in line and PASSWORD not in line


# -- publish, update, unpublish -------------------------------------------------------------------------------------

def test_publish_a_draft_with_an_image(waits, root):
    with recorded.replay(TAPES / "publish_draft_with_image.yaml") as tape:
        r = WordPressDestination().publish(doc(), cfg(root))
    media, post = tape.requests
    assert media.header("Content-Type").startswith("multipart/form-data") and b"\x89PNG" in media.body
    assert post.json["status"] == "draft" and f'src="{IMAGE_URL}"' in post.json["content"]
    assert "<h1>" not in post.json["content"]                     # the title goes in `title`
    assert r.target == "wordpress"
    rec = r.record
    assert rec["service"] == "WordPress" and rec["id"] == "41" and rec["status"] == "draft" and rec["draft"] is True
    assert rec["draft_url"] == EDIT and "url" not in rec            # a draft has no public address yet
    assert rec["uploads"]["images/hero.png"]["url"] == IMAGE_URL
    assert PASSWORD not in json.dumps(rec) and "ZWRp" not in json.dumps(rec)


def test_update_publishes_live_over_the_same_post_without_uploading_again(waits, root):
    first = publish_first(root)
    with recorded.replay(TAPES / "update_live.yaml"):
        rec = WordPressDestination().update(doc(), cfg(root, draft="false"), first).record
    assert rec["id"] == "41" and rec["status"] == "publish" and rec["draft"] is False
    assert rec["url"] == f"{SITE}2026/12/27/hello-wordpress/" and rec["draft_url"] == EDIT


def test_update_makes_a_new_draft_when_the_post_was_deleted(waits, root):
    with recorded.replay(TAPES / "update_gone.yaml"):
        rec = WordPressDestination().update(doc(image=False), cfg(root), {"service": "WordPress", "id": "41"}).record
    assert rec["id"] == "52" and "gone from WordPress" in rec["note"]


@pytest.mark.parametrize("how, tape, status", [
    ("trash", "unpublish_trash.yaml", "trash"),
    ("delete", "unpublish_delete.yaml", "deleted"),
    ("draft", "unpublish_draft.yaml", "draft"),
])
def test_unpublish(waits, root, how, tape, status):
    settings = cfg(root) if how == "trash" else cfg(root, unpublish=how)
    with recorded.replay(TAPES / tape):
        rec = WordPressDestination().unpublish(doc(), settings, {"service": "WordPress", "id": "41"}).record
    assert rec["id"] == "41" and rec["status"] == status
    if how == "trash":
        assert "trash" in rec["note"] and rec["draft_url"] == f"{SITE}wp-admin/edit.php?post_status=trash"
    if how == "draft":
        assert rec["draft_url"] == EDIT


def _state(status: str) -> dict:
    return {"request": {"method": "GET", "url": f"{SITE}wp-json/wp/v2/posts/41?context=edit"},
            "response": {"json": {"id": 41, "status": status}}}


def test_unpublish_a_post_already_in_the_trash_or_gone(waits, root):
    gone = [_state("trash"),            # in the trash already: nothing to send
            _state("publish"),
            {"request": {"method": "DELETE", "url": f"{SITE}wp-json/wp/v2/posts/41"},
             "response": {"status": 410, "json": {"code": "rest_already_trashed",
                                                  "message": "The post has already been deleted."}}},
            {"request": {"method": "GET", "url": f"{SITE}wp-json/wp/v2/posts/41?context=edit"},
             "response": {"status": 404, "json": {"code": "rest_post_invalid_id", "message": "Invalid post ID."}}}]
    with recorded.replay(gone):
        a = WordPressDestination().unpublish(doc(), cfg(root), {"id": "41"}).record
        a2 = WordPressDestination().unpublish(doc(), cfg(root), {"id": "41"}).record
        b = WordPressDestination().unpublish(doc(), cfg(root), {"id": "41"}).record
    assert a["status"] == a2["status"] == "trash" and b["status"] == "gone"


def test_tags_by_name_and_categories(waits, root):
    with recorded.replay(TAPES / "tags.yaml") as tape:
        WordPressDestination().publish(doc(image=False), cfg(root, tags="Data & AI, news", categories=["Engineering"]))
    assert tape.requests[-1].json["tags"] == [3, 9] and tape.requests[-1].json["categories"] == [5]


def test_a_missing_category_is_an_error(waits, root):
    none = [{"request": {"method": "GET", "url": f"{SITE}wp-json/wp/v2/categories?search=Nope&per_page=100"},
             "response": {"json": []}}]
    with recorded.replay(none), pytest.raises(ValueError, match="has no category 'Nope': make it in WordPress first"):
        WordPressDestination().publish(doc(image=False), cfg(root, categories="Nope"))


def test_rest_route_for_plain_permalinks(waits, root):
    with recorded.replay(TAPES / "rest_route.yaml"):
        d = WordPressDestination()
        rec = d.publish(doc(image=False), cfg(root, rest_route="true", unpublish="delete")).record
        d.unpublish(doc(), cfg(root, rest_route="true", unpublish="delete"), rec)


# -- failures told in words -----------------------------------------------------------------------------------------

def test_bad_login(waits, root):
    with recorded.replay(TAPES / "bad_login.yaml"), pytest.raises(ValueError) as e:
        WordPressDestination().publish(doc(image=False), cfg(root))
    msg = str(e.value)
    assert "refused the login (401)" in msg and "invalid application password" in msg
    assert "Application Passwords" in msg and "PUBLISH_WORDPRESS" in msg and PASSWORD not in msg


def test_rate_limit_waits_and_tries_again(waits, root):
    with recorded.replay(TAPES / "rate_limit.yaml"):
        rec = WordPressDestination().publish(doc(image=False), cfg(root)).record
    assert waits == [2.0] and rec["id"] == "41"


def test_permalink_problem(waits, root):
    with recorded.replay(TAPES / "permalinks_plain.yaml"), pytest.raises(ValueError) as e:
        WordPressDestination().publish(doc(image=False), cfg(root))
    msg = str(e.value)
    assert "no WordPress REST API at /wp-json/" in msg and "Settings > Permalinks" in msg and "rest_route: true" in msg


def test_a_permalink_problem_on_update_is_not_taken_for_a_deleted_post(waits, root):
    with recorded.replay(yaml.safe_load((TAPES / "permalinks_plain.yaml").read_text().replace(
            "method: POST", "method: GET").replace("wp/v2/posts", "wp/v2/posts/41?context=edit"))), \
            pytest.raises(ValueError, match="Settings > Permalinks"):
        WordPressDestination().update(doc(image=False), cfg(root), {"id": "41"})


def test_no_rest_api(waits, root):
    with recorded.replay(TAPES / "no_rest_api.yaml"), pytest.raises(ValueError) as e:
        WordPressDestination().publish(doc(image=False), cfg(root))
    assert "a web page, not the REST API's JSON" in str(e.value) and "security plugin" in str(e.value)


def test_no_posts_route_and_no_permission(waits, root):
    tape = [{"request": {"method": "POST", "url": f"{SITE}wp-json/wp/v2/posts"},
             "response": {"status": 404, "json": {"code": "rest_no_route",
                                                  "message": "No route was found matching the URL and request method."}}},
            {"request": {"method": "POST", "url": f"{SITE}wp-json/wp/v2/media"},
             "response": {"status": 403, "json": {"code": "rest_cannot_create",
                                                  "message": "Sorry, you are not allowed to upload media as this user."}}}]
    with recorded.replay(tape):
        with pytest.raises(ValueError, match=r"has a REST API but no posts route"):
            WordPressDestination().publish(doc(image=False), cfg(root))
        with pytest.raises(ValueError, match=r"user editor may not upload images .*\(403\).*not allowed to upload"):
            WordPressDestination().publish(doc(), cfg(root))


# -- through the engine: a workspace destination file `how: wordpress`, against a local stand-in --------------------

def _run(f, env, *argv):
    code, out, err = jc.run_json([*argv, "--json"], env, f.root)
    obj = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
    return code, obj, out + err


def test_publish_update_unpublish_through_the_engine(tmp_path):
    f = jc.build(tmp_path / "w")
    with TapeServer() as srv:
        (f.root / "org" / "destinations" / "wp.yaml").write_text(yaml.safe_dump(
            {"name": "wp", "label": "The blog", "runs": "server-queue", "how": "wordpress",
             "settings": {"url": srv.url, "user": "editor", "secret": "PUBLISH_WORDPRESS"}}))
        env = {**f.env, "DOCKITCHEN_TRUST": "all", "PUBLISH_WORDPRESS": PASSWORD}
        post = {"id": 41, "status": "draft", "slug": "alpha", "link": f"{srv.url}?p=41"}
        state = f"{srv.url}wp-json/wp/v2/posts/41?context=edit"
        srv.tape.entries += [
            {"request": {"method": "POST", "url": f"{srv.url}wp-json/wp/v2/posts", "body_contains": '"draft"'},
             "response": {"status": 201, "json": post}},
            {"request": {"method": "GET", "url": state}, "response": {"json": post}},
            {"request": {"method": "POST", "url": f"{srv.url}wp-json/wp/v2/posts/41", "body_contains": '"publish"'},
             "response": {"json": {**post, "status": "publish", "link": f"{srv.url}alpha/"}}},
            {"request": {"method": "GET", "url": state}, "response": {"json": {**post, "status": "publish"}}},
            {"request": {"method": "DELETE", "url": f"{srv.url}wp-json/wp/v2/posts/41"},
             "response": {"json": {**post, "status": "trash"}}}]
        code, obj, text = _run(f, env, "publish", jc.DOC, "--to", "wp")
        assert code == 0, text
        assert obj["record"]["draft_url"] == f"{srv.url}wp-admin/post.php?post=41&action=edit", text
        code, obj, text = _run(f, env, "publish", jc.DOC, "--to", "wp", "--set", "draft=false")
        assert code == 0, text
        entry = json.loads((f.docs / jc.DOC / "published.json").read_text())
        (key, rec), = [(k, v) for k, v in entry.items() if v.get("service") == "WordPress"]
        assert rec["status"] == "publish" and rec["url"] == f"{srv.url}alpha/" and rec["target"] == "wp"
        code, obj, text = _run(f, env, "unpublish", jc.DOC, "--from", "wp")
        assert code == 0, text
        assert PASSWORD not in text
        srv.check()
    assert srv.requests[0].header("Authorization").startswith("Basic ")
