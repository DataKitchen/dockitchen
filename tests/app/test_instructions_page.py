"""The Instructions page (0.2.1): a guide in topics with a topic list (a Topic select on phones) that marks the
section on screen, `#<topic>` deep links, two accessible diagrams, and the workspace's own instructions last.
The text's commands and button names are checked against the docs, the CLI and the app's code (no browser needed)."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from dockitchen.workspace import FILE

from .browser import open_app
from .compare import SHOTS, set_viewport
from .test_settings_page import HOSTILE, make_ws, own_server

ROOT = Path(__file__).resolve().parents[2]
JS = ROOT / "src" / "dockitchen" / "app" / "static" / "pages" / "instructions.js"
# Task 49: the guide is for a team server; the Install and Start the app topics (the local CLI) went, Sign in came
TOPICS = ["new", "sign-in", "first-document", "review", "publish", "code-approval", "security", "claude-code",
          "mcp", "how-it-fits", "help", "about"]
NAV = ["New to DocKitchen", "Sign in", "A first document", "Review and change", "Publish",
       "Code approval", "Security and privacy", "Use it from Claude Code", "MCP tools", "How it fits together", "Help",
       "About DocKitchen"]

CURRENT = "() => { const a = document.querySelector('.itoc a[aria-current]'); return a && a.dataset.topic; }"
IS_CURRENT = "(t) => { const a = document.querySelector('.itoc a[aria-current]'); return !!a && a.dataset.topic === t; }"
NO_OVERFLOW = "() => document.documentElement.scrollWidth <= window.innerWidth && document.body.scrollWidth <= window.innerWidth"


def guide(page, proc, path="/instructions"):
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    open_app(page, proc, path)
    page.wait_for_selector(".iguide section#about")
    return errors


def section_top(page, topic: str) -> float:
    return page.evaluate("(id) => document.getElementById(id).getBoundingClientRect().top", topic)


# ---------- the page ----------

def test_every_topic_has_a_nav_entry_and_a_section(page, proc):
    errors = guide(page, proc)
    assert page.locator("#main h1").inner_text() == "Instructions"
    assert page.evaluate("() => [...document.querySelectorAll('.iguide > section')].map((s) => s.id)") == TOPICS
    links = page.locator(".itoc a")
    assert links.all_inner_texts() == NAV
    assert links.evaluate_all("(a) => a.map((x) => x.getAttribute('href'))") == ["#" + t for t in TOPICS]
    assert page.evaluate("() => [...document.querySelectorAll('#itopic-select option')].map((o) => o.value)") == TOPICS
    assert page.locator(".iguide > section > h2").all_inner_texts()[0] == "New to DocKitchen"
    assert page.evaluate(CURRENT) == "new"
    # the comparison table names the two ways in
    assert page.locator("table.cmp thead th").all_inner_texts()[1:] == ["The web app", "Claude Code"]
    assert errors == []


def test_mcp_snippets_name_this_server(page, proc):
    """Task 49: the MCP address on the page is the server's own (its origin), never a typed-in localhost."""
    guide(page, proc)
    origin = page.evaluate("() => location.origin")
    cli = page.locator("#claude-code code").all_inner_texts()
    assert f"claude mcp add --transport http dockitchen {origin}/mcp" in cli
    assert f"--config server_url={origin}" in page.locator("#claude-code pre.cmd code").first.inner_text()
    assert f'"args": ["-y", "mcp-remote", "{origin}/mcp"]' in page.locator("#mcp pre.cmd code").inner_text()


def test_hash_opens_its_section_also_after_reload(page, proc):
    errors = guide(page, proc, "/instructions#publish")
    page.wait_for_function(IS_CURRENT, arg="publish")
    assert 0 <= section_top(page, "publish") <= 80
    page.evaluate("() => window.scrollTo(0, 0)")
    page.reload()
    page.wait_for_selector(".iguide section#help")
    page.wait_for_function("() => { const t = document.getElementById('publish').getBoundingClientRect().top; return t >= 0 && t <= 80; }")
    assert page.evaluate(CURRENT) == "publish"
    assert errors == []


def test_topic_list_moves_marks_and_works_with_the_keyboard(page, proc):
    guide(page, proc)
    page.click(".itoc a[href='#code-approval']")
    page.wait_for_function("() => location.hash === '#code-approval'")
    assert page.evaluate("() => location.pathname") == "/instructions"          # the router never saw the click
    assert page.evaluate(CURRENT) == "code-approval"
    assert 0 <= section_top(page, "code-approval") <= 80
    assert page.evaluate("() => document.activeElement.id") == "code-approval-h"
    # keyboard: focus a topic link and press Enter
    page.focus(".itoc a[href='#sign-in']")
    page.keyboard.press("Enter")
    page.wait_for_function("() => location.hash === '#sign-in'")
    assert page.evaluate(CURRENT) == "sign-in"
    assert 0 <= section_top(page, "sign-in") <= 80
    # an in-text link to another topic moves the same way; a link to another page goes through the router
    page.click("#help dd a[href='#code-approval']")
    page.wait_for_function("() => location.hash === '#code-approval'")
    page.click("#first-document a[href='/templates']")
    page.wait_for_function("() => document.documentElement.dataset.dkReady === 'templates'")


def test_marking_follows_the_scroll(page, proc):
    guide(page, proc)
    for topic in ("review", "claude-code", "sign-in"):
        page.evaluate("(id) => window.scrollTo(0, window.scrollY + document.getElementById(id).getBoundingClientRect().top - 60)", topic)
        page.mouse.wheel(0, 1)                                                     # the reader scrolls
        page.wait_for_function(IS_CURRENT, arg=topic)
    page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_function("() => document.querySelector('.itoc a[aria-current]').dataset.topic === 'about'")
    page.evaluate("() => window.scrollTo(0, 0)")
    page.wait_for_function("() => document.querySelector('.itoc a[aria-current]').dataset.topic === 'new'")
    assert page.locator(".itoc a[aria-current]").count() == 1


def test_phone_has_a_topic_select(page, proc):
    set_viewport(page, 390)
    guide(page, proc)
    assert not page.locator(".itoc").is_visible()
    sel = page.locator("#itopic-select")
    assert sel.is_visible() and page.locator("label.itopic").inner_text().startswith("Topic")
    sel.select_option("how-it-fits")
    page.wait_for_function("() => location.hash === '#how-it-fits'")
    top = section_top(page, "how-it-fits")
    bar = page.evaluate("() => document.querySelector('label.itopic').getBoundingClientRect().bottom")
    assert bar - 1 <= top <= bar + 40, (top, bar)                                  # just under the sticky Topic bar
    page.evaluate("() => window.scrollTo(0, window.scrollY + document.getElementById('publish').getBoundingClientRect().top - 120)")
    page.mouse.wheel(0, 1)
    page.wait_for_function("() => document.getElementById('itopic-select').value === 'publish'")
    assert page.evaluate(NO_OVERFLOW)


def test_diagrams_have_accessible_names_and_text(page, proc):
    guide(page, proc)
    figs = page.evaluate("""() => [...document.querySelectorAll('#how-it-fits [role=img]')].map((g) => ({
        name: g.getAttribute('aria-label'), text: (document.getElementById(g.getAttribute('aria-describedby')) || {}).textContent || '',
        svgHidden: [...g.querySelectorAll('svg')].every((s) => s.getAttribute('aria-hidden') === 'true') }))""")
    assert [f["name"] for f in figs] == ["Diagram: the big picture", "Diagram: who does what"]
    for f in figs:
        assert len(f["text"]) > 80 and f["svgHidden"], f
    snap = page.locator("#dgm-big").aria_snapshot()
    assert "Diagram: the big picture" in snap


@pytest.mark.parametrize("width", [390, 1440])
def test_push_and_pull_points_at_git(page, proc, width):
    set_viewport(page, width)
    guide(page, proc)
    got = page.evaluate("""() => { const g = document.querySelector('#dgm-who .node.hub').getBoundingClientRect();
        const a = document.querySelector('#dgm-who .arr.aside svg').getBoundingClientRect();
        const l = document.querySelector('#dgm-who .arr.aside small').getBoundingClientRect();
        const d = document.querySelector('#dgm-who').getBoundingClientRect();
        return [a.left + a.width / 2 - (g.left + g.width / 2), l.right <= d.right, l.left >= a.right]; }""")
    assert abs(got[0]) <= 1 and got[1] and got[2], got


@pytest.mark.parametrize("width", [390, 960, 1440])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_no_overflow_and_both_themes(page, proc, width, theme):
    set_viewport(page, width)
    errors = guide(page, proc)
    page.evaluate("(t) => DK.theme.set(t)", theme)
    assert page.evaluate(NO_OVERFLOW), f"the page scrolls sideways at {width}"
    over = page.evaluate("""() => [...document.querySelectorAll('.iguide *')].filter((e) => {
        if (e.closest('pre.cmd')) return false;            // a long command scrolls inside its own box
        const r = e.getBoundingClientRect(); return r.width > 0 && r.right > window.innerWidth + 1; }).map((e) => e.tagName + '.' + e.className)""")
    assert over == []
    bg = page.evaluate("() => getComputedStyle(document.querySelector('.dgm .node')).backgroundColor")
    assert bg == ("rgb(255, 255, 255)" if theme == "light" else "rgb(24, 31, 27)")     # --surface in each theme
    hub = page.evaluate("() => getComputedStyle(document.querySelector('.dgm .node.hub')).borderTopColor")
    assert hub == ("rgb(19, 119, 66)" if theme == "light" else "rgb(76, 191, 127)")    # --accent
    SHOTS.mkdir(exist_ok=True)
    page.screenshot(path=str(SHOTS / f"instructions-guide-{width}-{theme}.png"), full_page=True)
    assert errors == []


def test_redraw_keeps_the_place(page, proc):
    """A live re-draw (the `settings` event) keeps the reader where they were."""
    guide(page, proc)
    page.evaluate("() => window.scrollTo(0, window.scrollY + document.getElementById('review').getBoundingClientRect().top - 60)")
    page.mouse.wheel(0, 1)
    page.wait_for_function("() => document.querySelector('.itoc a[aria-current]').dataset.topic === 'review'")
    y = page.evaluate("() => window.scrollY")
    page.evaluate("() => { window.__first = document.querySelector('#main').firstElementChild; DK.emit('settings', {}); }")
    page.wait_for_function("() => document.querySelector('#main').firstElementChild !== window.__first")
    page.wait_for_function("(y) => Math.abs(window.scrollY - y) <= 2", arg=y)
    page.wait_for_function("() => document.querySelector('.itoc a[aria-current]').dataset.topic === 'review'")


# ---------- the workspace's own instructions ----------

@pytest.fixture
def own(_chromium, tmp_path):
    fx = make_ws(tmp_path)
    p = own_server(fx)
    yield fx, p
    p.stop()


def test_workspace_section_is_last_and_text_only(page, own):
    fx, proc = own
    (fx.root / "ws.html").write_text(f"<!--tab: House rules-->\n<h2>Our rules</h2><p>Keep it short. {HOSTILE}</p>"
                                     "<ul><li>One</li></ul>")
    data = yaml.safe_load((fx.root / FILE).read_text())
    data["instructions"] = "ws.html"
    (fx.root / FILE).write_text(yaml.safe_dump(data))
    guide(page, proc, "/instructions#workspace")
    # The test writes the workspace file just before loading the page, so the file watcher can redraw the page once
    # more after it loads (the redraw adds the workspace section a moment later): check the whole page at one moment.
    page.wait_for_selector(".iguide section#workspace h2.ws-instr")
    seen = """() => {
      const all = (sel) => [...document.querySelectorAll(sel)].map((e) => e.textContent);
      return JSON.stringify({toc: all('.itoc a'), ids: [...document.querySelectorAll('.iguide > section')].map((s) => s.id),
                             h3: all('section#workspace h3'), p: all('section#workspace p'), li: all('section#workspace li')});
    }"""
    want = {"toc": NAV + ["In this workspace"], "ids": TOPICS + ["workspace"], "h3": ["Our rules"],
            "p": ["Keep it short."], "li": ["One"]}                 # the server keeps the text, drops tags
    try:
        page.wait_for_function(f"(want) => ({seen})() === JSON.stringify(want)", arg=want, timeout=15000)
    except Exception:
        assert json.loads(page.evaluate(seen)) == want
        raise
    assert page.evaluate("() => window.__pwned === undefined && document.querySelectorAll('#main img, #main script').length === 0")
    page.wait_for_function("() => document.querySelector('.itoc a[aria-current]').dataset.topic === 'workspace'")


def test_without_workspace_text(page, own):
    fx, proc = own
    guide(page, proc)
    page.wait_for_timeout(200)
    assert page.locator(".ws-instr, section#workspace").count() == 0
    assert page.locator(".itoc a").all_inner_texts() == NAV


# ---------- the text matches the docs, the CLI and the app (no browser) ----------

def _text() -> str:
    """The page's code without its comments and without rich()'s pattern (it holds backticks of its own)."""
    code = re.sub(r"/\*.*?\*/", "", JS.read_text(encoding="utf-8"), flags=re.S)
    return "\n".join(ln for ln in code.splitlines() if "var re =" not in ln)


def _codes() -> list[str]:
    """Every `code` span and every line of a PRE([...]) block in the page."""
    text = _text()
    spans = re.findall(r"`([^`]+)`", text)
    for block in re.findall(r"PRE\(\[(.*?)\]", text, re.S):
        spans += re.findall(r"'([^']*)'", block)
    return spans


def _docs() -> str:
    # Task 49: the command-line half of the old app and AI-tools pages moved to run-without-a-server.md
    parts = [ROOT / "docs" / "reference" / "commands.md", ROOT / "docs" / "how-to" / "use-the-app.md",
             ROOT / "docs" / "how-to" / "use-it-from-ai-tools.md", ROOT / "docs" / "how-to" / "run-without-a-server.md",
             ROOT / "skills" / "dockitchen" / "SKILL.md"]
    return "\n".join(p.read_text(encoding="utf-8") for p in parts)


def test_page_commands_are_the_documented_ones():
    """Task 49: the page shows only the server's web app and Claude Code through MCP: the plugin commands, and no
    `dockitchen` command, local install, single-user server or localhost address."""
    docs = _docs()
    text = _text()
    for local in ("uv tool install", "--single-user", "127.0.0.1", "localhost", "dockitchen doctor", "dockitchen trust",
                  "dockitchen serve", "claude.ai", "`runs:"):
        assert local not in text, local
    plugin = [c for c in _codes() if c.startswith("claude plugin")]
    assert plugin == ["claude plugin marketplace add DataKitchen/dockitchen",
                      "claude plugin install dockitchen@dockitchen --config server_url=",
                      "claude plugin marketplace update dockitchen", "claude plugin update dockitchen@dockitchen"]
    for c in plugin:
        assert c in docs, c
    commands = [c for c in _codes() if c.startswith("dockitchen ")]
    assert commands == ["dockitchen test"], commands             # where templates are checked, in the content repo
    assert "`dockitchen test`" in (ROOT / "docs" / "how-to" / "use-the-app.md").read_text()
    slash = [c for c in _codes() if c.startswith("/dockitchen:")]
    assert [c.split()[0] for c in slash] == ["/dockitchen:new", "/dockitchen:review", "/dockitchen:open"]
    for c in slash:
        name = c.split()[0].split(":")[1]
        hint = re.search(r'argument-hint: "(.*)"', (ROOT / "commands" / f"{name}.md").read_text()).group(1)
        assert c.startswith(f"/dockitchen:{name} {hint}"), (c, hint)
    assert "dockitchen app" not in text


# text a reader never sees: accessible names, tooltips, screen-reader-only elements
HIDDEN = [r"setAttribute\(\s*'aria-label'\s*,[^;]*", r"aria-label=\"[^\"]*\"", r"\.title\s*=[^;]*", r"title=\"[^\"]*\"",
          r"el\(\s*'[a-z0-9]+'\s*,\s*'sr'\s*,\s*'[^']*'\s*\)"]


def visible_code(text: str) -> str:
    text = re.sub(r"/\*.*?\*/|<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"(?m)(^|\s)//[^\n]*", r"\1", text)
    for pat in HIDDEN:
        text = re.sub(pat, "", text)
    return text


def _app_code() -> str:
    files = list((ROOT / "src" / "dockitchen" / "app" / "static").rglob("*.js")) + [ROOT / "src" / "dockitchen" / "flow_canvas.html"]
    return visible_code("\n".join(p.read_text(encoding="utf-8") for p in files if p.name != "instructions.js"))


def test_visible_code_drops_what_only_a_screen_reader_gets():
    code = _app_code()
    for hidden in ("Where to publish", "LinkedIn preview", "Actions for "):
        assert hidden not in code, hidden
    for shown in ("Comment", "Run it", "Notes (optional)", "Pick this version"):
        assert shown in code, shown


def test_page_buttons_are_the_apps():
    """Every **bold** name in the text is a label the app or its canvas shows on screen (N stands for a number)."""
    code = _app_code()
    words = {"Never approve code you do not recognise.", "With the plugin", "Without the plugin:", "Claude Code:",
             "Claude Desktop:", "With Google", "With a password"}
    for label in sorted(set(re.findall(r"\*\*([^*]+)\*\*", _text())) - words):
        if "(N " in label:
            stem = label.split("(N ")[0] + "("
            assert stem in code, label
        else:
            assert label in code, label


def test_first_document_is_the_new_page():
    """A first document follows /new (Task 48b) and the three views with Redraft (Task 48c), not the old form."""
    text = _text()
    for said in ("Press **New document** at the top right of [Documents](/documents).", "**Template** is required.",
                 "**Think** and **Examples** are optional.", "**Include reviewers when I draft it**",
                 "**Save notes, draft later**", "H3('Notes, Canvas and Read')", "**Edit notes**",
                 "**Redraft from these notes**", "**Switch**"):
        assert said in text, said
    for gone in ("**Start document**", "Save brief only", "**Start a document**"):
        assert gone not in text, gone


def test_review_wording_is_the_docs():
    """The auto-meta-off sentence is the docs' own."""
    doc = (ROOT / "docs" / "how-to" / "use-the-app.md").read_text(encoding="utf-8")
    want = ("When the template's `review.meta.auto` is `false` (or the document's `auto_meta`), **Review this draft** "
            "still runs the meta-reviewer after the reviewers, so its picks start switched on; only applying them waits "
            "for Rebuild.")
    assert want in " ".join(doc.split())
    assert want.replace("for Rebuild.", "for **Rebuild**.").replace("'", "\\'") in _text()
    # with the meta-reviewer applying on its own (the default) a review makes the new version itself
    assert "picks the points worth applying and makes a new version from them" in _text()


def test_mcp_topic_lists_every_tool():
    """The MCP topic names each tool the server serves, once, and no tool it does not serve."""
    from dockitchen.mcp_tools import TOOLS
    text = _text()
    start = text.index("{ id: 'mcp'")
    topic = text[start:text.index("{ id: 'how-it-fits'", start)]
    rows = re.findall(r"\['`([a-z_]+)`',", topic)
    assert sorted(rows) == sorted(TOOLS), set(rows) ^ set(TOOLS)
    assert len(rows) == len(set(rows))
    # Task 49: the address is this server's own (MCP_URL, from location.origin), as in the docs' example server
    assert "var MCP_URL = location.origin + '/mcp';" in text
    assert "`claude mcp add --transport http dockitchen ' + MCP_URL + '`" in text
    assert "claude mcp add --transport http dockitchen https://dockitchen.example.com/mcp" in _docs()
    assert "--transport stdio" not in topic and "127.0.0.1" not in text


def test_security_topic_matches_security_md():
    """Each security statement on the page is one SECURITY.md makes (and its tests keep true)."""
    sec = " ".join((ROOT / "SECURITY.md").read_text(encoding="utf-8").split())
    text = _text()
    topic = text[text.index("{ id: 'security'"):text.index("{ id: 'claude-code'")]
    for page_says, file_says in [
        ("No telemetry", "It sends no telemetry: no usage data, no crash reports, no update check."),
        ("your model provider, your git remotes, the org pack", "the model's provider, your git remotes, the org pack's repo, your destinations and your `notify:` URLs. `dockitchen audit` lists each one."),
        ("the workspace, its cache, your config folder, a server\\'s state folder, the temp folder and the keychain", "the workspace folder and the folders its workspace file names, the cache, the user config folder, a server's state folder, the temp folder and the keychain."),
        ("read from the environment, then the OS keychain", "Keys are read from the environment, then the OS keychain."),
        ("never written to a workspace, a template or a document", "They are not written to a workspace, a template or a document"),
        ("Steps never get a model key.", "Backend keys are not passed to steps"),
        ("behind a reverse proxy its admin names", "sits behind a reverse proxy you name (`trusted_proxies`)"),
        ("Every page needs you signed in to this server", "Each page and API call needs a session made by signing in to this server"),
        ("Model output never runs", "Model output never runs: no text a model writes becomes a command"),
        ("There is no sandbox", "DocKitchen does not claim a sandbox"),
        ("a container that sees only the workspace", "run it in a container that sees only the workspace."),
        ("Report a vulnerability", 'choose "Report a vulnerability", or email dockitchen@datakitchen.io. Please do not open a public issue'),
    ]:
        assert page_says in topic, page_says
        assert file_says in sec, file_says


def test_generic_text():
    text = _text()
    assert "DataKitchen" not in text.replace("DataKitchen/dockitchen", "")
    assert "innerHTML" not in text


# ---------- About DocKitchen (Task 48f) ----------

REPO = "https://github.com/DataKitchen/dockitchen"


def test_instructions_about_topic(page, proc):
    """The topic carries the tagline, the running version (from /api/version), the repo link and the install link,
    and its architecture diagram has a name and words."""
    import dockitchen
    errors = guide(page, proc, "/instructions#about")
    page.wait_for_function(IS_CURRENT, arg="about")
    sec = page.locator("section#about")
    assert sec.locator("h2").inner_text() == "About DocKitchen"
    assert sec.locator("p").first.inner_text() == "Repeatable content, made by your team with AI."
    page.wait_for_function("(v) => document.querySelector('#about .about-ver').textContent === v", arg=dockitchen.__version__)
    ref = "main" if ".dev" in dockitchen.__version__ else f"v{dockitchen.__version__}"     # Task 20: this release's tag
    hrefs = sec.locator("a").evaluate_all("(a) => a.map((x) => x.getAttribute('href'))")
    for want in (REPO, f"{REPO}/blob/{ref}/docs/server/install.md", f"{REPO}/tree/{ref}/docs", f"{REPO}/blob/{ref}/CHANGELOG.md",
                 f"{REPO}/blob/{ref}/LICENSE", f"{REPO}/blob/{ref}/THIRD_PARTY_NOTICES.md"):
        assert want in hrefs, want
    assert sec.locator("a[target=_blank][rel='noopener noreferrer']").count() == len(hrefs)
    g = page.locator("#dgm-arch")
    assert g.get_attribute("role") == "img" and g.get_attribute("aria-label") == "Diagram: how DocKitchen is built"
    assert len(page.locator("#dgm-arch-text").inner_text()) > 200
    names = sec.locator(".dgm .node b").all_inner_texts()
    for part in ("The DocKitchen server", "Embedded PostgreSQL", "The content git repo", "A model backend"):
        assert part in names, part
    assert errors == []


@pytest.mark.parametrize("width,theme", [(1440, "dark"), (1440, "light"), (390, "light")])
def test_about_topic_fits_and_shots(page, proc, width, theme):
    set_viewport(page, width)
    guide(page, proc, "/instructions#about")
    page.evaluate("(t) => DK.theme.set(t)", theme)
    page.wait_for_function(IS_CURRENT, arg="about")
    assert page.evaluate(NO_OVERFLOW)
    over = page.evaluate("""() => [...document.querySelectorAll('#about *')].filter((e) => {
        const r = e.getBoundingClientRect(); return r.width > 0 && r.right > window.innerWidth + 1; }).length""")
    assert over == 0
    SHOTS.mkdir(exist_ok=True)
    page.locator("section#about").screenshot(path=str(SHOTS / f"instructions-about-{width}-{theme}.png"))


def _pyproject() -> dict:
    import tomllib
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def _dep_name(spec: str) -> str:
    return re.split(r"[<>=~!\[; ]", spec, maxsplit=1)[0].lower().replace("_", "-")


def test_about_libraries_are_pyprojects():
    """Every package the Libraries table names is a dependency in pyproject (direct or an extra), each once, and every
    direct dependency and every extra appears."""
    text = _text()
    libs = text[text.index("var LIBS = ["):text.index("];", text.index("var LIBS = ["))]
    listed = [n.lower() for row in re.findall(r"\['[^']+', '([^']+)'", libs) for n in re.findall(r"`([^`]+)`", row)]
    project = _pyproject()
    direct = {_dep_name(d) for d in project["dependencies"]}
    extras = {_dep_name(d) for deps in project["optional-dependencies"].values() for d in deps}
    assert len(listed) == len(set(listed)), listed
    assert set(listed) == direct | extras, set(listed) ^ (direct | extras)
    assert "table('libs', 'The libraries DocKitchen uses', ['Area', 'Packages', 'What for'], LIBS)" in text


def test_about_tagline_is_pyprojects():
    """The tagline is pyproject's description, as on the Welcome screen."""
    desc = _pyproject()["description"]
    assert desc.startswith("DocKitchen: ")
    tag = desc.removeprefix("DocKitchen: ")
    assert f"var TAGLINE = '{tag}';" in _text()
    assert f"'{tag}'" in (ROOT / "src" / "dockitchen" / "app" / "static" / "pages" / "welcome.js").read_text()
    assert "requires-python" in (ROOT / "pyproject.toml").read_text() and _pyproject()["requires-python"] == ">=3.11"
    assert "Python 3.11 or newer" in _text()


# ---------- About: the publish arrow and the GitHub links (0.5.3 Task 20) ----------

@pytest.mark.parametrize("width", [390, 1440])
def test_publish_arrow_centred_under_its_box(page, proc, width):
    set_viewport(page, width)
    guide(page, proc, "/instructions#about")
    got = page.evaluate("""() => {
        const r = (e) => e.getBoundingClientRect();
        const g = document.querySelector('#dgm-arch');
        const src = [...g.querySelectorAll('.node')].find((n) => n.querySelector('b').textContent === 'The content git repo');
        const dst = [...g.querySelectorAll('.node')].find((n) => n.querySelector('b').textContent === 'Destinations');
        const a = g.querySelector('.arr.down svg');
        const l = g.querySelector('.arr.down small');
        return {ax: r(a).left + r(a).width / 2, sx: r(src).left + r(src).width / 2, atop: r(a).top, abot: r(a).bottom,
                sbot: r(src).bottom, dtop: r(dst).top, lleft: r(l).left, aright: r(a).right, lright: r(l).right, gright: r(g).right}; }""")
    assert abs(got["ax"] - got["sx"]) <= 8, got
    assert got["atop"] >= got["sbot"] - 1 and got["abot"] <= got["dtop"] + 1, got
    assert got["lleft"] >= got["aright"] and got["lright"] <= got["gright"], got


def test_about_links_use_release_tag(page, proc):
    import dockitchen
    guide(page, proc, "/instructions#about")
    version = dockitchen.__version__
    tag = "main" if ".dev" in version else f"v{version}"
    page.wait_for_function("(v) => document.querySelector('#about .about-ver').textContent === v", arg=version)
    hrefs = page.locator("section#about a").evaluate_all("(a) => a.map((x) => x.getAttribute('href'))")
    docs = [h for h in hrefs if re.search(r"/(blob|tree)/", h)]
    assert docs
    for h in docs:
        assert re.match(rf"{re.escape(REPO)}/(blob|tree)/{re.escape(tag)}/", h), h
    assert f"{REPO}/issues" in hrefs
    assert any(a == "Report a problem: open an issue." for a in page.locator("section#about li").all_inner_texts())


def test_about_has_no_private_repo_text(page, proc):
    guide(page, proc, "/instructions#about")
    text = page.locator("section#about").inner_text().lower()
    assert "private" not in text and "need access" not in text and "needs access" not in text
