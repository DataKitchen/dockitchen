"""The app shell against the design mockup (Step 2.5, Task 2): tokens, the top bar's geometry, tabs, the Menu fold and
its keyboard, theme, the one button style, no external requests, no overflow, step-link routing and `DK.el`.
Browser tests skip where Playwright or Chromium is missing; the last two tests need no browser."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

from . import compare
from .browser import open_app
from .compare import MOCKUP, WIDTHS, assert_chrome_like_mockup, box, mockup_page, set_viewport, shot_pair, styles, tokens

STATIC = Path(__file__).resolve().parents[2] / "src" / "dockitchen" / "app" / "static"
MOCKUP_SHA256 = "d1be3ea7c3daaa4ed51b789bc341ee81c1ccd22ff0a7db530d417f7fea59aa0a"   # re-pinned in Task 48e: the document bar is a second row
TABS = {"documents": "/documents", "templates": "/templates", "settings": "/settings", "instructions": "/instructions"}


def paths(ws) -> list[str]:
    d = ws.docs_by_state
    return ["/", "/documents", "/templates", "/templates/post", "/settings", "/instructions",
            f"/docs/{d['draft-ready']}", f"/docs/{d['draft-ready']}/steps/s001", f"/docs/{d['brief-only']}"]


@pytest.fixture
def app(page, proc):
    return open_app(page, proc)


def resized(page, width: int) -> None:
    # Wait for the window's resize event itself, not a fixed pause: innerWidth changes before the event fires, and on a
    # slow machine 30 ms was not always enough for the page's own resize listener (registered first, so run first).
    changes = page.evaluate("(w) => { window.__resized = false; if (window.innerWidth === w) return false;"
                            " window.addEventListener('resize', () => { window.__resized = true; }, {once: true});"
                            " return true; }", width)
    set_viewport(page, width)
    page.wait_for_function("([w, c]) => window.innerWidth === w && (!c || window.__resized)", arg=[width, changes])
    page.wait_for_timeout(30)


def is_folded(page) -> bool:
    return page.evaluate("() => document.querySelector('.top').classList.contains('folded')")


# ---------- tokens and geometry ----------

def test_tokens_equal_mockup_light_and_dark(app):
    mock = mockup_page(app)
    assert len(compare.TOKENS) >= 28
    for theme in ("light", "dark"):
        a, m = tokens(app, theme), tokens(mock, theme)
        assert a == m, {k: (a[k], m[k]) for k in a if a[k] != m[k]}
    assert tokens(app, "dark")["--bg"] != tokens(app, "light")["--bg"]


def test_type_and_chrome_styles_equal_mockup(app):
    mock = mockup_page(app)
    checks = [("body", ["font-family", "font-size", "line-height", "color", "background-color"]),
              (".top", ["background-color", "border-bottom-width", "border-bottom-color", "position", "z-index"]),
              (".brand", ["font-size", "font-weight", "color"]),
              (".tabs a", ["font-size", "font-weight", "color", "padding-left", "padding-right"]),
              ("#jobsbtn", ["height", "border-radius", "border-top-color", "background-color", "font-weight"]),
              ("#jobs", ["position", "border-radius", "width"])]
    for sel, props in checks:
        assert styles(app, sel, props) == styles(mock, sel, props), sel


@pytest.mark.parametrize("width", WIDTHS)
def test_top_bar_geometry_like_mockup(app, width):
    mock = mockup_page(app, "documents", width)
    set_viewport(app, width)
    assert_chrome_like_mockup(app, mock, width)


def test_shots_written(app):
    mock = mockup_page(app)
    for width in WIDTHS:
        a, m = shot_pair("shell", app, mock, width)
        assert a.stat().st_size > 1000 and m.stat().st_size > 1000, (a, m)


# ---------- tabs, Menu, theme, buttons ----------

def test_tabs_highlight_current_page(page, proc, app_ws):
    d = app_ws.docs_by_state["draft-ready"]
    cases = [("/", "documents"), ("/documents", "documents"), ("/templates", "templates"),
             ("/templates/post", "templates"), ("/settings", "settings"), ("/instructions", "instructions"),
             (f"/docs/{d}", "documents"), (f"/docs/{d}/steps/s001", "documents")]
    for path, tab in cases:
        open_app(page, proc, path)
        current = page.eval_on_selector_all("#navtabs a[aria-current]", "(a) => a.map((x) => x.dataset.tab)")
        assert current == [tab], (path, current)


def test_tab_click_routes_without_reload(app):
    app.evaluate("() => { window.__keep = 1; }")
    app.click("#navtabs a[data-tab=settings]")
    app.wait_for_function("() => location.pathname === '/settings'")
    assert app.evaluate("() => window.__keep") == 1                    # pushState, no page load
    assert app.eval_on_selector("#navtabs a[data-tab=settings]", "(a) => a.getAttribute('aria-current')") == "page"
    app.go_back()
    app.wait_for_function("() => location.pathname === '/'")
    assert app.eval_on_selector("#navtabs a[data-tab=documents]", "(a) => a.getAttribute('aria-current')") == "page"


def test_menu_folds_at_960_not_961(app):
    resized(app, 960)
    assert is_folded(app) and app.is_visible("#menubtn") and not app.is_visible("#navtabs")
    resized(app, 961)
    assert not is_folded(app) and not app.is_visible("#menubtn") and app.is_visible("#navtabs")


def test_menu_folds_at_960_in_docmode_too(page, proc, app_ws):
    """Task 48e: a document's bar is its own row under the app row, so the app row folds where every page's does."""
    open_app(page, proc, f"/docs/{app_ws.docs_by_state['draft-ready']}")
    assert page.evaluate("() => document.body.classList.contains('docmode')")
    resized(page, 1280)
    assert not is_folded(page)
    resized(page, 961)
    assert not is_folded(page)
    resized(page, 960)
    assert is_folded(page)


def test_menu_keyboard(app):
    resized(app, 760)
    app.focus("#menubtn")
    app.keyboard.press("ArrowDown")
    assert app.evaluate("() => document.querySelector('.top').classList.contains('menuopen')")
    assert app.evaluate("() => document.activeElement.dataset.tab") == "documents"        # the current page first
    app.keyboard.press("ArrowDown")
    assert app.evaluate("() => document.activeElement.dataset.tab") == "templates"
    app.keyboard.press("ArrowUp")
    app.keyboard.press("ArrowUp")
    assert app.evaluate("() => document.activeElement.dataset.tab") == "admin"      # wraps round (the owner is an admin)
    app.keyboard.press("Escape")
    assert not app.evaluate("() => document.querySelector('.top').classList.contains('menuopen')")
    assert app.evaluate("() => document.activeElement.id") == "menubtn"
    assert app.eval_on_selector("#menubtn", "(b) => b.getAttribute('aria-expanded')") == "false"
    app.click("#menubtn")                              # a click opens it, a click outside closes it
    assert app.is_visible("#navtabs")
    app.mouse.click(400, 600)
    assert not app.is_visible("#navtabs")


def test_theme_cycles_auto_light_dark_and_persists(app):
    def state():
        return app.evaluate("() => [document.documentElement.dataset.theme || 'auto', localStorage.getItem('dk-app-theme'),"
                            " document.querySelector('#c-theme').getAttribute('aria-label')]")
    assert state() == ["auto", None, "Theme: auto"]
    seen = []
    for want in ("light", "dark", "auto"):
        app.click("#c-theme")
        seen.append(state())
        assert seen[-1] == [want, want, f"Theme: {want}"], seen
    app.click("#c-theme")
    app.reload()
    app.wait_for_selector("html[data-dk-ready]")
    assert state()[:2] == ["light", "light"]           # persists across a reload
    app.click("#c-theme")
    app.reload()
    app.wait_for_selector("html[data-dk-ready]")
    assert state()[:2] == ["dark", "dark"]
    assert app.evaluate("() => getComputedStyle(document.body).backgroundColor") == "rgb(17, 22, 19)"
    assert app.eval_on_selector("#c-theme", "(b) => b.querySelector('svg') !== null")


def test_theme_event_and_api(app):
    app.evaluate("() => { window.__t = []; DK.on('theme', (m) => window.__t.push(m)); DK.theme.set('dark'); DK.theme.set('auto'); }")
    assert app.evaluate("() => window.__t") == ["dark", "auto"]


def test_one_button_style(app):
    set_viewport(app, 960)                              # the Menu button shows too
    app.evaluate("""() => { const m = document.querySelector('#main');
      for (const [id, cls] of [['plain', 'btn'], ['pri', 'btn pri'], ['sm', 'btn sm'], ['danger', 'btn danger']]) {
        const b = DK.el('button', cls, id); b.id = 't-' + id; b.type = 'button'; m.append(b); }
}""")
    props = ["height", "border-top-left-radius", "background-color", "border-top-color", "color"]
    root = app.evaluate("() => { const cs = getComputedStyle(document.documentElement); return Object.fromEntries(['--accent', '--surface', '--line-strong', '--on-accent', '--fg', '--danger'].map((n) => [n, cs.getPropertyValue(n).trim()])); }")
    app.evaluate("""() => { const probe = document.createElement('i'); probe.id = 'probe'; document.body.append(probe);
      window.__rgb = (v) => { probe.style.color = v; return getComputedStyle(probe).color; }; }""")

    def rgb(v):
        return app.evaluate("(v) => window.__rgb(v)", v)
    plain, pri, sm = (styles(app, f"#t-{n}", props) for n in ("plain", "pri", "sm"))
    assert plain["height"] == "34px" and pri["height"] == "34px" and sm["height"] == "28px"
    for s in (plain, pri, sm):
        assert s["border-top-left-radius"] == "8px"
    assert pri["background-color"] == rgb(root["--accent"]) and pri["color"] == rgb(root["--on-accent"])
    assert plain["background-color"] == rgb(root["--surface"]) and plain["border-top-color"] == rgb(root["--line-strong"])
    assert sm["background-color"] == plain["background-color"]
    for sel in ("#jobsbtn", "#c-theme", "#menubtn"):
        s = styles(app, sel, props)
        assert s["height"] == "34px" and s["border-top-left-radius"] == "8px" and s["background-color"] == plain["background-color"], sel
    assert box(app, "#c-theme")[2] == 34


# ---------- requests, overflow, routing, DK.el ----------

def test_no_external_requests(page, proc, app_ws):
    for path in paths(app_ws):
        open_app(page, proc, path)
        page.wait_for_timeout(100)
    assert page.dk_blocked == []                       # the fixture checks it again at teardown
    page.dk_allowed.discard(proc.origin)               # prove the guard works: the app's own origin is now foreign
    page.evaluate("(u) => fetch(u).catch(() => 0)", proc.url + "/api/workspace")
    page.wait_for_timeout(100)
    assert page.dk_blocked, "the guard did not record a foreign request"
    page.dk_blocked.clear()


@pytest.mark.parametrize("width", WIDTHS)
def test_no_horizontal_overflow(page, proc, app_ws, width):
    set_viewport(page, width)
    for path in paths(app_ws):
        open_app(page, proc, path)
        over = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
        assert over[0] <= over[1], (path, width, over)


def test_step_link_path_routes_to_doc_view(page, proc, app_ws):
    d = app_ws.docs_by_state["draft-ready"]
    open_app(page, proc, f"/docs/{d}/steps/s001")
    assert page.evaluate("() => document.body.classList.contains('docmode')")
    assert page.is_visible("#v-doc") and page.is_hidden("#main")
    assert page.evaluate("() => document.documentElement.dataset.dkReady") == "doc"
    assert page.is_visible("#docbar")
    open_app(page, proc, f"/docs/{d}")
    assert page.evaluate("() => document.body.classList.contains('docmode')")
    resized(page, 1440)
    page.click("#navtabs a[data-tab=templates]")
    page.wait_for_function("() => location.pathname === '/templates'")
    assert not page.evaluate("() => document.body.classList.contains('docmode')")
    assert page.is_hidden("#v-doc")


def test_dk_el_never_parses_html(app):
    got = app.evaluate("""() => { const e = DK.el('b', null, '<img src=x onerror=alert(1)>');
      return [e.childNodes.length, e.firstChild.nodeType, e.querySelector('img') === null, e.textContent, e.innerHTML]; }""")
    assert got == [1, 3, True, "<img src=x onerror=alert(1)>", "&lt;img src=x onerror=alert(1)&gt;"]


def test_api_adds_token_and_rejects_with_status(app):
    ok = app.evaluate("() => DK.api('/api/workspace').then((w) => Object.keys(w).sort())")
    assert ok == ["documents", "git", "laptop", "name", "published_any", "root", "setup", "user", "version", "welcome"]
    bad = app.evaluate("() => DK.api('/api/nothing-here').then(() => null, (e) => e)")
    assert bad["status"] == 404 and bad["error"]
    # a change carries the CSRF token: a POST to a missing route answers 404, not 403
    post = app.evaluate("() => DK.api('/api/nothing-here', {method: 'POST', body: {a: 1}}).then(() => null, (e) => e.status)")
    assert post == 404


def test_helpers_copy(app):
    got = app.evaluate("() => [DK.plural(1, 'step'), DK.plural(2, 'step'), DK.leftText(0), DK.leftText(89.4), DK.leftText(90), DK.leftText(150)]")
    assert got == ["1 step", "2 steps", "about 1 s left", "about 89 s left", "about 2 min left", "about 3 min left"]


def test_docbar_and_doc_menu_api(page, proc, app_ws):
    # no live events: the workspace is shared with the other tests running beside this one, and a `doc` or `jobs`
    # event from their changes refreshes the page, which writes the bar this test sets by hand (Task 16: it failed
    # under -n 6 that way, never alone)
    page.route("**/api/events", lambda r: r.fulfill(status=204, body=""))
    open_app(page, proc, f"/docs/{app_ws.docs_by_state['draft-ready']}")
    page.set_viewport_size({"width": 1440, "height": 800})
    # the document page (Task 4) fills the bar itself once its canvas loads: let it, then take its canvas away
    page.wait_for_function("() => { const w = document.querySelector('iframe.cv')?.contentWindow;"
                           " return !!(w && w.__DK_HOST__ && w.document.querySelector('.card')); }")
    # its first load and any refresh have landed (each writes the bar); a canvas that has left the page never writes
    # it again (doc.js attach: its late comment list used to, under load), so nothing overwrites the bar set below
    page.wait_for_function("() => DK.docRefreshes() === 0")
    page.evaluate("() => document.querySelector('iframe.cv').remove()")
    page.evaluate("""() => { window.__ran = [];
      DK.docbar.set({title: 'A title', status: {word: 'Draft ready', tone: 'ok'},
        action: {label: 'Rebuild', primary: true, run: () => window.__ran.push('rb')},
        publish: {visible: true, run: () => window.__ran.push('pub')},
        progress: {text: '40% · about 5 s left', title: 'Step 2', cancel: () => window.__ran.push('cancel')}}); }""")
    assert page.inner_text("#c-title") == "A title" and page.inner_text("#c-status") == "Draft ready"
    assert page.get_attribute("#c-status", "class") == "st ok"
    assert "pri" in page.get_attribute("#c-rb", "class") and page.is_visible("#c-pub") and page.is_visible("#c-jcancel")
    for sel in ("#c-rb", "#c-pub", "#c-jcancel"):
        page.click(sel)
    assert page.evaluate("() => window.__ran") == ["rb", "pub", "cancel"]
    page.evaluate("() => DK.docbar.set({action: {label: 'Rebuild', disabled: 'Edit the text first', run: () => window.__ran.push('x')}, progress: null})")
    page.click("#c-rb", force=True)                   # aria-disabled: the click does nothing
    assert page.evaluate("() => window.__ran.length") == 3 and page.get_attribute("#c-rb", "title") == "Edit the text first"
    assert page.is_hidden("#c-jprog") and page.is_hidden("#c-jcancel")
    # the document menu: order, a disabled item with its reason, a danger item after a rule. Pages register their own
    # items (Documents: Open, Delete…), so this adds items of its own, labelled "T-…", and looks only at those.
    page.evaluate("""() => { DK.docMenu.add({label: 'T-Delete', sub: 'Removes it', order: 91, danger: true, enabled: () => true, run: (d) => window.__ran.push('del:' + d)});
      DK.docMenu.add({label: 'T-Open', order: 11, enabled: () => true, run: () => {}});
      DK.docMenu.add({label: 'T-Copy', sub: 'ignored', order: 21, enabled: () => 'Not yet', run: () => {}}); }""")
    got = page.evaluate("() => DK.docMenu.items('d1').filter((i) => i.label.startsWith('T-')).map((i) => [i.label, i.sub, i.disabled, i.danger])")
    assert got == [["T-Open", "", False, False], ["T-Copy", "Not yet", True, False], ["T-Delete", "Removes it", False, True]]
    page.evaluate("() => { const w = document.createElement('span'); w.className = 'menuwrap'; const b = document.createElement('button'); b.id = 'mb'; b.setAttribute('aria-haspopup', 'menu'); w.append(b); document.body.append(w); DK.docMenu.open(b, 'd1'); }")
    assert page.evaluate("() => document.activeElement.parentNode.classList.contains('menu')")
    page.evaluate("() => [...document.querySelectorAll('.menu button')].find((b) => b.firstChild.textContent === 'T-Open').focus()")
    page.keyboard.press("ArrowDown")                  # skips the disabled T-Copy
    assert page.evaluate("() => document.activeElement.firstChild.textContent") != "T-Copy"
    page.evaluate("() => [...document.querySelectorAll('.menu button')].find((b) => b.firstChild.textContent === 'T-Delete').focus()")
    page.keyboard.press("Enter")
    assert page.evaluate("() => window.__ran.at(-1)") == "del:d1" and page.locator(".menu").count() == 0


def test_server_events_reach_listeners(page, app_ws):
    """A real event: events.publish in the server process travels over /api/events to a DK.on listener."""
    from dockitchen.app import events
    from .http import running
    with running(app_ws.root) as srv:
        open_app(page, srv)
        page.evaluate("() => { window.__ev = []; DK.on('docs', (d) => window.__ev.push(d)); }")
        for _ in range(50):                  # publish until the stream is connected (an event before it is lost)
            events.publish("docs", n=7)
            page.wait_for_timeout(200)
            if page.evaluate("() => window.__ev.length"):
                break
        assert page.evaluate("() => window.__ev[0]") == {"n": 7}


def test_no_focus_ring_on_load_or_mouse_click_but_after_tab(page, proc):
    open_app(page, proc)
    assert page.evaluate("() => document.querySelector(':focus-visible')") is None
    page.click("#navtabs a[data-tab=settings]")
    page.wait_for_function("() => location.pathname === '/settings'")
    assert page.evaluate("() => document.querySelector(':focus-visible')") is None
    page.click("#c-theme")
    assert page.evaluate("() => document.querySelector(':focus-visible')") is None
    resized(page, 760)
    page.click("#menubtn")
    assert page.evaluate("() => document.querySelector(':focus-visible')") is None
    page.keyboard.press("Escape")
    resized(page, 1440)
    page.evaluate("() => document.activeElement.blur()")
    page.keyboard.press("Tab")
    got = page.evaluate("""() => { const e = document.querySelector(':focus-visible');
      return e && [e.className || e.id, getComputedStyle(e).outlineStyle, getComputedStyle(e).outlineWidth,
                   getComputedStyle(e).outlineColor, getComputedStyle(document.documentElement).getPropertyValue('--ring').trim()]; }""")
    assert got and got[1] == "solid" and got[2] == "2px", got
    ring = page.evaluate("() => { const i = document.createElement('i'); i.style.color = '#137742'; document.body.append(i); return getComputedStyle(i).color; }")
    assert got[3] == ring, got


PROBE_HTML = "</head>"
PROBE_JS = """
window.__renders = 0;
DK.page('settings', {match: /^\\/settings\\/?$/, tab: 'settings', live: false, title: () => 'Probe',
  render(main) { window.__renders++; DK.on('docs', () => {}); main.append(helper()); }});
const helper = () => DK.el('p', null, 'probe ok');       // declared after DK.page: a render inside it would throw
"""


def test_page_files_register_before_the_first_draw(page, proc):
    """pages/*.js are deferred scripts: the shell starts after them and draws once. (The probe takes the name of the
    Settings page, so it replaces it in place; every stub has a real page now, so "a real page beats a stub" has no
    route left to show it on.)"""
    def shell(route):
        r = route.fetch()
        route.fulfill(response=r, body=r.text().replace(PROBE_HTML, '<script defer src="/static/pages/zz-probe.js"></script></head>', 1))

    page.route("**/settings", shell)
    page.route("**/static/pages/zz-probe.js", lambda route: route.fulfill(body=PROBE_JS, content_type="application/javascript"))
    open_app(page, proc, "/settings")
    assert page.evaluate("() => window.__renders") == 1
    assert page.inner_text("#main") == "probe ok"
    cur = page.evaluate("() => { const c = DK.current(); return [c.name, c.subscribed, c.spec.live, c.params.length]; }")
    assert cur == ["settings", True, False, 0]      # the probe replaced the Settings page; it subscribed itself
    assert page.evaluate("() => document.title") == "Probe · DocKitchen"


def test_late_page_registration_renders_once_after_the_script(page, proc):
    open_app(page, proc, "/instructions")
    late = """window.__n = 0; window.__err = null;
      DK.page('instructions', {match: /^\\/instructions\\/?$/, tab: 'instructions', title: () => 'Late',
        render(main) { window.__n++; try { main.append(later()); } catch (e) { window.__err = String(e); } }});
      const later = () => DK.el('p', null, 'late ok');"""
    page.route("**/static/pages/zz-late.js", lambda route: route.fulfill(body=late, content_type="application/javascript"))
    load = "() => { const s = document.createElement('script'); s.src = '/static/pages/zz-late.js'; document.head.append(s); }"
    page.evaluate(load)
    page.wait_for_function("() => window.__n >= 1")
    page.wait_for_timeout(100)
    assert page.evaluate("() => [window.__n, window.__err]") == [1, None]
    assert page.inner_text("#main") == "late ok"
    other = "DK.page('elsewhere', {match: /^\\/nowhere$/, tab: '', title: () => '', render() { window.__n = 99; }});"
    page.route("**/static/pages/zz-other.js", lambda route: route.fulfill(body=other, content_type="application/javascript"))
    page.evaluate(load.replace("zz-late", "zz-other"))
    page.wait_for_timeout(100)
    assert page.evaluate("() => window.__n") == 1       # a page that does not own the current path does not redraw


def test_docbar_is_cleared_on_every_route(page, proc):
    open_app(page, proc, "/documents")
    assert page.is_hidden("#c-status")                  # hidden until a page sets it
    page.evaluate("""() => DK.docbar.set({title: 'T', status: {word: 'Draft ready', tone: 'ok'},
      action: {label: 'Go', run() {}}, publish: {visible: true}, progress: {text: 'x', cancel() {}}})""")
    page.evaluate("() => DK.go('/settings')")
    got = page.evaluate("""() => [document.querySelector('#c-title').textContent, document.querySelector('#c-status').hidden,
      document.querySelector('#c-rb').hidden, document.querySelector('#c-pub').hidden,
      document.querySelector('#c-jprog').hidden, document.querySelector('#c-jcancel').hidden]""")
    assert got == ["", True, True, True, True, True]


# ---------- no browser needed ----------

def test_mockup_copy_pinned():
    assert hashlib.sha256(MOCKUP.read_bytes()).hexdigest() == MOCKUP_SHA256


VENDOR = re.compile(r"datakitchen|dkinternal|Pharma Post|writers/datakitchen|claude-opus-5-5|pharma|\bchris\b|larder", re.I)
OWN_HOME = re.compile(r"DataKitchen/dockitchen|DataKitchen/example-(site|org)|datakitchen\.github\.io/dockitchen", re.I)


def test_mockup_fixture_passes_leak_gate():
    text = OWN_HOME.sub("", MOCKUP.read_text(encoding="utf-8"))
    hits = sorted({m.group(0) for m in VENDOR.finditer(text) if m.group(0).lower() != "larder"})
    assert hits == []
    assert "larder" in text.lower()                    # the sample text is design content only: it never ships (below)


def test_shipped_static_files_stay_clean():
    """The shell's own files: no vendor words, no external URL, no markup built from strings, the mockup's sample
    content (Larder) nowhere."""
    shell = [STATIC / n for n in ("index.html", "app.css", "core.js", "icons.js")]
    for f in shell:
        text = OWN_HOME.sub("", f.read_text(encoding="utf-8"))
        assert not VENDOR.search(text), (f.name, VENDOR.search(text).group(0))
        urls = [u for u in re.findall(r"https?://[^\s'\")]+", text) if "www.w3.org" not in u]
        assert urls == [], (f.name, urls)
    for n in ("core.js", "icons.js"):
        text = (STATIC / n).read_text(encoding="utf-8")
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(", text), n


def test_a_canvas_that_left_the_page_never_writes_the_bar(page, proc, app_ws):
    """0.2.2: the canvas's late answers (its comment list, a refresh) after its frame is gone left the doc page's bar
    showing that document again over a bar set since (test_docbar_and_doc_menu_api failed that way under load)."""
    page.route("**/api/events", lambda r: r.fulfill(status=204, body=""))
    open_app(page, proc, f"/docs/{app_ws.docs_by_state['draft-ready']}")
    page.wait_for_function("() => { const w = document.querySelector('iframe.cv')?.contentWindow;"
                           " return !!(w && w.__DK_HOST__ && w.document.querySelector('.card')); }")
    page.wait_for_function("() => DK.docRefreshes() === 0")
    page.evaluate("""() => { const f = document.querySelector('iframe.cv'); window.__cv = f.contentWindow.DKCanvas;
      window.__writes = 0; const set = DK.docbar.set;
      DK.docbar.set = function () { window.__writes++; return set.apply(this, arguments); };
      f.remove(); DK.docbar.set({title: 'Mine'}); window.__writes = 0; }""")
    # the gone canvas reloads its data and its comments: both answers land, and the bar stays as set
    page.evaluate("() => window.__cv.refresh()")
    assert page.evaluate("() => window.__writes") == 0
    assert page.inner_text("#c-title") == "Mine"


def test_disabled_button_style(app):
    """Task 48e: a disabled .btn (disabled or aria-disabled) reads as disabled in both themes: a different look from the
    enabled one, the not-allowed cursor, and no hover change."""
    app.evaluate("""() => { const m = document.querySelector('#main');
      for (const [id, cls, how] of [['on', 'btn', ''], ['off', 'btn', 'disabled'], ['aoff', 'btn', 'aria'], ['pon', 'btn pri', ''], ['poff', 'btn pri', 'aria']]) {
        const b = DK.el('button', cls, id); b.id = 't-' + id; b.type = 'button';
        if (how === 'disabled') b.disabled = true; if (how === 'aria') b.setAttribute('aria-disabled', 'true'); m.prepend(b); } }""")
    props = ["background-color", "color", "border-top-color", "opacity", "cursor"]
    for theme in ("light", "dark"):
        app.evaluate("(t) => { document.documentElement.dataset.theme = t; }", theme)
        on, off, aoff, pon, poff = (styles(app, f"#t-{n}", props) for n in ("on", "off", "aoff", "pon", "poff"))
        for d, e in ((off, on), (aoff, on), (poff, pon)):
            assert d["cursor"] == "not-allowed" and e["cursor"] == "pointer", theme
            assert (d["background-color"], d["color"]) != (e["background-color"], e["color"]), (theme, d, e)
            assert float(d["opacity"]) < 1
        assert off == aoff and poff["background-color"] == off["background-color"], theme      # one disabled look
        app.hover("#t-aoff")
        assert styles(app, "#t-aoff", props) == aoff, theme                     # no hover change
        app.mouse.move(0, 0)
