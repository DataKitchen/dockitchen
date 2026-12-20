"""0.5.2: "Add hero image" beside the title of the latest draft on the canvas ("Change hero image" when the draft has a
hero). Only with an image maker. It opens the Image dialog in Make one aimed at the hero, its description the title
(editable), and sends image.make on img:hero; a draft with no hero gets its place under the title (make-image)."""
from __future__ import annotations

import os
import subprocess

import pytest

from .browser import app_server
from .test_actions_page import open_settled, settled, wait_done
from .test_image_dialogs import PNG, _maker, _plugin, shown
from .workspace import _drafted, _js, build_app_ws

SHOTS = os.environ.get("DOCKITCHEN_SHOTS")


@pytest.fixture(scope="module")
def hws(tmp_path_factory):
    f = build_app_ws(tmp_path_factory.mktemp("herobutton"))
    for doc in ("hero-add", "hero-make", "hero-have", "hero-plain"):
        _drafted(f, doc)
    d = _plugin(f, "acme-figure")
    for doc in ("hero-add", "hero-make", "hero-have"):
        _maker(f, doc)
    _js(f, "trust", "approve", str(d / "plugin.yaml"), str(d / "figure_step.py"), "--yes")
    png = f.root / ".dockitchen" / "hero.png"
    png.parent.mkdir(exist_ok=True)
    png.write_bytes(PNG)
    # hero-have: a real hero under the title (its place made by make-image, then a picture put in it)
    made = _js(f, "make-image", "hero-have", "--target=img:hero", "--body=x")
    _js(f, "drop", "hero-have", made["step"])                                      # the maker's step, never run
    _js(f, "add-image", "hero-have", "--target=img:hero", "--where=replace", f"--file={png}", "--alt=The hero")
    f.responses.write_text("[]")
    env = {**os.environ, **f.env}
    for args in (("add", "-A"), ("commit", "-q", "-m", "hero documents")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env=env)
    return f


@pytest.fixture(scope="module")
def hproc(_chromium, hws):
    p = app_server(hws.root, hws.env)
    yield p
    p.stop()


def latest(f):
    f.wait_for_selector('#insp .blk[data-pid="t"]')


def test_add_hero_image_shows_with_a_maker_and_opens_make_one_prefilled(page, hproc):
    f = open_settled(page, hproc, "/docs/hero-add")
    latest(f)
    assert shown(f, "#insp .herobar button")
    assert f.text_content("#insp .herobar button") == "Add hero image"
    # it sits right under the title, inside the text column
    assert f.evaluate("() => document.querySelector('#insp .blk[data-pid=\"t\"]').nextElementSibling.classList.contains('herobar')")
    if SHOTS:
        page.screenshot(path=os.path.join(SHOTS, "item6-add-1440.png"))
    f.click("#insp .herobar button")
    f.wait_for_selector(".imgcf")
    assert f.text_content(".imgcf h2") == "Add hero image"
    assert shown(f, ".imgcf .impane.make") and f.locator(".imgcf .impane.own").count() == 0
    assert f.input_value(".imgcf textarea.desc") == "A title"
    assert f.text_content(".imgcf .cost") == "Up to 2 model calls"                    # the maker's cost line, unchanged
    if SHOTS:
        page.screenshot(path=os.path.join(SHOTS, "item6-dialog-1440.png"))
    f.fill(".imgcf textarea.desc", "A title card for the post")                      # editable
    with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/image.make")) as req:
        f.click(".imgcf button.pri")
    body = req.value.post_data_json
    assert body["target"] == "img:hero" and body["where"] == "replace" and body["description"] == "A title card for the post"


def test_the_job_puts_the_hero_under_the_title(page, hproc, hws):
    f = open_settled(page, hproc, "/docs/hero-make")
    latest(f)
    f.click("#insp .herobar button")
    f.wait_for_selector(".imgcf")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/image.make")) as resp:
        f.click(".imgcf button.pri")
    job = resp.value.json()["job"]
    wait_done(page, "hero-make", job)
    f = open_settled(page, hproc, "/docs/hero-make")
    latest(f)
    order = f.evaluate("""() => [...document.querySelectorAll('#insp .read > .blk, #insp .read > .herobar')]
      .map((x) => x.classList.contains('herobar') ? 'bar' : x.dataset.pid).slice(0, 3)""")
    assert order == ["t", "bar", "img:hero"], order
    assert f.evaluate("() => [...document.querySelectorAll('#insp figure img')].some((i) => i.alt === 'A title')")


def test_change_hero_image_when_the_draft_has_one(page, hproc):
    f = open_settled(page, hproc, "/docs/hero-have")
    latest(f)
    assert f.text_content("#insp .herobar button") == "Change hero image"
    f.click("#insp .herobar button")
    f.wait_for_selector(".imgcf")
    assert f.text_content(".imgcf h2") == "Change hero image"
    assert f.is_checked('.imgcf input[name="imkind"][value="make"]')
    assert f.is_checked('.imgcf input[name="imwhere"][value="replace"]')
    assert f.input_value(".imgcf textarea.desc") == "A title"


def test_hidden_without_an_image_maker(page, hproc):
    f = open_settled(page, hproc, "/docs/hero-plain")
    latest(f)
    settled(page)
    assert f.locator("#insp .herobar").count() == 0


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_readable_at_390(page, hproc, scheme):
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": 390, "height": 844})
    f = open_settled(page, hproc, "/docs/hero-add")
    latest(f)
    f.locator("#insp .herobar button").scroll_into_view_if_needed()
    box = f.evaluate("""() => { const b = document.querySelector('#insp .herobar button'), r = b.getBoundingClientRect(),
      p = document.querySelector('#ibody').getBoundingClientRect(), cs = getComputedStyle(b);
      return { l: r.left, r: r.right, pl: p.left, pr: p.right, h: r.height, color: cs.color, bg: cs.backgroundColor }; }""")
    assert box["l"] >= box["pl"] - 1 and box["r"] <= box["pr"] + 1 and box["h"] >= 28, box
    assert box["color"] != box["bg"]
    if SHOTS:
        page.screenshot(path=os.path.join(SHOTS, f"item6-add-390-{scheme}.png"))
