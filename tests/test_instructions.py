"""The Instructions panel every canvas and the Library show (Chris, 2026-12-10): generic DocKitchen text from the
package, plus one extra tab from the workspace's `instructions:` fragment when it is set."""
import re

import pytest

import dockitchen
from dockitchen.library import HERE, page_html
from dockitchen.workspace import WorkspaceError

PAGES = ("flow_canvas.html", "library.html")
FRAGMENT = """<!--tab: Our team-->
<p>Ask Pat before publishing. <code>make docs</code></p>
"""


def _tabs(html: str) -> list[str]:
    return re.findall(r'<button type="button" role="tab"[^>]*>([^<]*)</button>', html.split('class="hw-tabs"', 1)[1]
                      .split("</div>", 1)[0])


def test_package_text_is_generic():
    text = (HERE / "instructions.html").read_text()
    for word in ("Writer", "Mac server", "Slack", "gitlab", "dkinternal", "claude.ai/artifact", "Pharma",
                 "website repo", "requirements.txt"):
        assert word not in text, word


@pytest.mark.parametrize("page", PAGES)
def test_without_a_fragment_only_the_generic_tabs(tmp_workspace, page):
    tmp_workspace()
    html = page_html(HERE / page)
    assert _tabs(html) == ["What DocKitchen does", "In the pages", "In Claude Code", "Set up"]
    assert 'id="hw-ws"' not in html and 'id="hw-t-ws"' not in html
    assert "<!--WORKSPACE" not in html and "<!--DOCKITCHEN_" not in html


@pytest.mark.parametrize("page", PAGES)
def test_install_line_names_this_version(tmp_workspace, page):
    tmp_workspace()
    html = page_html(HERE / page)
    assert f"uv tool install --force git+https://github.com/DataKitchen/dockitchen@v{dockitchen.__version__}" in html


def test_generic_text_covers_the_plugin_and_commands(tmp_workspace):
    tmp_workspace()
    html = page_html(HERE / "library.html")
    for s in ("claude plugin marketplace add DataKitchen/dockitchen", "claude plugin install dockitchen@dockitchen",
              "<pre>dockitchen serve --config ~/.config/dockitchen/serve/default.yaml --single-user</pre>",
              "/dockitchen:dockitchen", "/dockitchen:new", "/dockitchen:review", "/dockitchen:open", "dockitchen view",
              "gh auth setup-git", "your workspace's server", "pinned version"):
        assert s in html, s


@pytest.mark.parametrize("page", PAGES)
def test_fragment_is_an_extra_tab(tmp_workspace, page):
    root = tmp_workspace(instructions="team/panel.html")
    (root / "team").mkdir()
    (root / "team/panel.html").write_text(FRAGMENT)
    html = page_html(HERE / page)
    assert _tabs(html) == ["What DocKitchen does", "In the pages", "In Claude Code", "Set up", "Our team"]
    sec = html.split('id="hw-ws"', 1)[1].split("</section>", 1)[0]
    assert "Ask Pat before publishing. <code>make docs</code>" in sec
    assert 'role="tabpanel"' in html.split('id="hw-ws"', 1)[0][-200:] + sec[:200]


def test_fragment_without_a_label_gets_a_default(tmp_workspace):
    root = tmp_workspace(instructions="panel.html")
    (root / "panel.html").write_text("<p>Hello</p>")
    assert _tabs(page_html(HERE / "library.html"))[-1] == "This workspace"


def test_label_is_escaped(tmp_workspace):
    root = tmp_workspace(instructions="panel.html")
    (root / "panel.html").write_text("<!--tab: A & B-->\n<p>x</p>")
    assert "A &amp; B" in page_html(HERE / "library.html")


def test_missing_fragment_names_the_file(tmp_workspace):
    tmp_workspace(instructions="nope.html")
    with pytest.raises(WorkspaceError, match="nope.html"):
        page_html(HERE / "library.html")


def test_canvas_build_inserts_the_fragment(tmp_workspace, monkeypatch):
    """flow_canvas.build_canvas writes the page through page_html, so the canvas gets the tab too."""
    from dockitchen import flow_canvas
    root = tmp_workspace(docs="docs", instructions="panel.html")
    (root / "panel.html").write_text(FRAGMENT)
    (root / "docs/d/flow").mkdir(parents=True)
    monkeypatch.setattr(flow_canvas, "build", lambda doc: {"nodes": []})
    out = flow_canvas.build_canvas("d")
    assert _tabs((out / "index.html").read_text())[-1] == "Our team"


def test_three_places_carry_the_same_install_line(tmp_workspace):
    """The Library's "Get the DocKitchen app" section and the shared Instructions panel's Set up tab give one install
    line and one pair of plugin lines (2026-12-14). The app's Instructions page gives the same plugin lines and no
    install line: it covers only the web app and the MCP (Task 49)."""
    from dockitchen import get_app
    tmp_workspace()
    want = get_app.install_line(dockitchen.__version__)
    plugin = (f"claude plugin marketplace add {get_app.MARKETPLACE}\nclaude plugin install dockitchen@dockitchen")
    js = (HERE / "app" / "static" / "pages" / "instructions.js").read_text()
    assert f"var REPO = '{get_app.REPO}';" in js
    assert "uv tool install" not in js
    # The app's page knows its own address, so its install line also sets the plugin's server address (0.6 B6).
    assert (f"'claude plugin marketplace add {get_app.MARKETPLACE}', "
            "'claude plugin install dockitchen@dockitchen --config server_url=' + location.origin") in js
    page = page_html(HERE / "library.html")
    section = page.split('<details class="getapp"', 1)[1].split("</details>", 1)[0]
    setup = page.split('id="hw-setup"', 1)[1].split("</section>", 1)[0]
    for part in (section, setup):
        lines = [ln for pre in re.findall(r"<pre[^>]*>(.*?)</pre>", part, re.S) for ln in pre.splitlines()]
        assert [ln for ln in lines if ln.startswith("uv tool install")] == [want]
        assert plugin in part and "<pre>dockitchen serve --config ~/.config/dockitchen/serve/default.yaml --single-user</pre>" in part
