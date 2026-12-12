"""A workspace template may `extends:` a base template that lives in its org pack (release 0.0.9). Pack parents stay
hidden from the template list; the new document's snapshot holds the parent's files, so a replay never reads the pack."""
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from dockitchen import cli, workspace
from dockitchen.engine import templates_lib as tl


@pytest.fixture(autouse=True)
def _fresh_settings():
    workspace._load.cache_clear()
    yield
    workspace._load.cache_clear()


def _git(cwd, *args) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _template(folder: Path, name: str, **keys) -> None:
    d = folder / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "template.yaml").write_text(yaml.safe_dump({"name": name, "label": name.title(), "version": 1, **keys}))


@pytest.fixture
def acme(tmp_workspace, tmp_path):
    """make(parent_extends=None) -> the workspace root: an Acme pack with the base template `answer-base` (rules, a
    brief) and a workspace template `faq-page` that extends it."""
    def make(parent_extends=None):
        home = Path(os.environ["HOME"])
        (home / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                         "[init]\n\tdefaultBranch = main\n")
        repo = tmp_path / "acme-pack"
        (repo / "templates").mkdir(parents=True)
        (repo / "dockitchen.org.yaml").write_text(yaml.safe_dump({"name": "acme"}))
        extra = {"extends": parent_extends} if parent_extends else {}
        _template(repo / "templates", "answer-base", rules=["Answer first."], brief="brief.md", **extra)
        (repo / "templates" / "answer-base" / "brief.md").write_text("Acme base brief.\n")
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "pack")
        root = tmp_workspace(org={"name": "acme", "repo": str(repo), "rev": _git(repo, "rev-parse", "HEAD")})
        _template(root / "templates", "faq-page", extends="answer-base", label="FAQ page")
        return root
    return make


def test_extends_parent_from_pack(acme):
    acme()
    t = tl.resolve("faq-page")
    assert t["rules"] == ["Answer first."] and t["label"] == "FAQ page" and t["extends"] == "answer-base"
    assert t["brief"] == "answer-base/brief.md"
    assert tl.sources("faq-page")["rules"] == "from answer-base (pack)"


def test_pack_template_not_listed(acme):
    acme()
    assert tl.list_templates() == ["faq-page"]
    with pytest.raises(tl.TemplateError):
        tl.raw_template("answer-base")           # a whole template the user picks is workspace-only
    assert tl.raw_template("answer-base", parent=True)["name"] == "answer-base"


def test_workspace_parent_shadows_pack_parent(acme):
    root = acme()
    _template(root / "templates", "answer-base", rules=["Mine."])
    assert tl.resolve("faq-page")["rules"] == ["Mine."]
    assert tl.sources("faq-page")["rules"] == "from answer-base"


def test_new_doc_snapshots_pack_parent_files(acme, capsys):
    root = acme()
    assert cli.main(["new", "faq-one", "--template", "faq-page"]) == 0
    snap = root / "docs" / "faq-one" / "recipe" / "template" / "files" / "answer-base" / "brief.md"
    assert snap.read_text() == "Acme base brief.\n"
    s = tl.read_snapshot("faq-one")
    assert s.part("answer-base/brief.md") == "Acme base brief.\n"     # the snapshot, not the pack, answers


def test_pack_parent_cannot_extend(acme):
    acme(parent_extends="other-base")
    with pytest.raises(tl.TemplateError, match="one level only"):
        tl.resolve("faq-page")


def _pack_templates(root) -> Path:
    return Path(workspace.settings().org_root) / "templates"


def test_edit_child_of_pack_parent(acme):
    from dockitchen.engine import template_cli as tc
    root = acme()
    before = (_pack_templates(root) / "answer-base" / "template.yaml").read_text()
    out = tc.apply_edit({"action": "save", "template": "faq-page", "base_version": 1,
                         "parts": {"rules": ["Answer first.", "Cite sources."]}, "by": "t", "store": "test"},
                        git=False, rebuild=False)
    assert out["version"] == 2
    assert "Cite sources." in tl.resolve("faq-page")["rules"]
    assert (_pack_templates(root) / "answer-base" / "template.yaml").read_text() == before
    assert not (root / "templates" / "answer-base").exists()


def test_save_as_from_child_of_pack_parent(acme):
    from dockitchen.engine import template_cli as tc
    root = acme()
    tc.apply_edit({"action": "save_as", "template": "faq-page", "base_version": 1, "name": "faq-copy",
                   "label": "FAQ copy", "parts": {}, "by": "t", "store": "test"}, git=False, rebuild=False)
    assert (root / "templates" / "faq-copy" / "template.yaml").is_file()
    assert "Answer first." in tl.resolve("faq-copy")["rules"]
    assert not (root / "templates" / "answer-base").exists()


def test_snapshot_vs_today_sees_pack_parent_change(acme):
    root = acme()
    assert cli.main(["new", "faq-two", "--template", "faq-page"]) == 0
    snap = tl.read_snapshot("faq-two")
    assert tl.snapshot_vs_today(snap)["changed"] == []
    brief = _pack_templates(root) / "answer-base" / "brief.md"
    brief.write_text("Changed base brief.\n")
    assert "answer-base/brief.md" in tl.snapshot_vs_today(snap)["changed"]
