"""0.5.2: a comment that asks for a picture. Rebuild turns comments into a text revise, which cannot draw, so the
comment box shows "Rebuild changes the words. To make a picture, use Make one in the Image dialog." with a button that
opens that dialog in Make one, aimed at the commented paragraph (or at the hero for a whole-draft comment), its
description the comment. It never blocks the comment, and other words show nothing."""
from __future__ import annotations

import os
import subprocess

import pytest

from .browser import app_server
from .test_actions_page import open_settled, settled
from .test_image_dialogs import _maker, _plugin, hover_p1, shown
from .workspace import _drafted, _js, build_app_ws

SHOTS = os.environ.get("DOCKITCHEN_SHOTS")       # a folder: the report's screenshots are written there


@pytest.fixture(scope="module")
def aws(tmp_path_factory):
    f = build_app_ws(tmp_path_factory.mktemp("imageasks"))
    for doc in ("asks", "asks-plain"):
        _drafted(f, doc)
    d = _plugin(f, "acme-figure")
    _maker(f, "asks")
    _js(f, "trust", "approve", str(d / "plugin.yaml"), str(d / "figure_step.py"), "--yes")
    f.responses.write_text("[]")
    env = {**os.environ, **f.env}
    for args in (("add", "-A"), ("commit", "-q", "-m", "image ask documents")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env=env)
    return f


@pytest.fixture(scope="module")
def aproc(_chromium, aws):
    p = app_server(aws.root, aws.env)
    yield p
    p.stop()


HINT = "Rebuild changes the words. To make a picture, use Make one in the Image dialog."


@pytest.mark.parametrize("words, asks", [
    ("make a glory image", True), ("Add a picture of the pipeline", True), ("a diagram here", True),
    ("Photo of the team?", True), ("This needs a hero", True), ("an illustration would help", True),
    ("FIGURES: two", True), ("Shorter, please.", False), ("imagine the reader", False), ("configure it", False),
    ("a chart of the costs", True), ("Graphs would help", True), ("a drawing", True),
    ("figure out a better opening", False), ("Figures out the cost", False), ("tighten this paragraph", False),
    ("photography and charting", False),
])
def test_the_note_shows_for_picture_words_only(page, aproc, words, asks):
    f = open_settled(page, aproc, "/docs/asks")
    hover_p1(page, f)
    f.click('button.pcm[aria-label="Comment on paragraph 1"]')
    f.fill(".cform textarea", words)
    assert shown(f, ".cform .imghint") is asks
    if asks:
        assert f.text_content(".cform .imghint span") == HINT
        assert f.text_content(".cform .imghint button") == "Open the Image dialog"


def test_paragraph_comment_opens_make_one_aimed_at_it_and_the_comment_still_saves(page, aproc, aws):
    f = open_settled(page, aproc, "/docs/asks")
    hover_p1(page, f)
    f.click('button.pcm[aria-label="Comment on paragraph 1"]')
    f.fill(".cform textarea", "make a glory image of the pipeline")
    if SHOTS:
        f.locator(".cform").scroll_into_view_if_needed()
        page.screenshot(path=os.path.join(SHOTS, "item4-hint-1440.png"))
    f.click(".cform .imghint button")
    f.wait_for_selector(".imgcf")
    assert f.is_checked('.imgcf input[name="imkind"][value="make"]')
    assert f.input_value(".imgcf textarea.desc") == "make a glory image of the pipeline"
    assert f.is_checked('.imgcf input[name="imwhere"][value="after"]')      # after the commented paragraph
    assert f.text_content(".imgcf button.pri") == "Make image"
    posts: list = []
    page.on("request", lambda r: posts.append(r.post_data_json) if r.method == "POST" and r.url.endswith("/image.make") else None)
    f.click(".imgcf button:has-text('Cancel')")
    assert posts == []
    f.click(".cform button[type=submit]")                                    # the note never blocks the comment
    settled(page)
    f.wait_for_function("() => [...document.querySelectorAll('.cm p')].some((p) => p.textContent.includes('glory image'))")


def test_whole_draft_comment_aims_at_the_hero(page, aproc):
    f = open_settled(page, aproc, "/docs/asks")
    f.click(".overall > summary")
    f.fill(".overall textarea", "Add a hero picture: a kitchen")
    assert shown(f, ".overall .imghint")
    f.click(".overall .imghint button")
    f.wait_for_selector(".imgcf")
    assert f.locator('.imgcf input[name="imkind"]').count() == 0              # no hero yet: Make one is the only choice
    assert shown(f, ".imgcf .impane.make") and f.locator(".imgcf .impane.own").count() == 0
    assert f.text_content(".imgcf .imwhere-hero") == "Under the title, as the hero"
    # answered here, not by the server: a real image job would still be running on "asks" when the next test opens it,
    # and while a job runs the page refuses Make image (D1a), so that test's dialog would never close
    page.route("**/image.make", lambda route: route.fulfill(status=200, content_type="application/json",
                                                            body='{"message": "Started"}'))
    try:
        with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/image.make")) as req:
            f.click(".imgcf button.pri")
        f.wait_for_function("() => !document.querySelector('.imgcf')")
    finally:
        page.unroute("**/image.make")
    body = req.value.post_data_json
    assert body["target"] == "img:hero" and body["where"] == "replace" and body["description"] == "Add a hero picture: a kitchen"


def test_a_heading_comment_aims_at_its_section_after_not_the_hero(page, aproc):
    """Review M3: a comment on a heading opens Make one on the first paragraph under that heading, placed after it."""
    f = open_settled(page, aproc, "/docs/asks")
    settled(page)
    pid = f.evaluate("() => [...document.querySelectorAll('#insp .blk')].map((b) => b.dataset.pid).find((p) => /^h:/.test(p) && /faq/i.test(p))")
    f.hover(f'#insp .blk[data-pid="{pid}"]')
    f.wait_for_selector('button.pcm[aria-label="Comment on this heading"]:not([hidden])')
    f.click('button.pcm[aria-label="Comment on this heading"]')
    f.fill(".cform textarea", "a diagram under this heading")
    assert f.get_attribute(".cform .imghint", "aria-live") == "polite"
    f.click(".cform .imghint button")
    f.wait_for_selector(".imgcf")
    assert f.locator(".imgcf .imwhere-hero").count() == 0                     # not the hero
    assert f.is_checked('.imgcf input[name="imwhere"][value="after"]')
    bodies: list = []

    def fake(route):
        bodies.append(route.request.post_data_json)
        route.fulfill(status=200, content_type="application/json", body='{"message": "Started"}')
    page.route("**/image.make", fake)
    try:
        f.click(".imgcf button.pri")
        f.wait_for_function("() => !document.querySelector('.imgcf')")
    finally:
        page.unroute("**/image.make")
    assert bodies and bodies[0]["target"] == "p2" and bodies[0]["where"] == "after"
    assert bodies[0]["description"] == "a diagram under this heading"


def test_without_an_image_maker_it_says_rebuild_cannot_draw(page, aproc):
    f = open_settled(page, aproc, "/docs/asks-plain")
    hover_p1(page, f)
    f.click('button.pcm[aria-label="Comment on paragraph 1"]')
    f.fill(".cform textarea", "an image here")
    assert shown(f, ".cform .imghint")
    assert f.text_content(".cform .imghint span") == "Rebuild changes the words. It cannot make a picture."
    assert f.locator(".cform .imghint button").count() == 0


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_readable_at_390(page, aproc, scheme):
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": 390, "height": 844})
    f = open_settled(page, aproc, "/docs/asks")
    f.evaluate("() => { const b = document.querySelector('#insp p.blk[data-pid=\"p1\"]'); b.scrollIntoView(); }")
    hover_p1(page, f)
    f.click('button.pcm[aria-label="Comment on paragraph 1"]')
    f.fill(".cform textarea", "make a glory image")
    box = f.evaluate("""() => { const h = document.querySelector('.cform .imghint'), r = h.getBoundingClientRect(),
      b = h.querySelector('button').getBoundingClientRect(), p = h.closest('#ibody').getBoundingClientRect();
      const cs = getComputedStyle(h);
      return { left: r.left, right: r.right, pl: p.left, pr: p.right, bl: b.left, br: b.right, color: cs.color, bg: cs.backgroundColor }; }""")
    assert box["left"] >= box["pl"] - 1 and box["right"] <= box["pr"] + 1, box
    assert box["bl"] >= box["left"] and box["br"] <= box["right"] + 1, box
    assert box["color"] != box["bg"]
    if SHOTS:
        f.locator(".cform").scroll_into_view_if_needed()
        page.screenshot(path=os.path.join(SHOTS, f"item4-hint-390-{scheme}.png"))
