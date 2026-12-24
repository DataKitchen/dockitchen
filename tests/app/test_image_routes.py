"""Add image and Make image through the API (images from the app, Task 7, 2026-12-14): `image.add` takes an upload
(base64 in JSON, 14 MB body limit) or a URL and runs `add-image`; `image.make` starts a job of the document's image
maker with its `max_calls` as the estimate. The CLI runs in a child process, so the URL success path (which needs a
faked public resolver) is covered at the CLI level (tests/test_add_image.py); here a private address is refused."""
from __future__ import annotations

import base64
import time
from pathlib import Path

import pytest
import yaml

from dockitchen import jobs, mcp_tools, workspace
from dockitchen.app import docstate
from dockitchen.server import middleware as security

from .http import post, request, write_headers, running
from .workspace import _drafted, build_app_ws

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")
FIGURE = Path(__file__).resolve().parent.parent / "fixtures" / "steps_images" / "figure_step.py"


@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    f = build_app_ws(tmp_path_factory.mktemp("imageroutes"))
    for doc in ("pics", "made", "newer", "gone"):
        _drafted(f, doc)
    lock = f.docs / "newer" / "recipe" / "lock.yaml"
    data = yaml.safe_load(lock.read_text()) if lock.is_file() else {}
    lock.write_text(yaml.safe_dump({**(data or {}), "saved_with": "dockitchen 99.0.0"}))
    # the image maker: a step plugin named in one document's template snapshot only (no company-wide default)
    d = f.root / "plugins" / "acme-figure"
    d.mkdir(parents=True)
    (d / "figure_step.py").write_text(FIGURE.read_text())
    (d / "plugin.yaml").write_text(yaml.safe_dump({
        "name": "acme-figure", "api_version": 1, "kind": "step", "command": ["{python}", "figure_step.py"],
        "files": ["figure_step.py"], "timeout": 60, "max_calls": 2}, sort_keys=False))
    wf = f.root / workspace.FILE
    wdata = yaml.safe_load(wf.read_text()) or {}
    wdata.setdefault("plugins", {})["acme-figure"] = str(d / "plugin.yaml")
    wf.write_text(yaml.safe_dump(wdata, sort_keys=False))
    snap = f.docs / "made" / "recipe" / "template" / "template.yaml"
    t = yaml.safe_load(snap.read_text())
    t["image_maker"] = "acme-figure"
    snap.write_text(yaml.safe_dump(t, sort_keys=False))
    return f


@pytest.fixture(scope="module")
def app(ws):
    with running(ws.root) as a:
        yield a


@pytest.fixture(autouse=True)
def _env(ws, monkeypatch):
    for k, v in ws.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(ws.root)
    workspace._load.cache_clear()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _out(ws, doc) -> list[str]:
    d = ws.docs / doc / "images" / "out"
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def _draft(doc):
    from dockitchen.engine.steps import get_current
    from dockitchen.engine.store import latest_document
    return latest_document(doc, get_current(doc))


def _no_leftovers(ws):
    folder = ws.root / mcp_tools.STATE
    assert not folder.is_dir() or not [p for p in folder.iterdir() if p.is_dir()], "the upload's folder was not removed"


# ---------- image.add ----------

def test_image_add_from_upload(ws, app):
    r = post(app, "/api/docs/pics/image.add", {"target": "p1", "alt": "A chart of [sales]", "caption": "Up in March",
                                                "file": {"name": "chart.png", "data_base64": _b64(PNG)}})
    assert r.status == 200, r.text
    out = r.json()
    assert out["step"] and out["path"] and out["image"] == "images/out/pics-a-chart-of-sales.png"
    assert _out(ws, "pics") == ["pics-a-chart-of-sales.png"]
    assert (ws.docs / "pics" / out["image"]).read_bytes() == PNG
    d = _draft("pics")
    img = d.elements[d.ids().index("p1") + 1]
    assert img.kind == "image" and img.image.path == out["image"] and img.image.caption == "Up in March"
    _no_leftovers(ws)


def test_image_add_refuses_bad_input_before_anything_runs(ws, app):
    before = _out(ws, "pics")
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    cases = [
        ({"target": "p1", "alt": "Logo", "file": {"name": "x.svg", "data_base64": _b64(svg)}}, "not a PNG, JPEG, WebP or GIF"),
        ({"target": "p1", "alt": "X", "file": {"name": "x.png", "data_base64": "not base64!"}}, "base64"),
        ({"target": "p1", "alt": "X"}, "a file or a URL"),
        ({"target": "p1", "alt": "X", "url": "http://images.example.test/a.png",
          "file": {"name": "x.png", "data_base64": _b64(PNG)}}, "a file or a URL"),
        ({"target": "p1", "alt": " ", "file": {"name": "x.png", "data_base64": _b64(PNG)}}, "description"),
        ({"target": "-p1", "alt": "X", "file": {"name": "x.png", "data_base64": _b64(PNG)}}, "target"),
        ({"target": "p1", "alt": "X", "where": "before", "file": {"name": "x.png", "data_base64": _b64(PNG)}}, "where"),
        ({"target": "p1", "alt": "X", "url": "ftp://images.example.test/a.png"}, "http or https"),
        ({"target": "p1", "alt": "X", "url": "--help"}, "http or https"),
        ({"target": "p1", "alt": "X", "url": "http://images.example.test/{file:alt.txt}"}, "{file:...}"),
        ({"target": "p1", "alt": "X", "url": "http://images.example.test/{step}.png"}, "{step}"),
    ]
    for body, words in cases:
        r = post(app, "/api/docs/pics/image.add", body)
        assert r.status == 400 and words in r.json()["error"], (body, r.status, r.text)
    assert _out(ws, "pics") == before


def test_image_add_url_private_address_refused(ws, app):
    """The CLI fetches the URL and refuses an address that is not public: 400, no file, no step."""
    from dockitchen.engine.steps import list_steps
    before, steps = _out(ws, "pics"), len(list_steps("pics"))
    r = post(app, "/api/docs/pics/image.add", {"target": "p1", "alt": "Local", "url": "http://127.0.0.1:9/a.png"})
    assert r.status == 400 and r.json()["error"], r.text
    assert _out(ws, "pics") == before and len(list_steps("pics")) == steps


def test_image_add_too_large(ws, app):
    h = write_headers(app, **{"Content-Length": str(14_000_001)})       # refused before the body is read
    assert request(app.port, "POST", "/api/docs/pics/image.add", h, "{}").status == 413
    big = b"\x89PNG\r\n\x1a\n" + b"\x00" * (10_400_000 - 8)              # over 10 MB of image in a body under 14 MB
    body = {"target": "p1", "alt": "Big", "file": {"name": "big.png", "data_base64": _b64(big)}}
    r = post(app, "/api/docs/pics/image.add", body)
    assert r.status == 400 and "larger than 10 MB" in r.json()["error"], r.text
    assert "pics-big.png" not in _out(ws, "pics")


def test_body_limit_only_for_image_add():
    assert security.body_limit("/api/docs/pics/image.add") == 14_000_000
    for path in ("/api/docs/pics/image.make", "/api/docs/pics/draft", "/api/docs/a/b/image.add",
                 "/api/docs/pics/image.add/x", "/api/workspace", "/api/docs/../image.add", "/api/docs/Pics/image.add",
                 "/api/docs/-pics/image.add"):
        assert security.body_limit(path) == security.MAX_BODY, path


def test_body_limit_for_an_image_upload_link():
    """0.6.2: `PUT /mcp/upload/<id>` takes the raw image, up to images_store's 10 MB; nothing else near it does."""
    assert security.body_limit("/mcp/upload/u" + "a" * 16) == 10_000_000
    for path in ("/mcp/upload/u" + "a" * 15, "/mcp/upload/u" + "a" * 16 + "/x", "/mcp/upload/", "/mcp",
                 "/mcp/upload/x" + "a" * 16, "/api/mcp/upload/u" + "a" * 16):
        assert security.body_limit(path) == security.MAX_BODY, path


def test_other_routes_keep_one_mib(app):
    h = write_headers(app, **{"Content-Length": str(security.MAX_BODY + 1)})
    assert request(app.port, "POST", "/api/docs/pics/image.make", h, "{}").status == 413


def test_image_add_target_missing_409(ws, app):
    r = post(app, "/api/docs/pics/image.add", {"target": "p99", "alt": "X",
                                                "file": {"name": "x.png", "data_base64": _b64(PNG)}})
    assert r.status == 409 and "target p99 is not in the current draft" in r.json()["error"], r.text


def test_image_add_newer_document_409(ws, app):
    r = post(app, "/api/docs/newer/image.add", {"target": "p1", "alt": "X",
                                                 "file": {"name": "x.png", "data_base64": _b64(PNG)}})
    assert r.status == 409 and _out(ws, "newer") == []
    r = post(app, "/api/docs/newer/image.make", {"target": "p1", "description": "A figure"})
    assert r.status == 409


# ---------- image.make ----------

def test_image_make_without_maker_400(ws, app):
    r = post(app, "/api/docs/pics/image.make", {"target": "p1", "description": "A figure"})
    assert r.status == 400 and r.json()["error"] == "this document has no image maker"


def test_image_make_runs_the_maker(ws, app):
    r = post(app, "/api/docs/made/image.make", {"target": "p1", "description": "A bar chart of sales"})
    assert r.status == 200, r.text
    out = r.json()
    assert out["estimate_calls"] == 2 and out["doc"] == "made" and out["job"]
    deadline = time.time() + 120
    while jobs.status(out["job"], ws.root)["status"] in ("running", "queued") and time.time() < deadline:
        time.sleep(0.3)
    st = jobs.status(out["job"], ws.root)
    assert st["status"] == "done" and st["code"] == 0, st
    assert st["tool"] == "image.make" and docstate.WORDS["image.make"] == "Making an image"
    imgs = [e for e in _draft("made").elements if e.kind == "image"]
    assert imgs and imgs[-1].image.alt == "A bar chart of sales"
    assert imgs[-1].image.path.startswith("images/out/made-") and (ws.docs / "made" / imgs[-1].image.path).is_file()
    from dockitchen.engine.steps import list_steps
    step = [s for s in list_steps("made") if s.action == "plugin"][-1]
    assert step.plugin == "acme-figure" and step.scope == "paragraph" and step.target == "p1"
    assert step.extra.get("params") == {"where": "after"} and step.body.strip() == "A bar chart of sales"


def test_image_make_checks(ws, app):
    for body, words in [({"target": "p1", "description": ""}, "description"),
                        ({"target": "p1", "description": "x", "where": "below"}, "where"),
                        ({"target": "--x", "description": "x"}, "target")]:
        r = post(app, "/api/docs/made/image.make", body)
        assert r.status == 400 and words in r.json()["error"], (body, r.text)


# ---------- the draft the canvas showed (2026-12-14) ----------

def test_image_add_on_a_stale_draft_409(ws, app):
    from dockitchen.engine.steps import get_current, list_steps
    before, steps = _out(ws, "pics"), len(list_steps("pics"))
    r = post(app, "/api/docs/pics/image.add", {"target": "p1", "alt": "X", "step": "s000",
                                                "file": {"name": "x.png", "data_base64": _b64(PNG)}})
    assert r.status == 409 and "the draft changed" in r.json()["error"], r.text
    assert _out(ws, "pics") == before and len(list_steps("pics")) == steps
    shown = get_current("pics")
    r = post(app, "/api/docs/pics/image.add", {"target": "p1", "alt": "Shown draft", "step": shown,
                                                "file": {"name": "x.png", "data_base64": _b64(PNG)}})
    assert r.status == 200, r.text
    assert list_steps("pics")[-1].after == shown


def test_image_make_on_a_stale_draft_409(ws, app):
    r = post(app, "/api/docs/made/image.make", {"target": "p1", "description": "A figure", "step": "s000"})
    assert r.status == 409 and "the draft changed" in r.json()["error"], r.text
    r = post(app, "/api/docs/made/image.make", {"target": "p1", "description": "A figure", "step": "../x"})
    assert r.status == 400, r.text


# ---------- image.remove (0.2.10) ----------

def test_image_remove(ws, app):
    from dockitchen.engine.steps import get_current, list_steps
    r = post(app, "/api/docs/gone/image.add", {"target": "p1", "alt": "To go", "where": "replace",
                                                "file": {"name": "x.png", "data_base64": _b64(PNG)}})
    assert r.status == 200, r.text
    stored = r.json()["image"]
    assert _draft("gone").get("p1").kind == "image"
    steps = len(list_steps("gone"))
    for body, status, words in [({"target": "p2", "step": get_current("gone")}, 400, "not an image"),
                                ({"target": "p99"}, 409, "target p99 is not in the current draft"),
                                ({"target": "p1", "step": "s001"}, 409, "the draft changed"),
                                ({"target": "-p1"}, 400, "target"),
                                ({"target": "p1", "step": "../x"}, 400, "step")]:
        r = post(app, "/api/docs/gone/image.remove", body)
        assert r.status == status and words in r.json()["error"], (body, r.status, r.text)
    assert len(list_steps("gone")) == steps
    r = post(app, "/api/docs/gone/image.remove", {"target": "p1", "step": get_current("gone")})
    assert r.status == 200, r.text
    out = r.json()
    assert out["step"] == get_current("gone") and out["removed"] == "p1"
    assert "p1" not in _draft("gone").ids() and (ws.docs / "gone" / stored).is_file()    # the file stays


def test_image_remove_newer_document_409(ws, app):
    r = post(app, "/api/docs/newer/image.remove", {"target": "p1"})
    assert r.status == 409
