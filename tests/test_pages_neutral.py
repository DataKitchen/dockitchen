"""The pages name no organization (Step 2.2a Task 7): destination names and descriptions, house-rule labels, the kind
accent and the hero script path come from the workspace (or its org pack), never from the page's own text."""
import re
from pathlib import Path

import pytest

import dockitchen
from dockitchen import workspace
from dockitchen.engine import templates_lib as tl

SRC = Path(dockitchen.__file__).resolve().parent
PAGES = ("flow_canvas.html", "flow_canvas.py", "library.html", "library.py", "template_viewer.html")
SCAN = re.compile(r"datakitchen|dkinternal|pharma|testgen|dk_brand|nbrx|dk-blog|dk-answer|sites/main", re.I)


@pytest.fixture(autouse=True)
def _fresh_settings():
    workspace._load.cache_clear()
    yield
    workspace._load.cache_clear()


@pytest.mark.parametrize("name", PAGES)
def test_page_files_name_no_organization(name):
    lines = [f"{name}:{i}: {ln.strip()[:100]}" for i, ln in enumerate((SRC / name).read_text().splitlines(), 1)
             if SCAN.search(ln)]
    assert not lines, "\n".join(lines)


def test_page_labels_from_the_workspace(tmp_workspace, monkeypatch):
    from dockitchen import library
    tmp_workspace(reviewer_labels={"critic": "critic"}, include_labels={"house": "House rules", "extra": "Extra"},
                  kind_accent="^Partner")
    dests = {"acme-blog": {"name": "acme-blog", "label": "Acme blog", "description": "A post on the Acme blog"},
             "gdoc": {"name": "gdoc", "label": "Google Doc"}}
    monkeypatch.setattr(tl, "list_destinations", lambda: sorted(dests))
    monkeypatch.setattr(tl, "load_destination", lambda n: dests[n])
    got = library.page_labels()
    assert got == {"destinations": [{"name": "acme-blog", "label": "Acme blog", "description": "A post on the Acme blog"},
                                    {"name": "gdoc", "label": "Google Doc", "description": ""}],
                   "reviewer_labels": {"critic": "critic"},
                   "include_labels": {"house": "House rules", "extra": "Extra"}, "kind_accent": "^Partner",
                   "wake_channel": "", "wake_owner": ""}


def test_page_labels_without_a_workspace_file(tmp_workspace, monkeypatch):
    from dockitchen import library
    tmp_workspace()
    monkeypatch.setattr(tl, "list_destinations", lambda: [])
    assert library.page_labels() == {"destinations": [], "reviewer_labels": {}, "include_labels": {}, "kind_accent": None,
                                     "wake_channel": "", "wake_owner": ""}


def test_library_and_canvas_payloads_carry_the_labels():
    """Both page builders spread page_labels() into their payload."""
    for name in ("library.py", "flow_canvas.py"):
        assert "page_labels()" in (SRC / name).read_text(), name


def _step():
    from types import SimpleNamespace
    return SimpleNamespace(extra={"params": {"style_spec": {"hero": {"generator": "website"}}}})


def test_site_hero_script_key(tmp_workspace):
    tmp_workspace(site_repo="site", site_hero_script="sites/a/scripts/hero.mjs")
    s = workspace.settings()
    assert s.site_hero_script == "sites/a/scripts/hero.mjs" and s.as_json()["site_hero_script"] == "sites/a/scripts/hero.mjs"
    assert "site_hero_script" not in s.extra


def test_plugin_deps_hash_reads_the_hero_script_key(tmp_workspace):
    from dockitchen.engine.runner import plugin_deps_hash
    root = tmp_workspace(site_repo="site", site_hero_script="s/scripts/hero.mjs")
    (root / "site" / "s" / "scripts").mkdir(parents=True)
    f = root / "site" / "s" / "scripts" / "hero.mjs"
    f.write_text("one")
    step = _step()
    a = plugin_deps_hash(step)
    f.write_text("two")
    assert plugin_deps_hash(step) != a                      # the script's bytes are hashed
    f.unlink()
    assert plugin_deps_hash(step) != a                       # gone: recorded as missing
    workspace._load.cache_clear()
    tmp_workspace(site_repo="site")                          # no key: recorded as missing, as with no site repo
    no_key = plugin_deps_hash(step)
    workspace._load.cache_clear()
    tmp_workspace()
    assert no_key == plugin_deps_hash(step)


def test_hero_script_name_is_its_basename(tmp_workspace):
    """The hashed name is the file's name, so the hash does not depend on where the script lives."""
    from dockitchen.engine.runner import plugin_deps_hash
    step = _step()
    hashes = []
    for sub in ("a/b", "c"):
        root = tmp_workspace(site_repo="site", site_hero_script=f"{sub}/hero.mjs")
        (root / "site" / sub).mkdir(parents=True)
        (root / "site" / sub / "hero.mjs").write_text("same")
        hashes.append(plugin_deps_hash(step))
        workspace._load.cache_clear()
    assert hashes[0] == hashes[1]


# ---- Step 2.2b Task 11: the hero script name and the publisher kinds come from the workspace ------------------------

def _hero_workspace(tmp_workspace, **keys):
    """A workspace with two plugin_deps and a site repo holding a hero script, all with fixed bytes."""
    root = tmp_workspace(site_repo="site", plugin_deps=["lib/brand.py", "lib/logo.png"], **keys)
    (root / "lib").mkdir()
    (root / "lib" / "brand.py").write_bytes(b"brand toolkit\n")
    (root / "lib" / "logo.png").write_bytes(b"LOGO")
    (root / "site" / "sites" / "main" / "scripts").mkdir(parents=True)
    (root / "site" / "sites" / "main" / "scripts" / "generate-blog-hero.mjs").write_bytes(b"hero script v1\n")
    return root


def test_deps_hash_with_the_hero_script_set_is_unchanged(tmp_workspace):
    """Replay: with `site_hero_script` set, the deps hash is the one 2.2a recorded (pinned from the 2.2a code on these
    exact bytes)."""
    from dockitchen.engine.runner import plugin_deps_hash
    _hero_workspace(tmp_workspace, site_hero_script="sites/main/scripts/generate-blog-hero.mjs")
    assert plugin_deps_hash(_step()) == "ae00882399b0"


def test_deps_hash_without_the_hero_script_has_no_hero_entry(tmp_workspace):
    """No `site_hero_script`: no hero entry at all (no default script name in the product)."""
    from dockitchen.engine import runner
    from dockitchen.engine.store import sha
    _hero_workspace(tmp_workspace)
    host = Path(runner.__file__).with_name("plugin_host.py")
    want = sha(f"brand.py:{sha(b'brand toolkit' + bytes([10]))};logo.png:{sha(b'LOGO')};"
               f"plugin_host.py:{sha(host.read_bytes())};")
    assert runner.plugin_deps_hash(_step()) == want


def _published(doc, recs):
    import json
    from dockitchen.engine.config import doc_paths
    (doc_paths(doc).root / "published.json").write_text(json.dumps(recs))


_ROWS = {"published": [{"when": {"site": "partner", "kind": "blog"}, "target": "partner-blog"},
                       {"when": {"kind": "blog"}, "target": "house-blog"},
                       {"when": {"kind": "answer"}, "target": "house-answer"}]}


def test_publisher_kinds_drive_the_published_kind(tmp_workspace, tmp_doc):
    """The organization's own publisher names map to kinds through `publisher_kinds`; the same records give the same
    templates as 2.2a's built-in map did."""
    from dockitchen.engine.template_cli import _published_kind
    tmp_workspace(legacy_kinds=_ROWS, publisher_kinds={"blog_draft": "blog", "answer_draft": "answer"})
    rec = {"path": "/x/sites/main/a.md", "at": "1"}
    for recs, target in [({"blog_draft": rec}, "house-blog"), ({"answer_draft": rec}, "house-answer"),
                         ({"blog_draft:partner": rec}, "partner-blog"), ({"gdoc": rec}, None)]:
        _published(tmp_doc, recs)
        got = _published_kind(tmp_doc)
        assert (got and got[0]) == target, recs


def test_no_publisher_kinds_no_published_kind(tmp_workspace, tmp_doc):
    """Without `publisher_kinds` the product knows no publisher's kind: no guess from a publish record."""
    from dockitchen.engine.template_cli import _published_kind
    tmp_workspace(legacy_kinds=_ROWS)
    _published(tmp_doc, {"blog_draft": {"path": "/x/sites/main/a.md", "at": "1"}})
    assert _published_kind(tmp_doc) is None


def test_publisher_kinds_and_voice_references_keys(tmp_workspace):
    tmp_workspace(publisher_kinds={"p": "blog"}, voice_references=["references/a.md", "b.md"])
    s = workspace.settings()
    assert s.publisher_kinds == {"p": "blog"} and s.voice_references == ("references/a.md", "b.md")
    assert s.as_json()["publisher_kinds"] == {"p": "blog"}
    assert s.as_json()["voice_references"] == ["references/a.md", "b.md"]
    assert "publisher_kinds" not in s.extra and "voice_references" not in s.extra


@pytest.mark.parametrize("bad", ["references/a.md", [""], ["/abs.md"], ["../out.md"], [3]])
def test_voice_references_must_be_relative_paths(tmp_workspace, bad):
    tmp_workspace(voice_references=bad)
    with pytest.raises(workspace.WorkspaceError, match="voice_references"):
        workspace.settings()
