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
                   "include_labels": {"house": "House rules", "extra": "Extra"}, "kind_accent": "^Partner"}


def test_page_labels_without_a_workspace_file(tmp_workspace, monkeypatch):
    from dockitchen import library
    tmp_workspace()
    monkeypatch.setattr(tl, "list_destinations", lambda: [])
    assert library.page_labels() == {"destinations": [], "reviewer_labels": {}, "include_labels": {}, "kind_accent": None}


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
