"""0.7 review (decision B everywhere): a `publishers:` map entry named like a built-in destination is ignored at every
site that reads the map, not only get_publisher. publishers.map_entry is the one helper they all use."""
import pytest

from dockitchen import live_gate, publish_queue, publishers, sitepush, trust, unpublish, workspace
from dockitchen.plugins import registry

CLASHING = ("DRAFTS = True\n\n\ndef {name}(doc, settings):\n    raise AssertionError('never used')\n\n\n"
            "def unpublish(doc, settings, record):\n    raise AssertionError('never used')\n")


@pytest.fixture
def clash(tmp_workspace, monkeypatch):
    """A workspace whose publishers: map has `file`, `local-site` and `website` (built-ins) and `mine` (its own)."""
    monkeypatch.delenv(trust.ENV, raising=False)
    names = ("file", "local-site", "website", "mine")
    root = tmp_workspace(publishers={n: f"pubs/{n}.py" for n in names})
    (root / "pubs").mkdir()
    for n in names:
        (root / "pubs" / f"{n}.py").write_text(CLASHING.format(name=n.replace("-", "_")))
    workspace._load.cache_clear()
    registry._reset()
    yield root
    workspace._load.cache_clear()
    registry._reset()


def test_map_entry_skips_a_builtin_name(clash):
    assert publishers.map_entry("file") is None and publishers.map_entry("website") is None
    assert publishers.map_entry("mine") == clash / "pubs" / "mine.py"
    assert publishers.map_entry("nothing") is None


def test_writes_site(clash):
    assert sitepush.writes_site("mine") is True
    assert sitepush.writes_site("website") is False


def test_can_draft(clash):
    assert live_gate.can_draft("mine") is True
    assert live_gate.can_draft("file") is False             # the built-in file holds no draft, whatever pubs/file.py says


def test_live_page(clash, monkeypatch):
    builtin = registry.find("destination", "local-site").obj
    monkeypatch.setattr(type(builtin), "live_page", lambda self, doc, settings: "blog/x.html")
    assert live_gate.live_page("local-site", None, {}) == "blog/x.html"     # the built-in is asked, not skipped
    assert live_gate.live_page("mine", None, {}) is None


def test_capable(clash):
    assert unpublish.capable("mine", {}) is True
    assert unpublish.capable("file", {}) is False           # the built-in file cannot unpublish


def test_unapproved(clash):
    assert publish_queue._unapproved("mine", {}) != []
    assert publish_queue._unapproved("file", {}) == []      # the built-in runs no workspace code


def test_site_publishers(clash):
    from dockitchen.engine import cli
    assert cli._site_publishers() == {"website", "local-site", "mine"}      # pubs/file.py does not make file a site one


def test_a_clash_with_a_builtin_is_warned_once_at_load(tmp_workspace, capsys):
    """0.7 review: a publishers: or plugins: entry named like a built-in is named in a warning when the workspace
    loads, once, not only when something publishes or runs it."""
    root = tmp_workspace(publishers={"wordpress": "pubs/wordpress.py", "mine": "pubs/mine.py"},
                         plugins={"link-check": "lc/plugin.yaml", "own-step": "own/plugin.yaml"})
    for folder, name in (("lc", "link-check"), ("own", "own-step")):
        (root / folder).mkdir()
        (root / folder / "plugin.yaml").write_text(f"name: {name}\napi_version: 1\nkind: step\ncommand: [x]\n")
    workspace._load.cache_clear()
    workspace.settings()
    workspace.settings()
    err = capsys.readouterr().err
    assert err.count("publishers: wordpress") == 1 and err.count("plugins: link-check") == 1, err
    assert "mine" not in err and "own-step" not in err and "rename it" in err


def test_trusted_destination(clash):
    assert live_gate._trusted_destination("file") is not None      # the built-in, not pubs/file.py
    assert live_gate._trusted_destination("mine") is None           # workspace code
