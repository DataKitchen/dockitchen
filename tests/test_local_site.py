"""0.5.3 Task 11: the `local-site` destination (the demo site on this computer), its record, and loopback page
addresses, which count as pages only on a laptop server."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from importlib import resources

import pytest

from dockitchen import starter, unpublish, workspace
from dockitchen.engine.config import doc_paths
from dockitchen.engine.document import Document
from dockitchen.plugins import registry
from dockitchen.publishers import get_publisher
from dockitchen.server import config as config_mod
from engine_helpers import DOC, FIRST, add

HELLO = "<!-- t -->\n# Hello world\n\n<!-- p:p1 -->\nMy first post on my own site.\n"


@pytest.fixture
def ws_with_starter(tmp_path, monkeypatch):
    root = tmp_path / "home folder" / "Zoë" / "w"
    starter.copy_into(root)
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
    for name in ("DOCKITCHEN_SITE_OUT", "DOCKITCHEN_PUBLIC_URL", "DOCKITCHEN_LAPTOP"):
        monkeypatch.delenv(name, raising=False)
    workspace._load.cache_clear()
    yield root
    workspace._load.cache_clear()


def publish(root, doc: str, target: str) -> dict:
    """What the destination `target` records for a document `doc` whose text is HELLO."""
    folder = root / "docs" / doc
    folder.mkdir(parents=True, exist_ok=True)
    return get_publisher(target).publish(Document.parse(HELLO), {"doc_root": str(folder), "section": "posts"}).record


def test_local_site_is_bundled():
    assert registry.find("destination", "local-site").source == "bundled"


def test_local_site_writes_post_rebuilds_and_records_url(ws_with_starter, monkeypatch, tmp_path):
    monkeypatch.setenv("DOCKITCHEN_SITE_OUT", str(tmp_path / "out"))
    monkeypatch.setenv("DOCKITCHEN_PUBLIC_URL", "http://127.0.0.1:8765")
    rec = publish(ws_with_starter, "hello", "local-site")
    assert rec["url"] == "http://127.0.0.1:8765/site/posts/hello-world/"
    assert rec["local"] is True and rec["path"] == "site/posts/hello-world.md" and rec["slug"] == "hello-world"
    assert "Hello world" in (tmp_path / "out" / "posts" / "hello-world" / "index.html").read_text()
    assert "hello-world" in (tmp_path / "out" / "index.html").read_text()


def test_local_site_defaults_and_build_folder_without_env(ws_with_starter):
    folder = ws_with_starter / "docs" / "hello"
    folder.mkdir(parents=True)
    rec = get_publisher("local-site").publish(Document.parse(HELLO), {"doc_root": str(folder)}).record
    assert rec["path"] == "site/posts/hello-world.md" and "url" not in rec and rec["local"] is True
    assert (ws_with_starter / ".dockitchen" / "site-build" / "posts" / "hello-world" / "index.html").is_file()
    assert not (ws_with_starter / ".git").exists()          # never runs git


def test_local_site_unpublish_removes_page_from_build(ws_with_starter, monkeypatch, tmp_path):
    monkeypatch.setenv("DOCKITCHEN_SITE_OUT", str(tmp_path / "out"))
    rec = publish(ws_with_starter, "hello", "local-site")
    page = tmp_path / "out" / "posts" / "hello-world" / "index.html"
    assert page.is_file()
    r = get_publisher("local-site").unpublish(None, {"section": "posts"}, rec)
    assert r.record["local"] is True and r.record["title"] == "Hello world" and r.record["draft"] is True
    assert not page.exists() and "hello-world" not in (tmp_path / "out" / "index.html").read_text()
    assert (ws_with_starter / rec["path"]).is_file()            # the file is kept
    line = unpublish.line({"status": "done", "doc": "hello", "target": "local-site", "local": True,
                           "title": "Hello world", "url": rec.get("url")})
    assert line == "Hello world is no longer on your site."


# ---- through the engine: published.json records the url, and `unpublish` takes it down

@pytest.fixture
def drafted(cli, engine_env):
    shutil.copytree(resources.files("dockitchen") / "data" / "starter" / "site", engine_env / "site")
    (engine_env / "destinations").mkdir(exist_ok=True)
    (engine_env / "destinations" / "local-site.yaml").write_bytes(
        (resources.files("dockitchen") / "data" / "starter" / "destinations" / "local-site.yaml").read_bytes())
    assert cli("new", DOC)[0] == 0
    doc_paths(DOC).seed.write_text("Notes.\n")
    assert cli("add", DOC, "draft", "--body", "Draft it.")[0] == 0
    code, out = cli("run", DOC, "s001", responses_list=[FIRST])
    assert code == 0, out
    return cli


def test_publish_records_url_and_unpublish_says_it_plainly(drafted, engine_env, monkeypatch, tmp_path):
    monkeypatch.setenv("DOCKITCHEN_SITE_OUT", str(tmp_path / "out"))
    monkeypatch.setenv("DOCKITCHEN_PUBLIC_URL", "http://127.0.0.1:8765")
    add(DOC, "s002", after="s001", action="publish", publisher="local-site", extra={"slug": "my-post"})
    code, out = drafted("publish", DOC, "s002")
    assert code == 0, out
    rec = json.loads((doc_paths(DOC).root / "published.json").read_text())["local-site"]
    assert rec["url"] == "http://127.0.0.1:8765/site/posts/my-post/" and rec["local"] is True
    assert (tmp_path / "out" / "posts" / "my-post" / "index.html").is_file()
    code, out = drafted("unpublish", DOC, "--from", "local-site")
    assert code == 0, out
    assert "Title is no longer on your site." in out
    assert not (tmp_path / "out" / "posts" / "my-post").exists()


# ---- page addresses

def test_is_page_url():
    assert unpublish.is_page_url("https://example.com/a/", loopback=False)
    assert not unpublish.is_page_url("https://example.com/a b", loopback=True)
    for u in ("http://127.0.0.1:8765/site/posts/a/", "http://localhost:9000/"):
        assert unpublish.is_page_url(u, loopback=True) and not unpublish.is_page_url(u, loopback=False)
    for u in ("http://127.0.0.1/site/", "http://example.com:80/", "http://127.0.0.1:8765", "http://127.0.0.1.evil:1/",
              "javascript:alert(1)", None, 3):
        assert not unpublish.is_page_url(u, loopback=True), u


def test_is_page_url_follows_laptop_mode(monkeypatch):
    monkeypatch.delenv("DOCKITCHEN_LAPTOP", raising=False)
    assert not unpublish.is_page_url("http://127.0.0.1:8765/site/")
    monkeypatch.setenv("DOCKITCHEN_LAPTOP", "1")
    assert unpublish.is_page_url("http://127.0.0.1:8765/site/")


def test_live_links_accepts_loopback_http_and_drops_gdoc_host():
    recs = {"local-site": {"url": "http://127.0.0.1:8765/site/posts/a/", "at": "2026-12-21T10:00"},
            "export": {"url": "https://docs.google.com/document/d/x/edit", "at": "2026-12-21T09:00"},
            "cmd": {"url": "https://example.com/c/", "kind": "command", "at": "2026-12-21T08:00"},
            "cmd-site": {"url": "https://example.com/s/", "kind": "command", "website": True, "at": "2026-12-21T07:00"},
            "website": {"url": "https://example.com/w/", "at": "2026-12-21T06:00"}}
    assert unpublish.live_links(recs, loopback=True) == [
        {"target": "local-site", "url": "http://127.0.0.1:8765/site/posts/a/"},
        {"target": "cmd-site", "url": "https://example.com/s/"},
        {"target": "website", "url": "https://example.com/w/"}]
    assert [r["target"] for r in unpublish.live_links(recs, loopback=False)] == ["cmd-site", "website"]


def test_laptop_env_only_in_laptop_mode(tmp_path):
    from dockitchen import server as server_mod
    cfg = config_mod.ServerConfig(state_dir=tmp_path / "state", workspace=tmp_path / "ws", instance="laptop",
                                  port=8765, single_user=True, laptop=True, public_url="http://127.0.0.1:8765")
    assert server_mod.laptop_env(cfg) == {"DOCKITCHEN_SITE_OUT": str(tmp_path / "state" / "site"),
                                          "DOCKITCHEN_PUBLIC_URL": "http://127.0.0.1:8765", "DOCKITCHEN_LAPTOP": "1"}
    from dataclasses import replace
    assert server_mod.laptop_env(replace(cfg, laptop=False)) == {}


def test_tuning_passes_the_site_settings_to_workers():
    from dockitchen.backends import env
    got = env.tuning({"DOCKITCHEN_SITE_OUT": "/s", "DOCKITCHEN_PUBLIC_URL": "http://127.0.0.1:1", "DOCKITCHEN_LAPTOP": "1",
                      "SECRET": "x"})
    assert got == {"DOCKITCHEN_SITE_OUT": "/s", "DOCKITCHEN_PUBLIC_URL": "http://127.0.0.1:1", "DOCKITCHEN_LAPTOP": "1"}


# ---- fix round 1: a locked, swapped rebuild; a failed build publishes nothing; the port may change

def test_concurrent_rebuilds_never_collide_and_readers_never_miss(ws_with_starter, tmp_path):
    import threading

    from dockitchen.publishers.local_site import rebuild_site
    from dockitchen.server.web import _site_file
    site, out = ws_with_starter / "site", tmp_path / "out"
    for i in range(30):
        (site / "posts").mkdir(exist_ok=True)
        (site / "posts" / f"p{i}.md").write_text(f"---\ntitle: Post {i}\ndate: 2026-12-{i % 28 + 1:02d}\n---\n\nText {i}.\n")
    rebuild_site(site, out)
    errors, misses, stop = [], [], threading.Event()

    def builder():
        try:
            for _ in range(8):
                rebuild_site(site, out)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    def reader():
        while not stop.is_set():
            for rel in ("", "posts/p7/"):
                if _site_file(out, rel) is None:
                    misses.append(rel)

    readers = [threading.Thread(target=reader) for _ in range(2)]
    builders = [threading.Thread(target=builder) for _ in range(3)]
    for t in readers + builders:
        t.start()
    for t in builders:
        t.join()
    stop.set()
    for t in readers:
        t.join()
    assert errors == [] and misses == []
    assert "Post 29" in (out / "index.html").read_text()
    assert sorted(p.name for p in out.parent.iterdir() if p.name.startswith(".out.")) == [".out.lock"]   # no leftovers


def test_a_failed_build_publishes_nothing(ws_with_starter, monkeypatch, tmp_path):
    monkeypatch.setenv("DOCKITCHEN_SITE_OUT", str(tmp_path / "out"))
    (ws_with_starter / "site" / "broken.md").write_text("---\ntitle: [unclosed\n---\n\nx\n")
    with pytest.raises(ValueError, match="your site did not build, so nothing was published"):
        publish(ws_with_starter, "hello", "local-site")
    assert not (ws_with_starter / "site" / "posts" / "hello-world.md").exists()
    page = ws_with_starter / "site" / "posts" / "hello-world.md"
    page.write_text("---\ntitle: Hello world\ndoc: hello\n---\n\nThe old text.\n")       # a republish puts it back
    with pytest.raises(ValueError):
        publish(ws_with_starter, "hello", "local-site")
    assert "The old text." in page.read_text()


def test_local_site_address_follows_the_servers_port(ws_with_starter, monkeypatch, tmp_path):
    """`dockitchen start` may move to another port when the saved one is taken: a page published on one port is shown
    at the port the server has now."""
    monkeypatch.setenv("DOCKITCHEN_SITE_OUT", str(tmp_path / "out"))
    monkeypatch.setenv("DOCKITCHEN_PUBLIC_URL", "http://127.0.0.1:8765")
    rec = {**publish(ws_with_starter, "hello", "local-site"), "at": "2026-12-21T10:00"}
    assert rec["site_path"] == "/site/posts/hello-world/"
    monkeypatch.setenv("DOCKITCHEN_PUBLIC_URL", "http://127.0.0.1:8766")
    monkeypatch.setenv("DOCKITCHEN_LAPTOP", "1")
    assert unpublish.page_address(rec) == "http://127.0.0.1:8766/site/posts/hello-world/"
    assert unpublish.live_links({"local-site": rec}) == [
        {"target": "local-site", "url": "http://127.0.0.1:8766/site/posts/hello-world/"}]
    monkeypatch.delenv("DOCKITCHEN_LAPTOP")              # not a laptop server: the recorded url, which is not a page
    assert unpublish.page_address(rec) == "http://127.0.0.1:8765/site/posts/hello-world/"
    assert unpublish.live_links({"local-site": rec}) == []
    monkeypatch.setenv("DOCKITCHEN_LAPTOP", "1")
    assert unpublish.page_address({**rec, "site_path": "/site/../x"}) == rec["url"]     # a bad path: as recorded
    assert unpublish.page_address({"url": "https://example.com/a/", "site_path": "/site/a/"}) == "https://example.com/a/"


# ---- fix round 2: the swap never leaves the site missing, and cleans up after any build

def _built(ws, out):
    from dockitchen.publishers.local_site import rebuild_site
    rebuild_site(ws / "site", out)
    return (out / "index.html").read_text()


def test_stale_folders_from_another_build_are_removed(ws_with_starter, tmp_path):
    out = tmp_path / "out"
    _built(ws_with_starter, out)
    for name in (".out.new-999-1", ".out.old-999-1", ".out.new-12-34"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "x.html").write_text("stale")
    _built(ws_with_starter, out)
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".out.")) == [".out.lock"]


def test_second_rename_fails_old_site_restored(ws_with_starter, tmp_path, monkeypatch):
    from dockitchen.publishers import local_site
    out = tmp_path / "out"
    first = _built(ws_with_starter, out)
    real = os.replace
    monkeypatch.setattr(local_site, "RENAME_WAIT_S", 0)

    def flaky(src, dst):
        if Path(src).name.startswith(".out.new-"):
            raise PermissionError(13, "in use")
        return real(src, dst)

    monkeypatch.setattr(local_site.os, "replace", flaky)
    (ws_with_starter / "site" / "extra.md").write_text("---\ntitle: Extra\n---\n\nx\n")
    with pytest.raises(OSError, match="could not be put in place .* the old one is still there"):
        local_site.rebuild_site(ws_with_starter / "site", out)
    assert (out / "index.html").read_text() == first
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".out.")) == [".out.lock"]


def test_first_rename_fails_publish_reports_it_and_leaves_no_new(ws_with_starter, tmp_path, monkeypatch):
    from dockitchen.publishers import local_site
    out = tmp_path / "out"
    monkeypatch.setenv("DOCKITCHEN_SITE_OUT", str(out))
    first = _built(ws_with_starter, out)
    real, calls = os.replace, []
    monkeypatch.setattr(local_site, "RENAME_WAIT_S", 0)

    def refuse_out(src, dst):
        if Path(src) == out:
            calls.append(src)
            raise PermissionError(13, "in use")
        return real(src, dst)

    monkeypatch.setattr(local_site.os, "replace", refuse_out)
    with pytest.raises(ValueError, match="nothing was published.*could not replace the old one"):
        publish(ws_with_starter, "hello", "local-site")
    assert len(calls) == local_site.RENAME_TRIES                  # tried again before giving up
    assert (out / "index.html").read_text() == first
    assert not (ws_with_starter / "site" / "posts" / "hello-world.md").exists()
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".out.")) == [".out.lock"]


def test_site_file_does_not_wait_when_there_is_no_site(tmp_path):
    import time

    from dockitchen.server.web import _site_file
    t = time.monotonic()
    for _ in range(20):
        assert _site_file(tmp_path / "none", "") is None
    assert time.monotonic() - t < 0.2
