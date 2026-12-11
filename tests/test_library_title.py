"""The Library page takes its title and heading from `library_title` (workspace, else org pack); the product default
is "DocKitchen Writing Library" (Chris, 2026-12-11)."""
import yaml

from dockitchen import library, workspace


def _page(tmp_workspace, **keys):
    tmp_workspace(**keys)
    return library.library_page()


def test_default_title(tmp_workspace):
    page = _page(tmp_workspace)
    assert "<title>DocKitchen Writing Library</title>" in page and "<h1>DocKitchen Writing Library</h1>" in page


def test_workspace_title_is_escaped(tmp_workspace):
    page = _page(tmp_workspace, library_title="Acme Writing Library & Co <b>")
    assert "<title>Acme Writing Library &amp; Co &lt;b&gt;</title>" in page
    assert "<h1>Acme Writing Library &amp; Co &lt;b&gt;</h1>" in page
    assert "DocKitchen Writing Library" not in page.split("</h1>")[0]


def test_setting_is_read(tmp_workspace):
    tmp_workspace(library_title="My Library")
    s = workspace.settings()
    assert s.library_title == "My Library" and s.as_json()["library_title"] == "My Library"
    assert "library_title" not in s.extra


def test_pack_title(tmp_workspace):
    # a pack inside the workspace (Task 10b): the workspace folder is where the pack lives
    root = tmp_workspace(org={"name": "acme", "path": "org/acme"})
    (root / "org" / "acme").mkdir(parents=True)
    (root / "org" / "acme" / "dockitchen.org.yaml").write_text(
        yaml.safe_dump({"name": "acme", "library_title": "Acme Pack Library"}))
    page = library.library_page()
    assert "<title>Acme Pack Library</title>" in page and "<h1>Acme Pack Library</h1>" in page


def test_workspace_beats_pack(tmp_workspace):
    root = tmp_workspace(org={"name": "acme", "path": "org/acme"}, library_title="Acme Writing Library")
    (root / "org" / "acme").mkdir(parents=True)
    (root / "org" / "acme" / "dockitchen.org.yaml").write_text(
        yaml.safe_dump({"name": "acme", "library_title": "Acme Pack Library"}))
    page = library.library_page()
    assert "<h1>Acme Writing Library</h1>" in page and "Pack Library" not in page
