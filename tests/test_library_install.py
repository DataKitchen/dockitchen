"""The Library's "Get the DocKitchen app" section (0.2.2): most people who open the shared Library have nothing
installed, so the page names the three ways to work (the browser, the app, Claude Code) as equals and says how to
install. The install line names the version of the package that built the page; the section is static text and asks
for nothing."""
import re

import dockitchen
from dockitchen import library

INSTALL = f"uv tool install --force git+https://github.com/DataKitchen/dockitchen@v{dockitchen.__version__}"


def test_install_line_uses_the_app_instructions_repo():
    """get_app's install line names the same repo as the app's Instructions page, which itself carries no install
    line: it covers only the web app and the MCP (Task 49)."""
    from dockitchen import get_app
    js = (library.HERE / "app" / "static" / "pages" / "instructions.js").read_text()
    assert f"var REPO = '{get_app.REPO}';" in js
    assert "uv tool install" not in js
    assert get_app.install_line("1.2.3") == f"uv tool install --force git+{get_app.REPO}@v1.2.3"
    assert get_app.install_line(dockitchen.__version__) == INSTALL


def _built(tmp_workspace) -> str:
    tmp_workspace()
    library.build()
    return (library.OUT / "index.html").read_text()


def _section(page: str) -> str:
    return page.split('<details class="getapp" id="getapp">', 1)[1].split("</details>", 1)[0]


def test_built_library_has_the_install_section(tmp_workspace):
    page = _built(tmp_workspace)
    sec = _section(page)
    assert '<summary><span class="ga-sum"><b>Get the DocKitchen app</b>' in sec
    assert '<span class="ga-toggle" aria-hidden="true"></span></summary>' in sec      # Show / Hide, from CSS
    assert re.findall(r"<h3>([^<]*)</h3>", sec) == ["The web Library", "The installed app", "Claude Code"]
    for s in ("Three ways to work", "Set up:</b> nothing", "/dockitchen:new", "/dockitchen:review", "/dockitchen:open",
              "your team's workspace repository", "gh auth setup-git", "dockitchen --version",
              "claude plugin marketplace add DataKitchen/dockitchen", "claude plugin install dockitchen@dockitchen",
              "<pre>dockitchen serve --config ~/.config/dockitchen/serve/default.yaml --single-user</pre>", "dockitchen audit --json &gt; a.json",
              "dockitchen trust approve --from-audit a.json", "Run it",
              "It shows each item and asks before approving."):
        assert s in sec, s


def test_install_line_is_this_package_version(tmp_workspace):
    page = _built(tmp_workspace)
    line = re.search(r'<pre id="ga-install-line">([^<]*)</pre>', page).group(1)
    assert line == INSTALL
    assert "<!--DOCKITCHEN_" not in page


def test_section_names_no_company_or_person(tmp_workspace):
    sec = _section(_built(tmp_workspace))
    rest = sec.replace("github.com/DataKitchen/dockitchen", "").replace("DataKitchen/dockitchen", "")
    for word in ("DataKitchen", "Chris", "Gil", "Eric", "Slack", "Mac server"):
        assert word not in rest, word


def test_section_makes_no_requests(tmp_workspace):
    page = _built(tmp_workspace)
    sec = _section(page)
    for s in ("src=", "href=", "url(", "<script", "<link", "<img", "@import", "<iframe"):
        assert s not in sec, s
    # the page as a whole still asks for its web fonts only
    css = page.split("<style>", 1)[1].split("</style>", 1)[0]
    assert "url(" not in css
    asked = set(re.findall(r'<(?:link|script|img)\b[^>]*\b(?:href|src)="(https?://[^"]+)"', page))
    assert {re.match(r"https?://[^/]+", u).group(0) for u in asked} == {"https://fonts.googleapis.com"}
