"""Images in the draft panel, in a browser (images from the app, Task 8, 2026-12-14; one Image button since 0.2.10):
the Image button beside Comment opens one dialog whose choices are "Use my own picture" (a file, a URL, the 10 MB
check before any request), "Make one" (only with an image maker: its cost line and job) and, on a picture or a
placeholder, "Remove this image" (confirmed inside the dialog); the Missing image box has one "Add image…" button.

A URL that works end to end needs a public address (the fetch refuses loopback by design, tests/test_add_image.py
fakes the resolver at the CLI level), so here the dialog sends the URL and shows the server's refusal in place."""
from __future__ import annotations

import os
import subprocess

import pytest
import yaml
from playwright.sync_api import expect

from dockitchen import workspace

from .browser import app_server
from .test_actions_page import open_settled, settled, wait_done
from .workspace import _answers, _drafted, _js, build_app_ws
import json_cases as jc

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")
FIGURE = os.path.join(os.path.dirname(__file__), "..", "fixtures", "steps_images", "figure_step.py")
HOLE = "a contract written as a YAML file"
HOLES = f"<text># A title\n\n## Intro\n\nSome words.\n\n[image needed: {HOLE}]\n\n## FAQ\n\nA question.\n</text>"


def _maker(f, doc: str, name: str = "acme-figure") -> None:
    snap = f.docs / doc / "recipe" / "template" / "template.yaml"
    t = yaml.safe_load(snap.read_text())
    t["image_maker"] = name
    snap.write_text(yaml.safe_dump(t, sort_keys=False))


def _plugin(f, name: str, tail: str = ""):
    """A test image maker: a 1x1 PNG after the target, max_calls 2. `tail` makes its code differ (its own approval)."""
    d = f.root / "plugins" / name
    d.mkdir(parents=True)
    (d / "figure_step.py").write_text(open(FIGURE).read() + tail)
    (d / "plugin.yaml").write_text(yaml.safe_dump({
        "name": name, "api_version": 1, "kind": "step", "command": ["{python}", "figure_step.py"],
        "files": ["figure_step.py"], "timeout": 60, "max_calls": 2}, sort_keys=False))
    wf = f.root / workspace.FILE
    wdata = yaml.safe_load(wf.read_text()) or {}
    wdata.setdefault("plugins", {})[name] = str(d / "plugin.yaml")
    wf.write_text(yaml.safe_dump(wdata, sort_keys=False))
    return d


def _holes(f, doc: str) -> None:
    """A draft with one placeholder (img:1) after "Some words." (p1)."""
    _js(f, "new", doc, "--template", "post", "--input", f"title={doc}", "--input", "audience=engineers")
    jc.add_step(f, "s001", doc=doc, after="seed", action="draft", persona="writers/house", body="Draft.\n")
    _answers(f, HOLES)
    _js(f, "run", doc, "s001", "--no-review", "--no-steps")


@pytest.fixture(scope="module")
def iws(tmp_path_factory):
    f = build_app_ws(tmp_path_factory.mktemp("imagedialogs"))
    for doc in ("plain", "add-file", "add-url", "add-big", "made", "fresh", "rm", "rm-dbl", "redraw"):
        _drafted(f, doc)
    for doc in ("holes", "holes-ro", "holes-stale", "holes-old", "holes-rm"):
        _holes(f, doc)
    d = _plugin(f, "acme-figure")
    _plugin(f, "acme-sketch", "# never approved: the app asks first\n")
    for doc in ("made", "holes", "holes-ro", "holes-stale", "holes-old"):
        _maker(f, doc)
    _maker(f, "fresh", "acme-sketch")
    _js(f, "trust", "approve", str(d / "plugin.yaml"), str(d / "figure_step.py"), "--yes")   # its code runs in the job
    # read only: saved by a newer dockitchen; stale: the brief changed after the draft; old: a newer step on top
    lock = f.docs / "holes-ro" / "recipe" / "lock.yaml"
    lock.write_text(yaml.safe_dump({**((yaml.safe_load(lock.read_text()) if lock.is_file() else None) or {}), "saved_with": "dockitchen 99.0.0"}))
    seed = f.docs / "holes-stale" / "recipe" / "seed.md"
    seed.write_text(seed.read_text() + "\nAlso say who it is for.\n")
    png = f.root / ".dockitchen" / "one.png"
    png.parent.mkdir(exist_ok=True)
    png.write_bytes(PNG)
    _js(f, "add-image", "holes-old", "--target=p1", f"--file={png}", "--alt=One dot")
    _js(f, "add-image", "rm", "--target=p1", f"--file={png}", "--alt=A dot to remove")
    _js(f, "add-image", "rm-dbl", "--target=p1", f"--file={png}", "--alt=A dot clicked twice")
    _js(f, "add-image", "redraw", "--target=p1", f"--file={png}", "--alt=A dot under a still pointer")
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
                        arg=alt, timeout=120000)      # a job that runs a plugin: slow on Windows runners
    return f.evaluate("""(a) => { const i = [...document.querySelectorAll('#insp figure.fig img')].find((x) => x.alt === a);
      const fig = i.closest('figure'); let p = fig.previousElementSibling; while (p && !p.classList.contains('blk')) p = p.previousElementSibling;
      return { before: p && p.dataset.pid, src: i.getAttribute('src'), w: i.naturalWidth }; }""", alt)


def image_posts(page) -> list:
    seen: list = []
    page.on("request", lambda r: seen.append(r.url) if r.method == "POST" and r.url.endswith("/image.add") else None)
    return seen


# ---------- the buttons ----------

def choices(f) -> list:
    return f.evaluate("() => [...document.querySelectorAll('.imgcf input[name=imkind]')].map((i) => i.value)")


def open_image(f, kind: str | None = None):
    """Click the hovered paragraph's Image button; pick `kind` (own, make, remove) in the dialog."""
    f.click("button.pimg")
    f.wait_for_selector(".imgcf")
    assert f.text_content(".imgcf h2") == "Image"
    if kind:
        f.check(f'.imgcf input[name="imkind"][value="{kind}"]')


def test_one_image_button_and_make_one_only_with_a_maker(page, iproc, iws):
    f = open_settled(page, iproc, "/docs/plain")
    hover_p1(page, f)
    assert shown(f, 'button.pimg[aria-label="Image at paragraph 1"]')
    assert f.locator("button.pai, button.pmi, button.prm").count() == 0      # no separate image buttons any more
    open_image(f)
    assert choices(f) == []                                                  # one choice: no list, just its part
    assert shown(f, ".imgcf .impane.own") and f.locator(".imgcf .impane.make").count() == 0
    f.click(".imgcf button:has-text('Cancel')")
    f2 = open_settled(page, iproc, "/docs/made")
    hover_p1(page, f2)
    open_image(f2)
    assert choices(f2) == ["own", "make"]                                    # a paragraph: no Remove
    assert f2.is_checked('.imgcf input[name="imkind"][value="own"]') and f2.text_content(".imgcf button.pri") == "Add image"
    f2.check('.imgcf input[name="imkind"][value="make"]')
    assert shown(f2, ".imgcf .impane.make") and not shown(f2, ".imgcf .impane.own")
    assert f2.text_content(".imgcf button.pri") == "Make image"
    f2.click(".imgcf button:has-text('Cancel')")
    hover_p1(page, f2)
    # each button sits on its own, none over another
    boxes = f2.evaluate("() => ['.pcm', '.pimg'].map((s) => { const r = document.querySelector(s).getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; })")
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
    open_image(f)
    assert f.is_checked('.imgcf input[name="imwhere"][value="after"]')
    f.set_input_files(".imgcf input[type=file]", files=[{"name": "chart.png", "mimeType": "image/png", "buffer": PNG}])
    f.fill(".imgcf textarea.alt", "A chart of sales")
    f.fill(".imgcf input.cap", "Up in March")
    f.click(".imgcf button.pri")
    got = wait_image(f, "A chart of sales")
    assert got["before"] == "p1" and got["w"] > 0 and got["src"].startswith("images/out/add-file-"), got
    expect(f.locator(".imgcf")).to_have_count(0)        # the dialog closes asynchronously
    assert (iws.docs / "add-file" / got["src"]).read_bytes() == PNG


def test_add_image_url_is_sent_and_a_refusal_shows_in_the_dialog(page, iproc, iws):
    f = open_settled(page, iproc, "/docs/add-url")
    hover_p1(page, f)
    open_image(f)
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
    open_image(f)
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
    assert box.locator("button").count() == 1                               # one button
    btn = box.locator("button")
    assert btn.text_content() == "Add image…" and btn.get_attribute("aria-label").startswith("Add image at ")
    btn.click()
    f.wait_for_selector(".imgcf")
    assert choices(f) == ["own", "make", "remove"]
    assert "up to 2 model calls" in f.text_content(".imgcf .imkind")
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
    open_image(f, "make")
    assert f.text_content(".imgcf .cost") == "Up to 2 model calls"
    f.fill(".imgcf textarea.desc", "A bar chart of sales")
    with page.expect_response(lambda r: r.url.endswith("/image.make")) as resp:
        f.click(".imgcf button.pri")
    out = resp.value.json()
    assert resp.value.status == 200 and out["job"], out
    # step: the draft on screen, so a stale canvas gets a 409 instead of an image on another draft (2026-12-14)
    assert resp.value.request.post_data_json == {"target": "p1", "description": "A bar chart of sales", "where": "after",
                                                 "step": "s001"}
    wait_done(page, "made", out["job"])
    job = next(r for r in page.evaluate("() => DK.api('/api/jobs').then((r) => r.jobs)") if r["job"] == out["job"])
    assert job["status"] == "done", job
    got = wait_image(f, "A bar chart of sales")
    assert got["w"] > 0 and got["src"].startswith("images/out/made-"), got


def test_make_image_with_an_unapproved_maker_asks_then_runs(page, iproc, iws):
    """The first Make image with a maker nobody approved yet: the job stops on its code, the app's trust dialog asks,
    Run it approves and starts the job again, and the image shows."""
    f = open_settled(page, iproc, "/docs/fresh")
    hover_p1(page, f)
    open_image(f, "make")
    f.fill(".imgcf textarea.desc", "A pie chart of costs")
    with page.expect_response(lambda r: r.url.endswith("/image.make")) as resp:
        f.click(".imgcf button.pri")
    assert resp.value.status == 200
    dlg = page.locator("dialog.trustdlg")
    dlg.wait_for(state="visible", timeout=60000)
    assert "acme-sketch" in dlg.inner_text() or "figure_step.py" in dlg.inner_text()
    page.get_by_role("button", name="Run it").click()
    dlg.wait_for(state="hidden", timeout=30000)
    got = wait_image(f, "A pie chart of costs")
    assert got["w"] > 0 and got["src"].startswith("images/out/fresh-"), got


@pytest.mark.parametrize("doc,path", [("holes-ro", "/docs/holes-ro"), ("holes-stale", "/docs/holes-stale"),
                                      ("holes-old", "/docs/holes-old/steps/s001")])
def test_no_image_buttons_where_the_draft_cannot_change(page, iproc, iws, doc, path):
    f = open_settled(page, iproc, path)
    f.wait_for_selector("#insp figure.imgmiss")                                 # the box shows, without its buttons
    if doc == "holes-ro":
        assert page.is_visible("#c-ro") and "Upgrade" in page.text_content("#c-ro")
    elif doc == "holes-stale":
        assert "earlier brief" in f.text_content("#cstate")
    else:
        assert f.evaluate("() => { const c = DKCanvas.current(); return c.node; }") == "s001-out"
        assert "Older draft" in f.text_content("#cstate")
    assert f.locator("#insp .imbtns").count() == 0
    assert f.locator("#insp figure.imgmiss button").count() == 0
    f.hover('#insp p.blk[data-pid="p1"]')
    f.hover("#insp figure.imgmiss")
    page.wait_for_timeout(300)
    assert not shown(f, "button.pimg")


def test_buttons_stay_inside_a_narrow_panel(page, iproc, iws):
    """On a very narrow panel (250px) the paragraph fills it, so the buttons go in a row above it: none past the left edge, none
    over another."""
    page.set_viewport_size({"width": 250, "height": 800})
    f = open_settled(page, iproc, "/docs/made")
    hover_p1(page, f)
    boxes = f.evaluate("""() => { const ib = document.getElementById('ibody').getBoundingClientRect();
      return [...document.querySelectorAll('.pcm, .pcr, .pimg')].filter((b) => !b.hidden)
        .map((b) => { const r = b.getBoundingClientRect(); return [r.left - ib.left, r.top, r.right - ib.left, r.bottom]; }); }""")
    assert len(boxes) >= 2, boxes
    for i, a in enumerate(boxes):
        assert a[0] >= 0, boxes
        for b in boxes[i + 1:]:
            assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], boxes


# ---------- Remove (0.2.10): inside the Image dialog ----------

def test_remove_a_picture_from_the_image_dialog(page, iproc, iws):
    dialogs: list = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))   # never a browser confirm()
    f = open_settled(page, iproc, "/docs/rm")
    wait_image(f, "A dot to remove")
    f.hover("#insp figure.fig.blk")
    f.wait_for_selector("button.pimg:not([hidden])")
    assert f.locator("button.prm").count() == 0                              # no hover Remove button on a picture
    pid = f.get_attribute("#insp figure.fig.blk", "data-pid")
    open_image(f)
    assert choices(f) == ["own", "remove"]
    f.check('.imgcf input[name="imkind"][value="remove"]')
    assert not shown(f, ".imgcf .impane.own") and not shown(f, '.imgcf input[name="imwhere"]')
    assert "No model calls" in f.text_content(".imgcf .impane.rm") and f.text_content(".imgcf button.pri") == "Remove image"
    posts: list = []
    page.on("request", lambda r: posts.append(r.url) if r.url.endswith("/image.remove") else None)
    f.click(".imgcf button.pri")                                             # the first press asks, inside the dialog
    assert shown(f, ".imgcf .rmsure") and f.text_content(".imgcf button.pri") == "Yes, remove it" and posts == []
    page.wait_for_timeout(500)                                               # a deliberate second press, not a double click
    with page.expect_response(lambda r: r.url.endswith("/image.remove")) as resp:
        f.click(".imgcf button.pri")
    assert resp.value.status == 200, resp.value.text()
    sent = resp.value.request.post_data_json
    assert sent["target"] == pid and sent["step"] not in (None, "s001") and resp.value.json()["removed"] == pid
    f.wait_for_function("() => !document.querySelector('#insp figure.fig')", timeout=30000)
    expect(f.locator(".imgcf")).to_have_count(0)
    assert dialogs == []


def test_remove_a_missing_image_box(page, iproc, iws):
    f = open_settled(page, iproc, "/docs/holes-rm")
    f.locator("#insp figure.imgmiss button").click()
    f.wait_for_selector(".imgcf")
    f.check('.imgcf input[name="imkind"][value="remove"]')
    assert f.text_content(".imgcf button.pri") == "Remove placeholder"
    f.click(".imgcf button.pri")
    assert "Remove this placeholder from the draft?" in f.text_content(".imgcf .rmsure")
    page.wait_for_timeout(500)
    f.click(".imgcf button.pri")
    f.wait_for_function("() => !document.querySelector('#insp figure.imgmiss')", timeout=30000)


def test_a_redraw_under_a_still_pointer_keeps_the_buttons_on_their_block(page, iproc, iws):
    """The picture is taller than the panel, so pointing at it scrolls the text. A live refresh redraws the panel while
    the pointer stands still: the text keeps its place, and the Image button stays on the picture. (It used to jump
    back to the top, so the paragraph that slid under the pointer took the button: its dialog has no Remove.)"""
    f = open_settled(page, iproc, "/docs/redraw")
    wait_image(f, "A dot under a still pointer")
    f.evaluate("() => document.addEventListener('mousemove', (e) => { window.__pt = [e.clientX, e.clientY]; })")
    f.hover("#insp figure.fig.blk")
    f.wait_for_selector('button.pimg[aria-label="Image at this image"]:not([hidden])')
    top = f.evaluate("document.getElementById('ibody').scrollTop")
    assert top > 0                                                           # pointing at it scrolled the text
    for _ in range(2):
        page.evaluate("() => DK.emit('doc', {doc: 'redraw'})")           # what a doc event from the server does
        settled(page)                                                        # the refresh and its comment list
        page.wait_for_timeout(500)                                           # the browser's mouseover after the redraw
        assert f.evaluate("document.getElementById('ibody').scrollTop") == top
        assert shown(f, 'button.pimg[aria-label="Image at this image"]')
    # the text slides under the still pointer (a bar that appears above it): the browser's mouseover comes from the
    # same place, over another block, and must not take the buttons there
    # (one task, so no redraw of the page's own comes in between)
    moved = f.evaluate("""() => {
      const s = document.createElement('div'); s.id = 'spacer';
      document.getElementById('ibody').style.overflowAnchor = 'none';                 // as at the top of the text
      document.querySelector('#ibody .read').prepend(s);
      for (let h = 250; h <= 600; h += 10) {          // a slide that leaves another block (not a gap) under the pointer
        s.style.height = h + 'px';
        const hit = document.elementFromPoint(...window.__pt), b = hit && hit.closest('.blk');
        if (b && b.tagName !== 'FIGURE') { b.replaceWith(b.cloneNode(true)); return b.dataset.pid; }
      }
      return null; }""")
    assert moved, "no slide put another block under the pointer"
    page.wait_for_timeout(500)
    assert shown(f, 'button.pimg[aria-label="Image at this image"]')
    # (a later redraw may have dropped the spacer already)
    f.evaluate("() => { document.getElementById('spacer')?.remove(); document.getElementById('ibody').style.overflowAnchor = ''; }")
    open_image(f)
    assert choices(f) == ["own", "remove"]
    f.click(".imgcf button:has-text('Cancel')")


def test_a_fast_double_click_on_remove_does_not_remove(page, iproc, iws):
    """The first press asks; a second press within the moment it takes to read that does nothing, and the focus goes
    to Cancel. Only a later, deliberate press removes."""
    f = open_settled(page, iproc, "/docs/rm-dbl")
    wait_image(f, "A dot clicked twice")
    f.hover("#insp figure.fig.blk")
    f.wait_for_selector("button.pimg:not([hidden])")
    open_image(f, "remove")
    posts: list = []
    page.on("request", lambda r: posts.append(r.url) if r.url.endswith("/image.remove") else None)
    f.dblclick(".imgcf button.pri")
    page.wait_for_timeout(700)
    assert posts == [] and shown(f, ".imgcf .rmsure")
    assert f.evaluate("() => document.activeElement && document.activeElement.textContent") == "Cancel"
    with page.expect_response(lambda r: r.url.endswith("/image.remove")) as resp:
        f.click(".imgcf button.pri")
    assert resp.value.status == 200
    f.wait_for_function("() => !document.querySelector('#insp figure.fig')", timeout=30000)
