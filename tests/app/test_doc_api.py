"""The document view's routes (Step 2.5, Task 4): the canvas page served with the app host, data.json built in memory,
the document's own images (and nothing else), and the document's state with the comment and claim switches."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

import pytest
import yaml

import json_cases as jc

from .http import get, running

DRAFT = f"<text>{jc.DRAFT}</text>"


def _js(f, *argv):
    code, out, err = jc.run_json([*argv, "--json"], f.env, f.root)
    assert code in (0, 1), (argv, out, err)
    return json.loads(out)


@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    f = jc.build(tmp_path_factory.mktemp("docapi"))
    _js(f, "new", "draft", "--template", "post", "--input", "title=A title")
    wsfile = f.root / "dockitchen.workspace.yaml"
    conf = yaml.safe_load(wsfile.read_text())
    conf["title_words"] = {"draft": "<b>Bold</b>"}            # workspace text in the page's <title>
    wsfile.write_text(yaml.safe_dump(conf))
    jc.add_step(f, "s001", doc="draft", after="seed", action="draft", persona="writers/house", body="Draft.\n")
    f.responses.write_text(json.dumps([DRAFT]))
    _js(f, "run", "draft", "s001", "--no-review", "--no-steps")
    d = f.docs / "draft"
    (d / "img").mkdir()
    (d / "img" / "fig.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (d / "videos").mkdir()
    (d / "videos" / "clip.mp4").write_bytes(VIDEO)
    (d / "pic.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')
    (d / "notes.py").write_text("print('no')\n")
    (f.root / "secret.png").write_bytes(b"\x89PNG outside")
    os.symlink(f.root / "secret.png", d / "out.png")
    for args in (("add", "-A"), ("commit", "-q", "-m", "docs")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env={**os.environ, **f.env})
    return f


@pytest.fixture(scope="module")
def app(ws):
    with running(ws.root) as a:
        yield a


@pytest.fixture(autouse=True)
def _env(ws, monkeypatch):
    """The suite's autouse fixtures point every test at its own workspace; these tests use this module's."""
    for k, v in ws.env.items():
        monkeypatch.setenv(k, v)
    from dockitchen import workspace
    workspace._load.cache_clear()


def test_canvas_served_with_nonce_and_host_mode(app):
    r = get(app, "/docs/draft/canvas/")
    assert r.status == 200 and r.header("Content-Type").startswith("text/html")
    page = r.text
    assert page.startswith("<!DOCTYPE html>") and '<html lang="en" data-host="app">' in page
    # the title is the document's, escaped: workspace text never goes into the page raw
    assert "<title>&lt;b&gt;Bold&lt;/b&gt; · DocKitchen</title>" in page and "<b>Bold</b>" not in page
    csp = r.header("Content-Security-Policy")
    nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
    scripts = re.findall(r"<script\b[^>]*>", page)
    assert scripts and all(f'nonce="{nonce}"' in s for s in scripts)
    assert '<script defer src="/static/canvas/host.js"' in page.replace(f' nonce="{nonce}"', "")
    assert 'href="/static/canvas/app.css"' in page
    assert "fonts.googleapis" not in page and "<!--INSTRUCTIONS-->" not in page and "<!--TEMPLATE_VIEWER-->" not in page
    assert page.index("/static/canvas/host.js") < page.index("<body>") < page.index('<div class="app">')


def test_data_json_in_memory_no_flow_folder_written(app, ws):
    d = ws.docs / "draft"
    shutil.rmtree(d / "flow", ignore_errors=True)             # the CLI's run wrote one; the app must not
    before = sorted(p.relative_to(d) for p in d.rglob("*"))
    r = get(app, "/docs/draft/canvas/data.json")
    assert r.status == 200 and r.header("Cache-Control") == "no-store"
    data = r.json()
    assert data["doc"] == "draft" and any(n["id"] == "s001-out" for n in data["nodes"])
    assert sorted(p.relative_to(d) for p in d.rglob("*")) == before
    assert not (d / "flow").exists()


@pytest.mark.parametrize("path", ["../secret.png", "%2e%2e/secret.png", "/etc/passwd.png", "%2Fetc%2Fhosts.png",
                                  "out.png", "notes.py", "img/missing.png", "img", "recipe/seed.md"])
def test_files_only_inside_doc(app, path):
    r = get(app, f"/docs/draft/canvas/{path}")
    # the router refuses a `..` or a leading `/` (400); the handler refuses the rest (404); no bytes either way
    assert r.status in (400, 404) and b"PNG" not in r.body and b"print" not in r.body, (path, r.status)
    if not path.startswith(("..", "%2e", "/", "%2F")):
        assert r.status == 404


def test_image_inside_doc_served(app):
    r = get(app, "/docs/draft/canvas/img/fig.png")
    assert r.status == 200 and r.header("Content-Type") == "image/png" and r.body.startswith(b"\x89PNG")


VIDEO = bytes(range(256)) * 4      # 1024 bytes


def test_video_served_whole_and_in_ranges(app):
    r = get(app, "/docs/draft/canvas/videos/clip.mp4")
    assert r.status == 200 and r.header("Content-Type") == "video/mp4" and r.body == VIDEO
    assert r.header("Accept-Ranges") == "bytes"
    r = get(app, "/docs/draft/canvas/videos/clip.mp4", headers={"Range": "bytes=0-1"})
    assert r.status == 206 and r.body == VIDEO[:2] and r.header("Content-Range") == "bytes 0-1/1024"
    r = get(app, "/docs/draft/canvas/videos/clip.mp4", headers={"Range": "bytes=1000-"})
    assert r.status == 206 and r.body == VIDEO[1000:] and r.header("Content-Range") == "bytes 1000-1023/1024"
    r = get(app, "/docs/draft/canvas/videos/clip.mp4", headers={"Range": "bytes=-24"})
    assert r.status == 206 and r.body == VIDEO[-24:]
    r = get(app, "/docs/draft/canvas/videos/clip.mp4", headers={"Range": "bytes=2000-"})
    assert r.status == 416 and r.header("Content-Range") == "bytes */1024" and r.body == b""


def test_svg_sandboxed(app):
    r = get(app, "/docs/draft/canvas/pic.svg")
    assert r.status == 200 and r.header("Content-Type").startswith("image/svg+xml")
    assert r.header("Content-Security-Policy").startswith("sandbox")
    assert "script-src" not in r.header("Content-Security-Policy")


def test_doc_state_route(app):
    s = get(app, "/api/docs/draft").json()
    assert s["doc"] == "draft" and s["key"] == "draft" and s["read_only"] is False
    assert s["comments_enabled"] is True and s["claims_enabled"] is True
    assert s["open_on"] == {"step": "s001", "panel": "text"}
    assert get(app, "/api/docs/draft?step=seed").json()["open_on"]["step"] == "seed"
    assert get(app, "/api/docs/nope").status == 404
    assert get(app, "/docs/nope/canvas/").status == 404
    assert get(app, "/docs/nope/canvas/data.json").status == 404


def test_newer_saved_with_read_only(app, ws):
    lock = ws.docs / "draft" / "recipe" / "lock.yaml"
    old = lock.read_text()
    data = yaml.safe_load(old)
    data["saved_with"] = "dockitchen 99.0.0"
    lock.write_text(yaml.safe_dump(data))
    from dockitchen.app import docstate
    docstate.changed()      # a hand edit: what serve's watcher does when it sees one (0.7.1 quick check, docstate.py)
    try:
        s = get(app, "/api/docs/draft").json()
        assert s["read_only"] is True and s["comments_enabled"] is False and s["claims_enabled"] is False
        assert s["guide"] == "Saved with dockitchen 99.0.0. Upgrade to edit."
        assert get(app, "/docs/draft/canvas/").status == 200          # still readable
    finally:
        lock.write_text(old)
        docstate.changed()
