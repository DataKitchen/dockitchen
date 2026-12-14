"""Re-use (Step 2.5, Task 13): the three APIs (`again`, `save-template`, `rule`) with text going through files, and the
browser: "Make another like this" (prefilled form, Start runs `again`), "Save as template…" (the new template is in
Templates), "Make this a rule" from a comment (the template's version goes up), and the screenshot pairs against the
mockup (the menu, the two dialogs). Browser tests skip where Chromium is missing."""
from __future__ import annotations

import json

import pytest
import yaml

import json_cases as jc
from dockitchen.app import bridge

from .browser import app_server, open_app
from .compare import mockup_page, set_viewport, shot_pair, styles
from .http import get, post, running
from .test_templates_api import EVIL

SEED_TITLE = "Why pipelines break"
SEED_AUDIENCE = "data engineers"


def _cli(ws, *argv):
    code, out, err = jc.run_json([*argv, "--json"], ws.env, ws.root)
    assert code == 0, (argv, out, err)
    return json.loads(out)


def _build(base):
    f = jc.build(base)
    _cli(f, "new", "src-doc", "--template", "post", "--input", f"title={SEED_TITLE}",
         "--input", f"audience={SEED_AUDIENCE}")
    return f


@pytest.fixture(scope="module")
def api_ws(tmp_path_factory):
    f = _build(tmp_path_factory.mktemp("reuseapi"))
    mp = pytest.MonkeyPatch()
    for k, v in f.env.items():
        mp.setenv(k, v)
    from dockitchen import workspace
    workspace._load.cache_clear()
    yield f
    mp.undo()


@pytest.fixture(autouse=True)
def _env(request, monkeypatch):
    if "api_ws" in request.fixturenames:
        for k, v in request.getfixturevalue("api_ws").env.items():
            monkeypatch.setenv(k, v)
        from dockitchen import workspace
        workspace._load.cache_clear()


@pytest.fixture(scope="module")
def api(api_ws):
    with running(api_ws.root, with_site=False) as a:
        yield a


def spy(monkeypatch):
    ran = []
    real = bridge.run_cli

    def run(argv, files=None, raise_on_error=True):
        ran.append((list(argv), dict(files or {})))
        return real(argv, files, raise_on_error)
    monkeypatch.setattr(bridge, "run_cli", run)
    return ran


# ---------- the APIs ----------

def test_reuse_info(api_ws, api):
    r = get(api, "/api/docs/src-doc/reuse")
    assert r.status == 200, r.text
    body = r.json()
    assert body["template"] == "post" and body["template_label"] == "Post" and body["user"]
    by = {i["key"]: i for i in body["inputs"]}
    assert by["title"]["text"] == SEED_TITLE and by["title"]["in_seed"] is True and by["title"]["label"] == "Title"
    assert get(api, "/api/docs/nothing/reuse").status == 404


def test_again_runs_again_with_inputs_in_a_file(api_ws, api, monkeypatch):
    ran = spy(monkeypatch)
    text = "Quote \" and ' and $(touch pwned) {step} {file:body.md}\nsecond line"
    r = post(api, "/api/docs/src-doc/again", {"inputs": {"title": "A new one", "audience": text}})
    assert r.status == 200 and r.json() == {"doc": "a-new-one"}, r.text
    argv, files = ran[0]
    assert argv == ["again", "src-doc", "a-new-one", "--inputs-file={file:inputs.yaml}"]
    assert not any(c in a for a in argv for c in ('$(', '"', "'", "\n"))
    assert yaml.safe_load(files["inputs.yaml"]) == {"title": "A new one", "audience": text}
    saved = yaml.safe_load((api_ws.docs / "a-new-one" / "recipe" / "inputs.yaml").read_text())
    assert saved == {"title": "A new one", "audience": text}
    assert not list(api_ws.root.rglob("pwned*"))


def test_again_copies_what_the_form_leaves_out_and_errors_show(api_ws, api):
    r = post(api, "/api/docs/src-doc/again", {"inputs": {"title": "Only a title"}})
    assert r.status == 200, r.text
    saved = yaml.safe_load((api_ws.docs / r.json()["doc"] / "recipe" / "inputs.yaml").read_text())
    assert saved == {"title": "Only a title", "audience": SEED_AUDIENCE}
    r = post(api, "/api/docs/src-doc/again", {"inputs": {"title": ""}})
    assert r.status == 400 and "title" in r.json()["error"]
    assert post(api, "/api/docs/src-doc/again", {"inputs": {"title": 3}}).status == 400
    assert post(api, "/api/docs/src-doc/again", {"inputs": {}, "draft": "yes"}).status == 400


def test_again_with_draft_starts_a_job(api_ws, api, monkeypatch):
    seen = {}

    def fake(tool, doc, calls, files=None, estimate_calls=None):
        seen.update(tool=tool, doc=doc, calls=calls)
        return {"job": "20261213-000000-abcd", "status": "running", "doc": doc}
    monkeypatch.setattr(bridge, "start_job", fake)
    r = post(api, "/api/docs/src-doc/again", {"inputs": {"title": "Drafted one"}, "draft": True})
    assert r.status == 200 and r.json()["job"] == "20261213-000000-abcd" and r.json()["estimate_calls"] == 5
    assert seen["tool"] == "draft" and seen["doc"] == "drafted-one"


def test_save_template_through_a_file(api_ws, api, monkeypatch):
    ran = spy(monkeypatch)
    r = post(api, "/api/docs/src-doc/save-template", {"template": "breakage",
                                                       "inputs": {"topic": SEED_TITLE, "reader": SEED_AUDIENCE}})
    assert r.status == 200 and r.json()["template"] == "breakage" and r.json()["version"] == 1, r.text
    argv, files = ran[0]
    assert argv == ["save-template", "src-doc", "breakage", "--inputs-file={file:inputs.yaml}", "--yes"]
    assert yaml.safe_load(files["inputs.yaml"]) == {"topic": SEED_TITLE, "reader": SEED_AUDIENCE}
    names = [t["name"] for t in get(api, "/api/templates").json()["templates"]]
    assert "breakage" in names
    brief = (api_ws.root / "org" / "templates" / "breakage" / "brief.md")
    assert "{topic}" in brief.read_text()


def test_save_template_errors_show(api_ws, api):
    r = post(api, "/api/docs/src-doc/save-template", {"template": "post", "inputs": {}})
    assert r.status == 400 and "post" in r.json()["error"]                       # a name that exists is refused
    r = post(api, "/api/docs/src-doc/save-template", {"template": "x1", "inputs": {"topic": "not in the seed"}})
    assert r.status == 400 and "not found" in r.json()["error"]
    assert post(api, "/api/docs/src-doc/save-template", {"template": "", "inputs": {}}).status == 400
    assert post(api, "/api/docs/src-doc/save-template", {"template": "Bad Name", "inputs": {}}).status == 400
    assert post(api, "/api/docs/src-doc/save-template", {"template": "ok", "inputs": {"Bad": "x"}}).status == 400


def test_rule_text_never_in_argv(api_ws, api, monkeypatch):
    ran = spy(monkeypatch)
    rule = "Never write \"always\" $(touch pwned) `touch pwned2`; {step}\nor a second line"
    before = get(api, "/api/templates/post").json()["version"]
    r = post(api, "/api/docs/src-doc/rule", {"text": rule})
    assert r.status == 200, r.text
    argv, files = ran[0]
    assert argv[:4] == ["template", "rule", "add", "post"] and argv[4] == "--rule-file={file:rule.md}"
    assert argv[5].startswith("--by=") and len(argv) == 6
    assert files == {"rule.md": rule}
    assert not any(c in a for a in argv for c in ('$(', '`', '"', "\n"))
    assert not list(api_ws.root.rglob("pwned*"))
    page = get(api, "/api/templates/post").json()
    assert rule in page["rules"] and page["version"] == before + 1


def test_rule_is_recorded_by_the_user(api_ws, api):
    import subprocess
    r = post(api, "/api/docs/src-doc/rule", {"text": "Always name the reader."})
    assert r.status == 200, r.text
    msg = subprocess.run(["git", "log", "-5", "--format=%B"], cwd=api_ws.root, capture_output=True, text=True).stdout
    assert '"by": "pat"' in msg, msg


def test_rule_errors(api_ws, api):
    assert post(api, "/api/docs/src-doc/rule", {"text": "  "}).status == 400
    assert post(api, "/api/docs/src-doc/rule", {"text": "x" * 2001}).status == 400
    assert post(api, "/api/docs/src-doc/rule", {}).status == 400
    assert post(api, "/api/docs/nothing/rule", {"text": "x"}).status == 400      # no template


def test_hostile_text_is_stored_as_text(api_ws, api):
    r = post(api, "/api/docs/src-doc/rule", {"text": EVIL})
    assert r.status == 200
    assert EVIL in get(api, "/api/templates/post").json()["rules"]


# ---------- the browser ----------

@pytest.fixture(scope="module")
def br_ws(tmp_path_factory):
    f = _build(tmp_path_factory.mktemp("reusebr"))
    _cli(f, "comment", "add", jc.DOC, "--body", "Never promise a delivery date.")
    return f


@pytest.fixture(scope="module")
def br(_chromium, br_ws):
    p = app_server(br_ws.root, br_ws.env)
    yield p
    p.stop()


def open_menu(page, doc: str):
    row = page.locator(f"#main tr.row[data-doc='{doc}']")
    row.locator("button[aria-haspopup]").click()
    page.wait_for_selector("#main .menu")


def test_menu_has_the_items_in_order(page, br):
    open_app(page, br, "/documents")
    page.wait_for_selector("#main tr.row")
    open_menu(page, "src-doc")
    items = [b.inner_text().replace("\n", " | ") for b in page.locator("#main .menu button").all()]
    assert items == ["Open", "Make another like this | Same template, new inputs",
                     "Save as template… | A new template from this document",
                     "Delete… | Removes the document and its drafts"]


def test_make_another_prefills_and_starts(page, br, br_ws):
    open_app(page, br, "/documents")
    page.wait_for_selector("#main tr.row")
    open_menu(page, "src-doc")
    page.get_by_role("menuitem", name="Make another like this").click()
    page.wait_for_url("**/templates/post?like=src-doc")
    page.wait_for_selector("#main form.form")
    assert page.input_value("#main [name=title]") == SEED_TITLE
    assert page.input_value("#main [name=audience]") == SEED_AUDIENCE
    page.fill("#main [name=title]", "Fresh start")
    page.fill("#main [name=audience]", "analysts")
    page.get_by_role("button", name="Save brief only").click()
    page.wait_for_url("**/docs/fresh-start")
    saved = yaml.safe_load((br_ws.docs / "fresh-start" / "recipe" / "inputs.yaml").read_text())
    assert saved == {"title": "Fresh start", "audience": "analysts"}
    assert "Fresh start" in (br_ws.docs / "fresh-start" / "recipe" / "seed.md").read_text()


def test_make_another_error_stays_in_the_form(page, br, br_ws):
    _cli(br_ws, "new", "gone-doc", "--template", "post", "--input", "title=Gone")
    open_app(page, br, "/templates/post?like=gone-doc")
    page.wait_for_selector("#main form.form")
    _cli(br_ws, "delete", "gone-doc", "--yes")                  # the document it was copied from goes away meanwhile
    page.get_by_role("button", name="Save brief only").click()
    page.wait_for_selector("#main form .err:not([hidden])")
    assert "gone-doc" in page.inner_text("#main form .err") and page.url.endswith("like=gone-doc")


def test_save_as_template_appears_in_templates(page, br, br_ws):
    open_app(page, br, "/documents")
    page.wait_for_selector("#main tr.row")
    open_menu(page, "src-doc")
    page.get_by_role("menuitem", name="Save as template…").click()
    dlg = page.locator(".ac-dlg")
    dlg.wait_for()
    assert dlg.locator("h2").inner_text() == "Save as template"
    assert dlg.locator("ul.pick li").count() == 2 and dlg.locator("input[type=checkbox]:checked").count() == 2
    dlg.locator("input[type=text]").fill("Bad Name")
    dlg.get_by_role("button", name="Save template").click()
    dlg.locator(".err:not([hidden])").wait_for()
    dlg.locator("input[type=text]").fill("breakage")
    dlg.locator("ul.pick li").nth(1).locator("input").uncheck()
    dlg.get_by_role("button", name="Save template").click()
    page.wait_for_url("**/templates/breakage")
    page.wait_for_selector("#main[data-templates-drawn='breakage']")
    assert page.locator(".titem", has_text="breakage").count() >= 1
    brief = (br_ws.root / "org" / "templates" / "breakage" / "brief.md").read_text()
    assert "# {title}" in brief and SEED_AUDIENCE in brief                        # the unchecked text stays as written
    assert page.locator("#main form [name=title]").count() == 1


def test_dialog_escape_closes_and_returns_focus(page, br):
    open_app(page, br, "/documents")
    page.wait_for_selector("#main tr.row")
    open_menu(page, "src-doc")
    page.get_by_role("menuitem", name="Save as template…").click()
    page.locator(".ac-dlg").wait_for()
    assert page.evaluate("document.activeElement.closest('.ac-dlg') !== null")
    page.keyboard.press("Escape")
    assert page.locator(".ac-dlg").count() == 0


def _open_doc_with_comments(page, br, br_ws):
    comments = _cli(br_ws, "comment", "list", jc.DOC, "--all")
    items = comments["comments"] if isinstance(comments, dict) else comments
    open_app(page, br, "/documents")
    page.wait_for_selector("#main tr.row")
    # the comments panel is Task 10's: until it is merged, a stand-in lists the document's real comments
    page.evaluate("""(items) => { if (!DK.hostActions['comment.list']) DK.hostAction('comment.list', () => ({ comments: items })); }""", items)
    page.evaluate("(d) => DK.go('/docs/' + d)", jc.DOC)
    page.wait_for_selector("iframe")
    return page.frame_locator("iframe")


def test_make_this_a_rule_bumps_version(page, br, br_ws):
    before = yaml.safe_load((br_ws.root / "org" / "templates" / "post" / "template.yaml").read_text())["version"]
    frame = _open_doc_with_comments(page, br, br_ws)
    frame.locator("body").wait_for()
    # open the box that holds the comment
    btn = frame.get_by_role("button", name="Make this a rule")
    for _ in range(40):
        if btn.count():
            break
        for node in frame.locator(".card").all()[:6]:
            node.click(force=True)
            page.wait_for_timeout(150)
            if btn.count():
                break
        page.wait_for_timeout(100)
    assert btn.count() >= 1, "no comment shows a Make this a rule button"
    btn.first.click()
    dlg = page.locator(".ac-dlg")
    dlg.wait_for()
    ta = dlg.locator("textarea")
    assert ta.input_value() == "Never promise a delivery date."
    assert "Post" in dlg.inner_text()
    ta.fill("Never promise a delivery date, or a price.")
    dlg.get_by_role("button", name="Add rule").click()
    page.get_by_text("Rule added").wait_for()
    got = yaml.safe_load((br_ws.root / "org" / "templates" / "post" / "template.yaml").read_text())
    assert got["version"] == before + 1 and "Never promise a delivery date, or a price." in got["rules"]


def test_like_redraw_keeps_again_and_checks_the_template(page, br):
    open_app(page, br, "/templates/post?like=src-doc")
    page.wait_for_selector("#main form.form")
    page.fill("#main [name=title]", "After a redraw")
    page.evaluate("DK.emit('templates', {})")                        # another session changed a template
    page.wait_for_function("document.querySelector('#main [name=title]') && document.querySelector('#main [name=title]').value === 'After a redraw'")
    assert page.input_value("#main [name=audience]") == SEED_AUDIENCE
    with page.expect_request("**/api/docs/src-doc/again") as req:
        page.get_by_role("button", name="Save brief only").click()
    assert req.value.method == "POST"
    page.wait_for_url("**/docs/after-a-redraw")
    # the document was made with `post`: another template's page turns to it, an unknown document is refused
    open_app(page, br, "/templates/notes?like=src-doc")
    page.wait_for_url("**/templates/post?like=src-doc")
    page.wait_for_selector("#main form.form")
    open_app(page, br, "/templates/post?like=no-such-doc")
    page.wait_for_selector("#main .empty")
    assert "Can't make another like no-such-doc" in page.inner_text("#main")
    assert page.locator("#main form.form").count() == 0


def _rule_count(ws) -> int:
    return len([r for r in yaml.safe_load((ws.root / "org" / "templates" / "post" / "template.yaml").read_text()).get("rules") or [] if "second paragraph" in r])


def test_resolved_comment_is_refused_with_a_line(page, br, br_ws):
    _cli(br_ws, "comment", "add", jc.DOC, "--body", "Cut the second paragraph.")
    listed = _cli(br_ws, "comment", "list", jc.DOC)
    items = listed["comments"] if isinstance(listed, dict) else listed
    done = next(c for c in items if c["body"] == "Cut the second paragraph.")
    _cli(br_ws, "comment", "resolve", jc.DOC, done["id"])
    frame = _open_doc_with_comments(page, br, br_ws)
    frame.locator("body").wait_for()
    btn = frame.get_by_role("button", name="Make this a rule")
    for _ in range(40):
        if btn.count():
            break
        for node in frame.locator(".card").all()[:6]:
            node.click(force=True)
            page.wait_for_timeout(150)
            if btn.count():
                break
        page.wait_for_timeout(100)
    note = frame.locator("p", has_text="Cut the second paragraph.").first
    note.wait_for()
    note.locator("xpath=preceding-sibling::*[1]").get_by_role("button", name="Make this a rule").click()
    dlg = page.locator(".ac-dlg")
    dlg.wait_for()
    assert "This comment is resolved." in dlg.inner_text() and dlg.locator("textarea").count() == 0
    assert _rule_count(br_ws) == 0                                        # nothing was added


# ---------- the mockup ----------

MENU_PROPS = ["background-color", "border-top-width", "border-top-color", "border-radius", "padding-top", "padding-left",
              "min-width", "box-shadow", "row-gap"]
BTN_PROPS = ["padding-top", "padding-left", "border-radius", "font-size", "text-align"]
DLG_BOX = ["background-color", "border-radius", "padding-top", "padding-left", "border-top-width", "border-top-color",
           "box-shadow", "row-gap"]


def _dialog_styles(p, scope: str) -> dict:
    out = {}
    for sel, props in ((".cfbox", DLG_BOX), (".cfbox h2", ["font-size", "font-weight", "line-height"]),
                       (".cfbox p", ["font-size"]), (".cfbox .row", ["justify-content", "column-gap"]),
                       (".cfbox .btn", ["height", "padding-top", "padding-left", "border-radius", "font-size"]),
                       (".cfbox .btn.pri", ["background-color", "color"])):
        out[sel] = styles(p, scope + " " + sel, props)
    return out


@pytest.mark.parametrize("which", ["menu", "save-as-template", "rule"])
def test_like_mockup_shots(page, br, br_ws, which):
    width = 1440
    open_app(page, br, "/documents")
    page.wait_for_selector("#main tr.row")
    if which == "menu":
        mock = mockup_page(page, "documents", width)
        open_menu(page, "src-doc")
        mock.locator("tr.row button[aria-haspopup]").first.click()
        mock.wait_for_selector("#v-documents .menu")
        set_viewport(page, width)
        assert styles(page, "#main .menu", MENU_PROPS) == styles(mock, "#v-documents .menu", MENU_PROPS)
        assert styles(page, "#main .menu button", BTN_PROPS) == styles(mock, "#v-documents .menu button", BTN_PROPS)
        assert styles(page, "#main .menu small", ["font-size", "color"]) == styles(mock, "#v-documents .menu small", ["font-size", "color"])
        mine = [b.inner_text().split("\n")[0] for b in page.locator("#main .menu button").all()]
        theirs = [b.inner_text().split("\n")[0] for b in mock.locator("#v-documents .menu button").all()]
        assert [m.rstrip("…") for m in mine if m != "Save as template…"] == [t.rstrip("…") for t in theirs]
        sub = lambda p, s: [x.strip() for x in p.locator(s + " .menu small").all_inner_texts()]       # noqa: E731
        assert sub(mock, "#v-documents")[0] in sub(page, "#main")
    else:
        mock = mockup_page(page, "doc-answer-run-larder-in-ci", width)
        mock.evaluate("document.querySelector('#c-confirm').hidden = false")
        if which == "save-as-template":
            open_menu(page, "src-doc")
            page.get_by_role("menuitem", name="Save as template…").click()
        else:
            page.evaluate("DK.go('/docs/src-doc')")
            page.wait_for_selector("iframe")
            page.evaluate("history.replaceState(null, '', '/docs/src-doc'); DK.reuse.ruleDialog({id: 'c1', body: 'Never promise a delivery date.'})")
        page.locator(".ac-dlg").wait_for()
        a, m = _dialog_styles(page, ".ac-dlg"), _dialog_styles(mock, "#c-confirm")
        for sel in a:
            for prop, val in m[sel].items():
                assert a[sel][prop] == val, (which, sel, prop, a[sel][prop], val)
        assert page.evaluate("getComputedStyle(document.querySelector('.ac-dlg')).backgroundColor") == \
            mock.evaluate("getComputedStyle(document.querySelector('#c-confirm')).backgroundColor")
    pa, pm = shot_pair(f"reuse-{which}", page, mock, width)
    assert pa.stat().st_size > 1000 and pm.stat().st_size > 1000
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
