"""The Documents page against the design mockup (Step 2.5, Task 3): columns and copy, search and filters, the step link,
the row menu, delete (confirm row, then gone after the `docs` event with no reload), empty workspace, hostile titles,
and the screenshot pairs. Browser tests skip where Playwright or Chromium is missing."""
from __future__ import annotations

import os
import subprocess

import pytest
import yaml
from playwright.sync_api import expect

import json_cases as jc
from .browser import app_server, open_app
from .compare import WIDTHS, mockup_page, set_viewport, shot_pair
from .workspace import build_app_ws

LONG = "Wordless " + "x" * 291                      # 300 characters, one unbreakable run after the first word
RTL = "مرحبا بالعالم ‏שלום עולם 🙂"
HOSTILE = "<img src=x onerror=window.__pwn=1><script>window.__pwn=2</script>"


def rows(page) -> list[dict]:
    return page.eval_on_selector_all("#main tbody tr.row", """(trs) => trs.map((tr) => ({
      doc: tr.dataset.doc, title: tr.querySelector('.t1').textContent, guide: tr.querySelector('.guide').textContent,
      status: tr.querySelector('.st').textContent, cells: [...tr.children].map((c) => c.innerText.trim())}))""")


def count(page) -> str:
    return page.inner_text("#main .count")


def row(page, doc: str):
    return page.locator(f'#main tr.row[data-doc="{doc}"]')


def overflow(page) -> int:
    return page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")


# ---------- the shared workspace (read-only tests) ----------

@pytest.fixture
def docs(page, proc):
    open_app(page, proc, "/documents")
    page.wait_for_selector("#main tbody tr.row")
    return page


def test_table_columns_and_copy(docs, app_ws):
    page = docs
    assert page.inner_text("#main h1") == "Documents"
    assert page.inner_text("#main .ph p") == "Every document in this workspace. Open one to see its flow and its latest text."
    new = page.locator("#main .ph a.btn.pri")
    assert new.inner_text() == "New document" and new.get_attribute("href") == "/new"
    assert page.get_attribute("#main input[type=search]", "placeholder") == "Title or template"
    assert page.eval_on_selector_all("#main select option", "(o) => o.map((x) => x.textContent)")[0] == "All templates"
    assert page.eval_on_selector_all("#main .seg button", "(b) => b.map((x) => x.textContent)") == ["All", "Yes", "No"]
    assert page.eval_on_selector_all("#main thead th", "(h) => h.map((x) => x.textContent)") == [
        "Title", "Template", "Status", "Last step", "Words", "Published", "Changed", "Actions"]
    assert count(page) == "6 documents"
    got = {r["doc"]: r for r in rows(page)}
    names = app_ws.docs_by_state
    assert set(got) == set(names.values()) | {"alpha"}
    b = got[names["brief-only"]]
    assert b["status"] == "Brief only" and b["guide"] == "Next: write the first draft. One model call."
    assert b["cells"][3] == "Brief saved" and b["cells"][4] == "—" and b["cells"][5] == "Not published"
    assert b["title"] == "Brief only" and b["cells"][1] == "Post"      # a brief's title is its heading, not the template marker
    r = got[names["draft-ready"]]
    assert r["status"] == "Draft ready" and r["guide"] == "Next: run a review."
    assert r["cells"][3] and r["cells"][3] != "Brief saved" and r["cells"][4] not in ("—", "")
    assert len(r["cells"][6].split("\n")) == 2                           # who over when
    p = got[names["published"]]
    assert p["status"] == "Published" and p["cells"][5] != "Not published"
    assert got[names["waiting-picks"]]["status"] == "Waiting for your picks"
    assert got[names["two-versions"]]["status"] == "2 versions"
    first = page.locator("#main tbody tr.row .t1").first
    assert first.get_attribute("href").startswith("/docs/")
    assert page.eval_on_selector("#main .panel", "(p) => getComputedStyle(p).borderRadius") == "8px"


def test_search_and_filters_and_count(docs, app_ws):
    """The filters run on the server (0.5.4, paging): each change asks again, so each check waits for the answer."""
    page = docs
    names = app_ws.docs_by_state
    cnt = expect(page.locator("#main .count"))
    search = page.locator("#main input[type=search]")
    search.fill("brief ONLY")                                             # the title, any case
    cnt.to_have_text("1 of 6 documents")
    assert [r["doc"] for r in rows(page)] == [names["brief-only"]]
    search.fill("POST")                                                   # the template's label also matches
    cnt.to_have_text("6 documents")
    search.fill("zzz-nothing")
    cnt.to_have_text("0 of 6 documents")
    assert page.inner_text("#main .empty b") == "No documents match"
    assert page.inner_text("#main .empty span") == "Clear the search or the filters."
    search.fill("")
    cnt.to_have_text("6 documents")
    page.locator("#main .seg button", has_text="Yes").click()
    cnt.to_have_text("1 of 6 documents")
    assert [r["doc"] for r in rows(page)] == [names["published"]]
    assert page.get_attribute("#main .seg button:text('Yes')", "aria-pressed") == "true"
    page.locator("#main .seg button", has_text="No").click()
    cnt.to_have_text("5 of 6 documents")
    assert names["published"] not in [r["doc"] for r in rows(page)]
    page.locator("#main .seg button", has_text="All").click()
    cnt.to_have_text("6 documents")
    opts = page.eval_on_selector_all("#main .toolbar select option", "(o) => o.map((x) => [x.value, x.textContent])")
    assert ["", "All templates"] in opts and any(v == "post" for v, _ in opts)
    page.select_option("#main .toolbar select", "post")
    cnt.to_have_text("6 documents")
    assert {r["doc"] for r in rows(page)} >= set(names.values())
    page.select_option("#main .toolbar select", "notes")
    cnt.to_have_text("0 of 6 documents")
    assert page.inner_text("#main .empty b") == "No documents match"


def _fake_rows(n: int, start: int) -> list[dict]:
    return [{"doc": f"doc-{i:02d}", "title": f"Document {i:02d}", "guide": "", "tone": "", "word": "Draft ready",
             "template": "post", "template_label": "Post", "last_step": None, "words": 100, "published": None,
             "changed_by": "pat", "changed_at": None, "delete_block": None, "deletable": True, "unpublish": []}
            for i in range(start, start + n)]


def test_pager_pages_and_rows(page, proc):
    """With more documents than a page: Next and Previous ask for the next page, Rows asks for 25 from page 1 and is
    remembered. The API is answered here (32 made-up rows) so the test needs no big workspace."""
    asked = []

    def answer(route):
        from urllib.parse import parse_qs, urlparse
        qs = {k: v[0] for k, v in parse_qs(urlparse(route.request.url).query).items()}
        asked.append(qs)
        per, at = int(qs.get("per", 10)), int(qs.get("page", 1))
        pages = -(-32 // per)
        at = min(at, pages)
        n = min(per, 32 - (at - 1) * per)
        route.fulfill(json={"documents": _fake_rows(n, (at - 1) * per + 1), "templates": [{"name": "post", "label": "Post"}],
                            "site_url": None, "total": 32, "all": 32, "page": at, "per": per, "pages": pages})

    page.route("**/api/documents?*", answer)
    open_app(page, proc, "/documents")
    page.evaluate("() => localStorage.removeItem('dk-docs-per')")
    page.reload()
    page.wait_for_selector("#main tbody tr.row")
    cnt = expect(page.locator("#main .count"))
    cnt.to_have_text("1\u201310 of 32 documents")
    assert len(rows(page)) == 10 and asked[-1]["per"] == "10" and asked[-1]["page"] == "1"
    pager = page.locator("#main .pager")
    assert pager.locator("button", has_text="Previous").is_disabled()
    expect(pager.locator(".pgat")).to_have_text("Page 1 of 4")
    pager.locator("button", has_text="Next").click()
    cnt.to_have_text("11\u201320 of 32 documents")
    assert rows(page)[0]["doc"] == "doc-11" and asked[-1]["page"] == "2"
    pager.locator("button", has_text="Previous").click()
    cnt.to_have_text("1\u201310 of 32 documents")
    assert page.eval_on_selector_all("#main .pager select option", "(o) => o.map((x) => x.value)") == ["10", "25", "50"]
    page.select_option("#main .pager select", "25")
    cnt.to_have_text("1\u201325 of 32 documents")
    assert len(rows(page)) == 25 and asked[-1]["per"] == "25"
    pager.locator("button", has_text="Next").click()
    cnt.to_have_text("26\u201332 of 32 documents")
    assert pager.locator("button", has_text="Next").is_disabled()
    page.reload()                                                        # Rows is remembered
    page.wait_for_selector("#main tbody tr.row")
    cnt.to_have_text("1\u201325 of 32 documents")
    page.select_option("#main .pager select", "50")
    cnt.to_have_text("32 documents")
    expect(pager.locator(".pgat")).to_have_text("Page 1 of 1")


def test_last_step_link_opens_step(docs, app_ws):
    page = docs
    doc = app_ws.docs_by_state["draft-ready"]
    link = row(page, doc).locator("td:nth-child(4) a")
    assert link.get_attribute("href") == f"/docs/{doc}/steps/s001"
    assert link.get_attribute("title") == "Open the document at this step"
    page.evaluate("() => { window.__keep = 1; }")
    link.click()
    page.wait_for_function("(p) => location.pathname === p", arg=f"/docs/{doc}/steps/s001")
    assert page.evaluate("() => window.__keep") == 1                      # routed, not reloaded


def test_title_and_row_click_open_the_document(docs, app_ws):
    page = docs
    doc = app_ws.docs_by_state["two-versions"]
    row(page, doc).locator("td:nth-child(3)").click()                     # the row, away from any link
    page.wait_for_function("(p) => location.pathname === p", arg=f"/docs/{doc}")


def test_menu_items_and_disabled_delete(docs, app_ws):
    page = docs
    names = app_ws.docs_by_state

    def menu(doc):
        row(page, doc).locator("button[aria-haspopup]").click()
        page.wait_for_selector("#main .menu")
        return page.eval_on_selector_all("#main .menu button", """(bs) => bs.map((b) => ({
          label: b.firstChild.textContent, sub: (b.querySelector('small') || {}).textContent || '',
          disabled: b.getAttribute('aria-disabled') === 'true', danger: b.classList.contains('del')}))""")
    items = menu(names["draft-ready"])
    assert [i["label"] for i in items] == ["Open", "Make another like this", "Save as template…", "Delete…"]
    assert items[3]["danger"] and not items[3]["disabled"]
    assert page.eval_on_selector("#main tr.row button[aria-expanded=true]", "(b) => b.getAttribute('aria-label')").startswith("Actions for ")
    page.keyboard.press("Escape")
    assert page.locator("#main .menu").count() == 0
    items = menu(names["published"])
    assert items[3]["label"] == "Delete…" and items[3]["disabled"]
    assert items[3]["sub"] == "Published documents cannot be deleted"
    page.locator("#main .menu button", has_text="Delete").click(force=True)  # disabled: nothing happens
    assert page.locator("#main .cfrow").count() == 0
    page.keyboard.press("Escape")
    menu(names["draft-ready"])
    page.locator("#main .menu button", has_text="Open").click()
    page.wait_for_function("(p) => location.pathname === p", arg=f"/docs/{names['draft-ready']}")


def test_no_horizontal_overflow(docs):
    page = docs
    for w in WIDTHS:
        set_viewport(page, w)
        page.wait_for_timeout(50)
        assert overflow(page) <= 0, w


def test_redraws_on_docs_event(page, proc, app_ws):
    open_app(page, proc, "/documents")
    page.wait_for_selector("#main tbody tr.row")
    page.evaluate("() => { document.querySelector('#main tbody').replaceChildren(); window.__keep = 1; }")
    assert count(page) == "6 documents"
    page.evaluate("() => DK.emit('docs', null)")
    page.wait_for_selector("#main tbody tr.row")
    assert len(rows(page)) == 6 and page.evaluate("() => window.__keep") == 1


# ---------- a workspace this file may change ----------

def _js(f, *argv):
    code, out, err = jc.run_json([*argv, "--json"], f.env, f.root)
    assert code in (0, 1), (argv, out, err)


@pytest.fixture(scope="module")
def mut(_chromium, tmp_path_factory):
    f = build_app_ws(tmp_path_factory.mktemp("docspage"))
    for doc, title in (("long-title", LONG), ("rtl-title", RTL), ("hostile-title", HOSTILE)):
        _js(f, "new", doc, "--template", "post", "--input", f"title={title}", "--input", "audience=engineers")
    env = {**os.environ, **f.env}
    for args in (("add", "-A"), ("commit", "-q", "-m", "odd titles")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env=env)
    p = app_server(f.root, f.env)
    yield f, p
    p.stop()


def test_long_and_hostile_titles(page, mut):
    f, proc = mut
    open_app(page, proc, "/documents")
    page.wait_for_selector("#main tbody tr.row")
    page.on("dialog", lambda d: (_ for _ in ()).throw(AssertionError("a dialog opened: " + d.message)))
    got = {r["doc"]: r for r in rows(page)}
    assert got["long-title"]["title"] == LONG and got["rtl-title"]["title"] == RTL
    assert got["hostile-title"]["title"] == HOSTILE                      # text, not markup
    assert page.locator("#main img, #main script").count() == 0
    assert page.evaluate("() => window.__pwn") is None
    assert "onerror" in page.inner_text("#main")
    for w in (1440, 760, 390):
        set_viewport(page, w)
        page.wait_for_timeout(50)
        assert overflow(page) <= 0, w
        h = page.eval_on_selector('#main tr.row[data-doc="long-title"] .t1',
                                  "(a) => [a.getBoundingClientRect().height, parseFloat(getComputedStyle(a).lineHeight)]")
        assert h[0] <= 2 * h[1] + 1, (w, h)                             # clamped to two lines
    row(page, "long-title").locator("button[aria-haspopup]").click()    # the menu and the confirm row hold text too
    page.locator("#main .menu button", has_text="Delete…").click()
    assert LONG in page.inner_text("#main .cfrow")
    assert overflow(page) <= 0


def test_delete_confirm_row_then_gone(page, mut):
    f, proc = mut
    open_app(page, proc, "/documents")
    page.wait_for_selector("#main tbody tr.row")
    doc = f.docs_by_state["brief-only"]
    before = len(rows(page))
    page.evaluate("() => { window.__keep = 1; }")
    row(page, doc).locator("button[aria-haspopup]").click()
    page.locator("#main .menu button", has_text="Delete…").click()
    cf = page.locator("#main .cfrow")
    assert cf.inner_text().split("\n")[0] == 'Delete "Brief only" and all its drafts? It was never published. You can get it back from git.'
    assert cf.locator("button").all_inner_texts() == ["Cancel", "Delete document"]
    assert page.evaluate("() => document.activeElement.textContent") == "Cancel"
    cf.locator("button", has_text="Cancel").click()
    assert page.locator("#main .cfrow").count() == 0 and len(rows(page)) == before
    assert (f.root / "docs" / doc).is_dir()
    row(page, doc).locator("button[aria-haspopup]").click()
    page.locator("#main .menu button", has_text="Delete…").click()
    page.locator("#main .cfrow button", has_text="Delete document").click()
    page.wait_for_function("(d) => !document.querySelector(`#main tr.row[data-doc=\"${d}\"]`)", arg=doc)
    assert len(rows(page)) == before - 1 and page.locator("#main .cfrow").count() == 0
    assert page.evaluate("() => window.__keep") == 1                    # no reload
    assert not (f.root / "docs" / doc).exists()
    assert count(page) == f"{before - 1} documents"


def test_delete_published_is_not_offered_and_the_api_refuses(page, mut):
    f, proc = mut
    open_app(page, proc, "/documents")
    page.wait_for_selector("#main tbody tr.row")
    doc = f.docs_by_state["published"]
    status = page.evaluate("""async (d) => { try { await DK.api('/api/docs/' + d + '/delete', {method: 'POST', body: {}}); return 200; }
      catch (e) { return [e.status, e.error]; } }""", doc)
    assert status == [409, "Published documents cannot be deleted"]
    assert (f.root / "docs" / doc).is_dir()


def test_delete_error_shows_in_the_confirm_row(page, mut):
    f, proc = mut
    open_app(page, proc, "/documents")
    page.wait_for_selector("#main tbody tr.row")
    doc = f.docs_by_state["draft-ready"]
    page.route("**/api/docs/*/delete", lambda r: r.fulfill(status=409, content_type="application/json",
                                                           body='{"error": "job j1 is still running on x"}'))
    row(page, doc).locator("button[aria-haspopup]").click()
    page.locator("#main .menu button", has_text="Delete…").click()
    page.locator("#main .cfrow button", has_text="Delete document").click()
    page.wait_for_selector("#main .cfrow .err:not([hidden])")
    assert page.inner_text("#main .cfrow .err") == "job j1 is still running on x"
    assert row(page, doc).count() == 1 and page.locator("#main .cfrow button:not([disabled])").count() == 2


def test_delete_disabled_for_a_claim_and_warnings_shown(page, mut):
    f, proc = mut
    import datetime as dt
    doc = f.docs_by_state["waiting-picks"]
    now = dt.datetime.now(dt.timezone.utc)
    claim = f.root / ".claims" / f"{doc}.yaml"
    claim.parent.mkdir(exist_ok=True)
    claim.write_text(f"who: sam\nsince: {now.isoformat()}\nexpires: {(now + dt.timedelta(hours=2)).isoformat()}\n")
    try:
        open_app(page, proc, "/documents")
        page.wait_for_selector("#main tbody tr.row")
        row(page, doc).locator("button[aria-haspopup]").click()
        item = page.locator("#main .menu button", has_text="Delete…")
        assert item.get_attribute("aria-disabled") == "true"
        assert f"sam is working on {doc}." in item.inner_text()
        page.keyboard.press("Escape")
    finally:
        claim.unlink()
    page.route("**/api/docs/*/delete", lambda r: r.fulfill(status=200, content_type="application/json",
                                                           body='{"deleted": "x", "warnings": ["the Library was not updated"]}'))
    row(page, f.docs_by_state["two-versions"]).locator("button[aria-haspopup]").click()
    page.locator("#main .menu button", has_text="Delete…").click()
    page.locator("#main .cfrow button", has_text="Delete document").click()
    page.wait_for_selector("#main .note:not([hidden])")
    assert "the Library was not updated" in page.inner_text("#main .note")


def test_unpublish_is_offered_only_where_it_can_and_asks_first(page, mut):
    """0.5.2: Unpublish… shows only on a row whose `unpublish` lists a destination; its dialog names the page; Keep it
    live (the focus) sends nothing; Unpublish sends the destination."""
    import json
    f, proc = mut
    doc = f.docs_by_state["published"]
    choice = {"target": "web", "label": "Web", "url": "https://example.com/pages/x/", "path": "site/pages/x.md"}

    def listing(route):
        r = route.fetch()
        body = r.json()
        for d in body["documents"]:
            d["unpublish"] = [choice] if d["doc"] == doc else []
        route.fulfill(response=r, body=json.dumps(body), content_type="application/json")
    sent = []

    def unpublish(route):
        sent.append(route.request.post_data_json)
        route.fulfill(status=200, content_type="application/json", body='{"job": "j9", "doc": "%s"}' % doc)
    page.route("**/api/documents?*", listing)   # 0.5.4: the page asks for one page (?per=...)
    page.route("**/api/docs/*/unpublish", unpublish)
    open_app(page, proc, "/documents")
    page.wait_for_selector("#main tbody tr.row")
    row(page, f.docs_by_state["draft-ready"]).locator("button[aria-haspopup]").click()
    assert page.locator("#main .menu button", has_text="Unpublish").count() == 0
    page.keyboard.press("Escape")
    row(page, doc).locator("button[aria-haspopup]").click()
    page.locator("#main .menu button", has_text="Unpublish…").click()
    dlg = page.locator(".dkunpub [role=dialog], .dkunpub").first
    page.wait_for_selector(".dkunpub h2")
    title = page.inner_text(".dkunpub h2")
    assert title.startswith("Unpublish ") and title.endswith("?")
    text = dlg.inner_text()
    assert "https://example.com/pages/x/" in text and "file is kept" in text.lower().replace("its file", "file")
    assert page.evaluate("() => document.activeElement.textContent") == "Keep it live"
    page.locator(".dkunpub button", has_text="Keep it live").click()
    assert page.locator(".dkunpub").count() == 0 and sent == []
    row(page, doc).locator("button[aria-haspopup]").click()
    page.locator("#main .menu button", has_text="Unpublish…").click()
    # Unpublish closes the box and loads the list again: wait for that load, so `listing` is not still fetching when
    # the routes go and the page closes (its route would then fall through to the page fixture's guard, already handled)
    with page.expect_response(lambda r: "/api/documents?" in r.url):
        page.locator(".dkunpub button.danger", has_text="Unpublish").click()
    page.wait_for_function("() => !document.querySelector('.dkunpub')")
    assert sent == [{"target": "web"}]
    page.unroute_all(behavior="wait")       # a load still in a handler finishes first


# ---------- an empty workspace ----------

@pytest.fixture(scope="module")
def empty(_chromium, tmp_path_factory):
    root = tmp_path_factory.mktemp("emptyws") / "ws"
    (root / "docs").mkdir(parents=True)
    (root / "dockitchen.workspace.yaml").write_text(yaml.safe_dump({}))
    p = app_server(root, {"HOME": str(root.parent), "WRITER_BACKEND": "fake"})
    yield p
    p.stop()


def test_empty_workspace_states(page, empty):
    open_app(page, empty, "/documents")
    page.wait_for_selector("#main .empty")
    assert page.inner_text("#main .empty b") == "No documents yet"
    assert page.inner_text("#main .empty span") == "Start one from a template."
    btn = page.locator("#main .empty a.btn.pri")
    assert btn.inner_text() == "Choose a template" and btn.get_attribute("href") == "/templates"
    assert count(page) == "0 documents"
    assert rows(page) == []


@pytest.mark.parametrize("width", [1440, 760, 390])
def test_new_document_sits_at_the_right_of_the_heading(page, proc, width):
    """0.6.2: New document is on the "Documents" heading's line, at its right edge, and above the lead text; on a
    narrow window it stays on the page and does not overlap the heading."""
    open_app(page, proc, "/documents")
    page.wait_for_selector("#main tbody tr.row")
    set_viewport(page, width)
    page.wait_for_timeout(100)
    h1, btn, lead, ph = (page.locator(s).bounding_box() for s in ("#main .ph h1", "#main .ph a.btn.pri", "#main .ph p",
                                                                  "#main .ph"))
    assert btn["x"] + btn["width"] <= width                                 # on screen
    assert abs((btn["x"] + btn["width"]) - (ph["x"] + ph["width"])) <= 1    # at the header's right edge
    assert btn["y"] + btn["height"] <= lead["y"] + 1                        # above the lead text
    same_line = btn["y"] < h1["y"] + h1["height"] and h1["y"] < btn["y"] + btn["height"]
    assert same_line, (h1, btn)
    assert h1["x"] + h1["width"] <= btn["x"]                                # beside the heading, not over it


# ---------- the mockup ----------

@pytest.mark.parametrize("width", [1440, 760, 390])
def test_like_mockup_shots(page, proc, width):
    open_app(page, proc, "/documents")
    page.wait_for_selector("#main tbody tr.row")
    mock = mockup_page(page, "documents", width)
    set_viewport(page, width)
    page.wait_for_timeout(100)
    for sel, props in [("h1", ["font-size", "font-weight", "line-height", "margin-top", "margin-bottom"]),
                       (".ph p", ["color", "font-size", "margin-top"]),
                       (".ph .acts .btn", ["height", "border-radius", "background-color", "color"]),
                       (".toolbar .ctl > span", ["font-size", "color", "font-weight"]),
                       (".toolbar input[type=search]", ["height", "width", "border-radius", "padding-left"]),
                       (".toolbar select", ["height", "border-radius"]),
                       (".seg", ["height", "border-radius", "border-top-color"]),
                       (".count", ["font-size", "color"]),
                       (".tablewrap", ["border-radius", "border-top-color", "background-color"]),
                       ("thead th", ["background-color", "color", "font-size", "padding-top", "padding-left"]),
                       ("tbody td", ["padding-top", "padding-left", "border-bottom-color", "font-size"]),
                       (".t1", ["font-weight", "font-size", "color"]),
                       (".guide", ["font-size", "color", "margin-top"]),
                       (".st", ["font-size", "border-radius", "padding-left"]),
                       ("td .btn.sm", ["height", "border-radius"])]:
        read = """([s, scope, props]) => { const e = document.querySelector(scope + ' ' + s); if (!e) return null;
          const cs = getComputedStyle(e); return Object.fromEntries(props.map((p) => [p, cs.getPropertyValue(p)])); }"""
        if width <= 760 and sel in ("thead th", "tbody td"):
            props = [p for p in props if p != "padding-left"]               # 8px at small widths in both
        if sel == ".toolbar input[type=search]":
            props = [p for p in props if p != "width"]                      # 260px, or the full line on small screens
        a, m = page.evaluate(read, [sel, "#main", props]), mock.evaluate(read, [sel, "#v-documents", props])
        assert a is not None and m is not None, sel
        for p in props:
            assert a[p] == m[p], (width, sel, p, a[p], m[p])
    a_col = page.eval_on_selector_all("#main thead th", "(h) => h.filter((x) => x.offsetParent).map((x) => x.textContent)")
    m_col = mock.eval_on_selector_all("#v-documents thead th", "(h) => h.filter((x) => x.offsetParent).map((x) => x.textContent)")
    assert a_col == m_col, (width, a_col, m_col)                              # the folding rule: the same columns stay
    assert overflow(page) <= 0
    a_png, m_png = shot_pair("documents", page, mock, width)
    assert a_png.stat().st_size > 1000 and m_png.stat().st_size > 1000


@pytest.mark.parametrize("width", [1440, 390])
def test_menu_on_the_last_row_is_not_clipped(docs, width):
    page = docs
    set_viewport(page, width)
    page.wait_for_timeout(50)
    page.locator("#main tr.row").last.locator("button[aria-haspopup]").click()
    page.wait_for_selector("#main .menu")
    for label in ("Open", "Delete…"):
        hit = page.evaluate("""(label) => { const b = [...document.querySelectorAll('#main .menu button')].find((x) => x.firstChild.textContent === label);
          const r = b.getBoundingClientRect(), top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          return { onTop: b === top || b.contains(top), inside: r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight }; }""", label)
        assert hit == {"onTop": True, "inside": True}, (width, label, hit)
