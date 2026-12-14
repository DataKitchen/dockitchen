"""Add image and Make image in the draft panel, in a browser (images from the app, Task 8, 2026-12-14): the floating
buttons beside Comment (Make image only with an image maker), the Add image dialog (a file, a URL, the 10 MB check
before any request), the Missing image box a `pending` placeholder renders as, and Make image's cost line and job.

A URL that works end to end needs a public address (the fetch refuses loopback by design, tests/test_add_image.py
fakes the resolver at the CLI level), so here the dialog sends the URL and shows the server's refusal in place."""
from __future__ import annotations

import os
import subprocess

import pytest
import yaml

from dockitchen import workspace

from .browser import app_server
from .test_actions_page import open_settled, settled, wait_done
from .workspace import _answers, _drafted, _js, build_app_ws
import json_cases as jc

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")
FIGURE = os.path.join(os.path.dirname(__file__), "..", "fixtures", "steps_images", "figure_step.py")
HOLE = "a contract written as a YAML file"
HOLES = f"<text># A title\n\n## Intro\n\nSome words.\n\n[image needed: {HOLE}]\n\n## FAQ\n\nA question.\n</text>"


def _maker(f, doc: str) -> None:
    snap = f.docs / doc / "recipe" / "template" / "template.yaml"
    t = yaml.safe_load(snap.read_text())
    t["image_maker"] = "acme-figure"
    snap.write_text(yaml.safe_dump(t, sort_keys=False))


@pytest.fixture(scope="module")
def iws(tmp_path_factory):
    f = build_app_ws(tmp_path_factory.mktemp("imagedialogs"))
    for doc in ("plain", "add-file", "add-url", "add-big", "made"):
        _drafted(f, doc)
    _js(f, "new", "holes", "--template", "post", "--input", "title=holes", "--input", "audience=engineers")
    jc.add_step(f, "s001", doc="holes", after="seed", action="draft", persona="writers/house", body="Draft.\n")
    _answers(f, HOLES)
    _js(f, "run", "holes", "s001", "--no-review", "--no-steps")
    d = f.root / "plugins" / "acme-figure"          # the test image maker: a 1x1 PNG after the target, max_calls 2
    d.mkdir(parents=True)
    (d / "figure_step.py").write_text(open(FIGURE).read())
    (d / "plugin.yaml").write_text(yaml.safe_dump({
        "name": "acme-figure", "api_version": 1, "kind": "step", "command": ["{python}", "figure_step.py"],
        "files": ["figure_step.py"], "timeout": 60, "max_calls": 2}, sort_keys=False))
    wf = f.root / workspace.FILE
    wdata = yaml.safe_load(wf.read_text()) or {}
    wdata.setdefault("plugins", {})["acme-figure"] = str(d / "plugin.yaml")
    wf.write_text(yaml.safe_dump(wdata, sort_keys=False))
    for doc in ("made", "holes"):
        _maker(f, doc)
    _js(f, "trust", "approve", str(d / "plugin.yaml"), str(d / "figure_step.py"), "--yes")   # its code runs in the job
    f.responses.write_text("[]")
    env = {**os.environ, **f.env}
    for args in (("add", "-A"), ("commit", "-q", "-m", "image documents")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env=env)
    return f


@pytest.fixture(scope="module")
def iproc(_chromium, iws):
    p = app_server(iws.root, iws.env)
    yield p
    p.stop()


def hover_p1(page, f):
    settled(page)
    f.hover('#insp p.blk[data-pid="p1"]')
    f.wait_for_selector('button.pcm[aria-label="Comment on paragraph 1"]:not([hidden])')


def shown(f, sel: str) -> bool:
    return f.evaluate("(s) => { const b = document.querySelector(s); return !!b && !b.hidden && b.getClientRects().length > 0; }", sel)


def wait_image(f, alt: str) -> dict:
    """The open draft shows an image with alt text `alt` that loaded; what comes right before its figure."""
    f.wait_for_function("(a) => [...document.querySelectorAll('#insp figure.fig img')].some((i) => i.alt === a && i.complete && i.naturalWidth > 0)",
                        arg=alt, timeout=60000)
    return f.evaluate("""(a) => { const i = [...document.querySelectorAll('#insp figure.fig img')].find((x) => x.alt === a);
      const fig = i.closest('figure'); let p = fig.previousElementSibling; while (p && !p.classList.contains('blk')) p = p.previousElementSibling;
      return { before: p && p.dataset.pid, src: i.getAttribute('src'), w: i.naturalWidth }; }""", alt)


def image_posts(page) -> list:
    seen: list = []
    page.on("request", lambda r: seen.append(r.url) if r.method == "POST" and r.url.endswith("/image.add") else None)
    return seen


# ---------- the buttons ----------

def test_hover_shows_add_image_and_make_image_only_with_a_maker(page, iproc, iws):
    f = open_settled(page, iproc, "/docs/plain")
    hover_p1(page, f)
    assert shown(f, 'button.pai[aria-label="Add image at paragraph 1"]')
    assert not shown(f, "button.pmi")                                       # no image maker: no Make image
    f2 = open_settled(page, iproc, "/docs/made")
    hover_p1(page, f2)
    assert shown(f2, 'button.pai[aria-label="Add image at paragraph 1"]')
    assert shown(f2, 'button.pmi[aria-label="Make image at paragraph 1"]')
    # each button sits on its own, none over another
    boxes = f2.evaluate("() => ['.pcm', '.pai', '.pmi'].map((s) => { const r = document.querySelector(s).getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; })")
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], boxes


def test_can_reports_image_actions(page, iproc, iws):
    open_settled(page, iproc, "/docs/plain")
    f = next(fr for fr in page.frames if fr.url.rstrip("/").endswith("/canvas"))
    assert f.evaluate("() => [window.__DK_HOST__.can('image.add'), window.__DK_HOST__.can('image.make')]") == [True, False]
    open_settled(page, iproc, "/docs/made")
    f = next(fr for fr in page.frames if fr.url.rstrip("/").endswith("/canvas"))
    assert f.evaluate("() => [window.__DK_HOST__.can('image.add'), window.__DK_HOST__.can('image.make')]") == [True, True]


# ---------- Add image ----------

def test_add_image_from_a_file(page, iproc, iws):
    f = open_settled(page, iproc, "/docs/add-file")
    hover_p1(page, f)
    f.click("button.pai")
    f.wait_for_selector(".imgcf")
    assert f.text_content(".imgcf h2") == "Add an image"
    assert f.is_checked('.imgcf input[name="imwhere"][value="after"]')
    f.set_input_files(".imgcf input[type=file]", files=[{"name": "chart.png", "mimeType": "image/png", "buffer": PNG}])
    f.fill(".imgcf textarea.alt", "A chart of sales")
    f.fill(".imgcf input.cap", "Up in March")
    f.click(".imgcf button.pri")
    got = wait_image(f, "A chart of sales")
    assert got["before"] == "p1" and got["w"] > 0 and got["src"].startswith("images/out/add-file-"), got
    assert f.locator(".imgcf").count() == 0
    assert (iws.docs / "add-file" / got["src"]).read_bytes() == PNG


def test_add_image_url_is_sent_and_a_refusal_shows_in_the_dialog(page, iproc, iws):
    f = open_settled(page, iproc, "/docs/add-url")
    hover_p1(page, f)
    f.click("button.pai")
    f.fill(".imgcf input.url", "http://127.0.0.1:9/a.png")
    f.fill(".imgcf textarea.alt", "Local")
    dialogs: list = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    with page.expect_response(lambda r: r.url.endswith("/image.add")) as resp:
        f.click(".imgcf button.pri")
    body = resp.value.request.post_data_json
    assert body["url"] == "http://127.0.0.1:9/a.png" and "file" not in body and body["target"] == "p1" and body["where"] == "after"
    assert resp.value.status == 400
    f.wait_for_selector(".imgcf .err:not([hidden])")
    assert f.text_content(".imgcf .err").strip()                              # the server's words, in the dialog
    assert f.locator(".imgcf").count() == 1 and not dialogs                   # still open, no alert


def test_add_image_refuses_a_big_file_before_any_request(page, iproc, iws):
    f = open_settled(page, iproc, "/docs/add-big")
    posts = image_posts(page)
    hover_p1(page, f)
    f.click("button.pai")
    f.set_input_files(".imgcf input[type=file]", files=[{"name": "big.png", "mimeType": "image/png", "buffer": PNG + b"\0" * 10_000_000}])
    f.wait_for_selector(".imgcf .err:not([hidden])")
    assert f.text_content(".imgcf .err") == "Images up to 10 MB."
    f.set_input_files(".imgcf input[type=file]", files=[{"name": "logo.svg", "mimeType": "image/svg+xml", "buffer": b"<svg/>"}])
    assert f.text_content(".imgcf .err") == "Only PNG, JPEG, WebP or GIF images."
    f.fill(".imgcf textarea.alt", "Big")
    f.click(".imgcf button.pri")                                              # nothing chosen: says so, sends nothing
    assert "file" in f.text_content(".imgcf .err") and posts == []


# ---------- the Missing image box ----------

def test_placeholder_renders_missing_image_and_add_replaces_it(page, iproc, iws):
    f = open_settled(page, iproc, "/docs/holes")
    box = f.locator("#insp figure.imgmiss")
    assert box.count() == 1
    assert "Missing image" in box.text_content() and HOLE in box.text_content()
    assert f.locator("#insp figure.imgmiss img").count() == 0                 # no broken "pending" image
    assert box.locator("button:has-text('Add image')").count() == 1
    assert box.locator("button:has-text('Make image · up to 2 calls')").count() == 1
    box.locator("button:has-text('Add image')").click()
    f.wait_for_selector(".imgcf")
    assert f.input_value(".imgcf textarea.alt") == HOLE                       # prefilled from the description
    assert f.is_checked('.imgcf input[name="imwhere"][value="replace"]')
    f.set_input_files(".imgcf input[type=file]", files=[{"name": "contract.png", "mimeType": "image/png", "buffer": PNG}])
    f.click(".imgcf button.pri")
    wait_image(f, HOLE)
    f.wait_for_function("() => !document.querySelector('#insp figure.imgmiss')")


# ---------- Make image ----------

def test_make_image_cost_line_then_job_shows_the_image(page, iproc, iws):
    f = open_settled(page, iproc, "/docs/made")
    hover_p1(page, f)
    f.click("button.pmi")
    f.wait_for_selector(".imgcf")
    assert f.text_content(".imgcf h2") == "Make an image"
    assert f.text_content(".imgcf .cost") == "Up to 2 model calls"
    f.fill(".imgcf textarea.desc", "A bar chart of sales")
    with page.expect_response(lambda r: r.url.endswith("/image.make")) as resp:
        f.click(".imgcf button.pri")
    out = resp.value.json()
    assert resp.value.status == 200 and out["job"], out
    assert resp.value.request.post_data_json == {"target": "p1", "description": "A bar chart of sales", "where": "after"}
    wait_done(page, "made", out["job"])
    job = next(r for r in page.evaluate("() => DK.api('/api/jobs').then((r) => r.jobs)") if r["job"] == out["job"])
    assert job["status"] == "done", job
    got = wait_image(f, "A bar chart of sales")
    assert got["w"] > 0 and got["src"].startswith("images/out/made-"), got
