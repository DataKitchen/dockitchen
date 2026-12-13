"""The Templates page in Chromium (Step 2.5, Task 5): the list and the template page's sections, the form and its
checks, starting a document, the command's error in the form, hostile text, the empty state, `?like=`, and the
screenshot pairs against the mockup. Browser tests skip where Chromium is missing. The workspace is this module's own
(starting a document changes it), served by its own app process."""
from __future__ import annotations

import json

import pytest

import json_cases as jc

from .browser import app_server, open_app
from .compare import mockup_page, set_viewport, shot_pair
from .test_templates_api import EVIL, add_template

SHOT_WIDTHS = (1440, 1100, 390)


def _cli(ws, *argv):
    code, out, err = jc.run_json([*argv, "--json"], ws.env, ws.root)
    assert code == 0, (argv, out, err)
    return json.loads(out)


@pytest.fixture(scope="module")
def tpl_ws(tmp_path_factory):
    f = jc.build(tmp_path_factory.mktemp("tplpage"))
    add_template(f, "ask", {"label": "Question page", "description": "One question, answered.",
                            "inputs": [{"key": "question", "label": "The question", "required": True,
                                        "ends_with": "?"}, {"key": "links", "label": "Pages it may link to",
                                                            "type": "list"}]})
    add_template(f, "evil", {"label": EVIL, "description": f"{EVIL} <script>window.pwned = 1</script>",
                             "rules": [EVIL], "inputs": [{"key": "topic", "label": EVIL, "required": True}],
                             "steps": [{"id": "x", "label": EVIL, "action": "revise", "body": "brief.md", "calls": 1}]})
    _cli(f, "new", "evil-one", "--template", "evil", "--input", f"topic={EVIL}")
    _cli(f, "comment", "add", "evil-one", "--body", f"{EVIL} <script>window.pwned = 2</script>")
    _cli(f, "comment", "add", jc.DOC, "--body", "Cut the intro.")
    return f


@pytest.fixture(scope="module")
def tpl_proc(_chromium, tpl_ws):
    p = app_server(tpl_ws.root, tpl_ws.env)
    yield p
    p.stop()


def texts(page, selector: str) -> list[str]:
    return [t.strip() for t in page.locator(selector).all_inner_texts()]


def ready(page):
    page.wait_for_selector("#main[data-templates-drawn]")


def test_list_and_template_page_sections(page, tpl_proc):
    open_app(page, tpl_proc, "/templates/post")
    ready(page)
    assert page.locator("h1").inner_text() == "Post" and page.locator(".crumb a").inner_text() == "Templates"
    items = page.locator(".titem")
    assert items.count() == 4 and page.locator(".titem[aria-current=true] .tn").inner_text() == "Post"
    post = items.filter(has_text="a post").first
    body = post.inner_text()
    for want in ("post v1", "Sample output: Some words.", "Used 1 time, last by pat", "Publishes to Site, Blog"):
        assert want in body, (want, body)
    assert "Not used yet" in items.filter(has_text="Notes").first.inner_text()
    assert "No destination" in items.filter(has_text="Notes").first.inner_text()
    kv = " | ".join(texts(page, ".kv dt, .kv dd"))
    assert "Destination | Site, Blog" in kv and "Version | v1 · every document below is on v1" in kv
    assert "Reviewers | Editor" in kv and "Required: section:faq" in kv
    assert texts(page, "ol.steps li") == ["Draft from the brief", "Tidy", "Review by Editor",
                                          "Meta-reviewer picks the points", "Apply the picks",
                                          "Publish to Site and Blog"]
    assert page.locator("h2", has_text="Documents made from it").count() == 1
    assert "A title" in page.locator("table").inner_text()
    assert "Cut the intro." in page.locator(".tcomments").inner_text()
    assert page.locator("blockquote").inner_text() == "Some words."
    assert "From a document made with this template:" in page.inner_text("#main")
    open_app(page, tpl_proc, "/templates/notes")
    ready(page)
    assert "Destination | None. Copy the text out by hand." in " | ".join(texts(page, ".kv dt, .kv dd"))
    assert page.locator(".tcomments").count() == 0 and "No open comments." in page.inner_text("#main")


def test_nothing_picked_shows_placeholder(page, tpl_proc):
    open_app(page, tpl_proc, "/templates")
    ready(page)
    assert page.locator("h1").inner_text() == "Templates"
    assert "Pick a template on the left to see its inputs form here." in page.inner_text("#tf-h ~ *")
    page.locator(".titem", has_text="Post").first.click()
    page.wait_for_selector("form.form")
    assert page.url.endswith("/templates/post")


def test_form_fields_and_estimate(page, tpl_proc):
    open_app(page, tpl_proc, "/templates/ask")
    ready(page)
    q = page.locator("[name=question]")
    assert q.evaluate("e => e.tagName") == "INPUT" and page.locator("[name=links]").evaluate("e => e.tagName") == "TEXTAREA"
    assert page.locator(".field", has_text="The question").locator(".req").inner_text().strip() == "*"
    assert page.locator(".field", has_text="Pages it may link to").locator("small").inner_text() == "One per line. Optional."
    assert page.locator(".field", has_text="The question").locator("small").inner_text() == 'Ends with "?"'
    assert page.locator(".estimate").inner_text() == "Starts with the first draft. Cost: 1 model call. Progress shows in Jobs."
    open_app(page, tpl_proc, "/templates/post")
    ready(page)
    assert page.locator(".estimate").inner_text() == (
        "Starts with the first draft, then a review by Editor. The meta-reviewer applies its picks on its own. "
        "Cost: about 5 model calls. Progress shows in Jobs.")
    assert texts(page, ".form .frow button") == ["Save brief only", "Start document"]


def test_required_check_in_page(page, tpl_proc):
    open_app(page, tpl_proc, "/templates/post")
    ready(page)
    sent = []
    page.on("request", lambda r: sent.append(r.url) if r.method == "POST" else None)
    page.fill("[name=title]", "   ")
    page.get_by_role("button", name="Start document").click()
    assert page.locator(".err").inner_text() == "Title is required."
    assert page.evaluate("document.activeElement.name") == "title" and sent == []


def test_save_brief_only_goes_to_the_document(page, tpl_proc, tpl_ws):
    open_app(page, tpl_proc, "/templates/post")
    ready(page)
    page.fill("[name=title]", "Browser made")
    page.fill("[name=audience]", "readers")
    page.get_by_role("button", name="Save brief only").click()
    page.wait_for_url("**/docs/browser-made")
    assert (tpl_ws.docs / "browser-made" / "recipe" / "inputs.yaml").is_file()


def test_cli_error_shown_in_form(page, tpl_proc, tpl_ws):
    open_app(page, tpl_proc, "/templates/ask")
    ready(page)
    page.fill("[name=question]", "no question mark")
    page.get_by_role("button", name="Save brief only").click()
    page.wait_for_function("() => !document.querySelector('.err').hidden")
    assert "question must end with '?'" in page.locator(".err").inner_text()
    assert page.url.endswith("/templates/ask") and not (tpl_ws.docs / "no-question-mark").exists()
    assert page.get_by_role("button", name="Start document").is_enabled()


def test_made_but_draft_did_not_start_links_to_the_document(page, tpl_proc):
    open_app(page, tpl_proc, "/templates/post")
    ready(page)
    page.route("**/api/templates/post/start", lambda r: r.fulfill(
        status=409, content_type="application/json",
        body=json.dumps({"error": "x-doc was made, but its first draft did not start: boom", "doc": "x-doc"})))
    page.fill("[name=title]", "X doc")
    page.get_by_role("button", name="Start document").click()
    page.wait_for_function("() => !document.querySelector('.err').hidden")
    assert "did not start: boom" in page.locator(".err").inner_text()
    link = page.locator(".err a")
    assert link.get_attribute("href") == "/docs/x-doc"
    link.click()
    page.wait_for_url("**/docs/x-doc")


def test_like_prefills_from_a_document(page, tpl_proc):
    open_app(page, tpl_proc, f"/templates/post?like={jc.DOC}")
    ready(page)
    assert page.input_value("[name=title]") == "A title" and page.input_value("[name=audience]") == "engineers"


def test_hostile_template_text_is_text(page, tpl_proc):
    dialogs = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    open_app(page, tpl_proc, "/templates/evil")
    ready(page)
    main = page.locator("#main")
    assert main.locator("img, script").count() == 0 and dialogs == []
    assert page.evaluate("window.pwned") is None
    assert EVIL in main.inner_text() and page.locator("h1").inner_text() == EVIL
    assert EVIL in page.locator(".kv").inner_text() and EVIL in page.locator(".tcomments").inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_no_templates_empty_state(page, tmp_path_factory, _chromium):
    import shutil
    f = jc.build(tmp_path_factory.mktemp("tplempty"))
    shutil.rmtree(f.root / "org" / "templates")
    p = app_server(f.root, f.env)
    try:
        open_app(page, p, "/templates")
        ready(page)
        assert "No templates in this workspace" in page.inner_text("#main .empty")
        assert "Pick a template on the left" in page.inner_text("#main")
        open_app(page, p, "/templates/post")
        page.wait_for_selector("#main .empty")
        assert "No template called post" in page.inner_text("#main")
    finally:
        p.stop()


@pytest.mark.parametrize("width", SHOT_WIDTHS)
def test_like_mockup_shots(page, tpl_proc, width):
    open_app(page, tpl_proc, "/templates/post")
    ready(page)
    mock = mockup_page(page, "templates-answer-page", width)
    set_viewport(page, width)
    a, m = shot_pair("templates", page, mock, width)
    assert a.stat().st_size > 1000 and m.stat().st_size > 1000
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    from .compare import styles
    for sel, props in ((".titem", ["padding-top", "padding-left", "border-bottom-width"]),
                       (".titem .tn", ["font-weight", "font-size"]),
                       (".titem .ts", ["font-size", "border-left-width", "-webkit-line-clamp"]),
                       (".tgrid", ["display"]), (".kv", ["font-size"]), (".form", ["padding-top", "row-gap"]),
                       (".estimate", ["font-size", "color", "padding-top"]), ("#main .panel", ["border-radius"])):
        assert styles(page, sel, props) == styles(mock, sel, props), sel
    if width == 1440:
        assert abs(page.locator(".tgrid > section").last.bounding_box()["width"] - 420) <= 2
    page.set_viewport_size({"width": 1440, "height": 800})
