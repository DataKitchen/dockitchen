"""Layered content (Step 2.2a Task 4): templates' shared parts, personas and destinations are found in the workspace
first, then in the org pack. Recorded data does not change: a `_shared/x.md` reference stays that string and a persona
hashes as sha(text) wherever it lives. A file found in the pack is read-only through dockitchen (design call 5),
except in a local override clone of the pack."""
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from dockitchen import orgpack, workspace
from dockitchen.engine import content
from dockitchen.engine import templates_lib as tl
from dockitchen.engine.store import sha

SCHEMA = '{"type": "object", "$defs": {"destination": {"type": "object"}, "image_style": {"type": "object"}}}'
STYLE = {"name": "plain", "label": "Plain", "hero": {"generator": "website", "layout": "website-title-card"}}


def _git(cwd, *args) -> str:
    # a fixed identity: the test HOME has none, and neither do CI runners
    ident = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
    return subprocess.run(["git", *ident, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture(autouse=True)
def _fresh_settings():
    workspace._load.cache_clear()
    yield
    workspace._load.cache_clear()


@pytest.fixture
def make_pack(tmp_path):
    """make_pack(files, **keys): a git repo holding the pack file (name acme, plus `keys`) and `files`
    ({relpath: text}). Returns (repo, head sha)."""
    home = Path(os.environ["HOME"])
    (home / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                     "[init]\n\tdefaultBranch = main\n")

    def make(files: dict, **keys):
        repo = tmp_path / "pack"
        repo.mkdir()
        (repo / orgpack.PACK_FILE).write_text(yaml.safe_dump({"name": "acme", **keys}))
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "pack")
        return repo, _git(repo, "rev-parse", "HEAD")
    return make


def _workspace(tmp_workspace, repo, sha_, files: dict | None = None, **keys) -> Path:
    root = tmp_workspace(org={"name": "acme", "repo": str(repo), "rev": sha_}, **keys).resolve()
    (root / "templates").mkdir()
    (root / "templates" / "schema.json").write_text(SCHEMA)
    for rel, text in (files or {}).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return root


def _override(path: Path) -> None:
    from dockitchen import userconfig
    f = userconfig.path()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(yaml.safe_dump({"orgs": {"acme": {"path": str(path)}}}))


POST = yaml.safe_dump({"name": "post", "label": "Post", "version": 1, "include": ["_shared/x.md"]})


def test_shared_include_from_pack(tmp_workspace, make_pack):
    repo, head = make_pack({"templates/_shared/x.md": "Pack rule.\n"})
    _workspace(tmp_workspace, repo, head, {"templates/post/template.yaml": POST})
    t = tl.load("post")                                       # the include is found: no "file missing"
    assert t["include"] == ["_shared/x.md"]                   # the recorded reference is the same string
    assert tl.read_part("_shared/x.md") == "Pack rule.\n"
    assert content.find("templates", "_shared/x.md") == workspace.settings().org_root / "templates/_shared/x.md"


def test_persona_from_pack_same_hash(tmp_workspace, make_pack):
    from dockitchen.engine.personas import load_persona
    text = "You doubt every claim.\n"
    repo, head = make_pack({"personas/reviewers/skeptic.md": text,
                            "personas/writers/house/SKILL.md": "House voice.\n"})
    _workspace(tmp_workspace, repo, head)
    p = load_persona("reviewers/skeptic")
    assert p.text == text and p.hash == sha(text)
    w = load_persona("writers/house")
    assert w.hash == sha("House voice.\n")
    assert content.owner(content.find("personas", "reviewers/skeptic.md")) == "pack"


def test_missing_stays_missing(tmp_workspace, make_pack):
    repo, head = make_pack({})
    root = _workspace(tmp_workspace, repo, head)
    assert content.find("personas", "reviewers/none.md") == root / "personas" / "reviewers" / "none.md"
    from dockitchen.engine.lockfile import MISSING, _persona_hash
    assert _persona_hash("reviewers/none") == MISSING


def test_action_from_pack(tmp_workspace, make_pack):
    from dockitchen.engine.pyexec import resolve_run_path
    repo, head = make_pack({"actions/a.py": "def run(doc, target, note, ctx):\n    return doc\n"}, actions=".")
    _workspace(tmp_workspace, repo, head)
    pr = workspace.settings().org_root
    assert resolve_run_path("demo", "actions/a.py") == pr / "actions" / "a.py"


def test_workspace_shadows_pack(tmp_workspace, make_pack):
    from dockitchen.engine.personas import load_persona
    repo, head = make_pack({"personas/reviewers/skeptic.md": "PACK\n", "templates/_shared/x.md": "PACK\n",
                            "destinations/site.yaml": "name: site\nlabel: PACK\n"})
    root = _workspace(tmp_workspace, repo, head, {"personas/reviewers/skeptic.md": "MINE\n",
                                                  "templates/_shared/x.md": "MINE\n",
                                                  "destinations/site.yaml": "name: site\nlabel: MINE\n"})
    assert load_persona("reviewers/skeptic").text == "MINE\n"
    assert tl.read_part("_shared/x.md") == "MINE\n"
    assert tl.load_destination("site")["label"] == "MINE"
    assert content.find("personas", "reviewers/skeptic.md") == root / "personas" / "reviewers" / "skeptic.md"
    assert tl.reviewer_choices() == ["skeptic"]
    s = workspace.settings()
    assert orgpack.shadowed(s, s.org_root) == ["templates/_shared/x.md", "personas/reviewers/skeptic.md",
                                               "destinations/site.yaml"]      # what `org status` lists


def test_sandbox_wins_over_layers(tmp_workspace, make_pack, monkeypatch):
    """The plugin host's $WRITER_DOCS is the workspace's documents root: its folder first, then the layers."""
    repo, head = make_pack({"personas/reviewers/skeptic.md": "PACK\n", "personas/reviewers/only-pack.md": "P\n"})
    root = _workspace(tmp_workspace, repo, head, {"docs/personas/reviewers/skeptic.md": "SANDBOX\n"},
                      personas="people")
    monkeypatch.setenv("WRITER_DOCS", str(root / "docs"))
    from dockitchen.engine.personas import load_persona
    assert load_persona("reviewers/skeptic").text == "SANDBOX\n"
    assert load_persona("reviewers/only-pack").text == "P\n"
    assert content.content_dirs("personas") == (root / "docs" / "personas", root / "people",
                                                 workspace.settings().org_root / "personas")


def test_foreign_sandbox_is_exclusive(tmp_workspace, make_pack, monkeypatch, tmp_path):
    """A test sandbox elsewhere sees only its own folders, as before layers: no workspace file, no pack file."""
    from dockitchen.engine.personas import load_persona
    repo, head = make_pack({"personas/reviewers/pack.md": "P\n", "destinations/pd.yaml": "name: pd\n",
                            "templates/_shared/x.md": "P\n"})
    _workspace(tmp_workspace, repo, head, {"personas/reviewers/mine.md": "M\n", "destinations/wd.yaml": "name: wd\n"})
    sandbox = tmp_path / "sandbox"
    for kind in ("personas/reviewers", "destinations", "templates"):
        (sandbox / kind).mkdir(parents=True)
    (sandbox / "personas" / "reviewers" / "own.md").write_text("S\n")
    monkeypatch.setenv("WRITER_DOCS", str(sandbox))
    for kind in ("personas", "destinations", "templates"):
        assert content.content_dirs(kind) == (sandbox / kind,)
    assert tl.reviewer_choices() == ["own"]
    assert tl.list_destinations() == []
    with pytest.raises(FileNotFoundError):
        load_persona("reviewers/pack")
    with pytest.raises(FileNotFoundError):
        load_persona("reviewers/mine")
    with pytest.raises(tl.TemplateError):
        tl.read_part("_shared/x.md")
    assert content.find("personas", "reviewers/pack.md") == sandbox / "personas" / "reviewers" / "pack.md"


def test_plugin_host_sandbox_sees_pack(tmp_workspace, make_pack, monkeypatch):
    """runner.py runs a template plugin with WRITER_DOCS=docs_root(): pack personas must still load there."""
    from dockitchen.engine.personas import load_persona
    repo, head = make_pack({"personas/reviewers/skeptic.md": "You doubt.\n"})
    root = _workspace(tmp_workspace, repo, head, docs="docs")
    (root / "docs").mkdir()
    monkeypatch.setenv("WRITER_DOCS", str(root / "docs"))
    p = load_persona("reviewers/skeptic")
    assert p.text == "You doubt.\n" and p.hash == sha("You doubt.\n")
    assert tl.reviewer_choices() == ["skeptic"]


def test_listing_union(tmp_workspace, make_pack):
    repo, head = make_pack({"personas/reviewers/b.md": "b\n", "personas/reviewers/both.md": "pack\n",
                            "personas/judges/meta.md": "j\n", "personas/writers/pack-voice/SKILL.md": "# Pack\n",
                            "destinations/pd.yaml": "name: pd\n",
                            "templates/_shared/image-styles/plain.yaml": yaml.safe_dump(STYLE)})
    _workspace(tmp_workspace, repo, head, {"personas/reviewers/a.md": "a\n", "personas/reviewers/both.md": "mine\n",
                                           "personas/writers/mine/SKILL.md": "# Mine\n",
                                           "destinations/wd.yaml": "name: wd\n"})
    assert tl.reviewer_choices() == ["a", "b", "both"]
    assert tl.reviewer_texts()["both"]["text"] == "mine\n"
    assert set(tl.reviewer_info()) == {"a", "b", "both"}
    assert tl.meta_persona_choices() == ["judges/meta"]
    assert sorted(tl.voice_choices()) == ["writers/mine", "writers/pack-voice"]
    assert tl.list_destinations() == ["pd", "wd"]
    assert tl.list_image_styles() == ["plain"]
    assert [p.name for p in content.listing("personas", "reviewers/*.md")] == ["a.md", "b.md", "both.md"]


def _style_rec(**kw):
    return {"action": "image_style_save", "style": "plain", "data": {**STYLE, "label": "Plainer"},
            "base_sha": sha(yaml.safe_dump(STYLE)), "by": "test", **kw}


def test_pack_file_write_refused(tmp_workspace, make_pack):
    from dockitchen.engine import template_cli as tc
    from dockitchen.engine.cli import BadInput
    rel = "templates/_shared/image-styles/plain.yaml"
    repo, head = make_pack({rel: yaml.safe_dump(STYLE)})
    _workspace(tmp_workspace, repo, head)
    f = workspace.settings().org_root / rel
    msg = f"{rel} belongs to the acme pack; edit it in the pack repo and run `dockitchen org update`"
    with pytest.raises(orgpack.PackFileError) as e:
        content.writable(f)
    assert str(e.value) == msg
    assert isinstance(e.value, workspace.WorkspaceError)      # every command prints it as one line
    with pytest.raises(BadInput, match="belongs to the acme pack"):
        tc.apply_image_style_edit(_style_rec(), git=False, rebuild=False)
    assert f.read_text() == yaml.safe_dump(STYLE)


def test_pack_file_write_to_override(tmp_workspace, make_pack, tmp_path):
    from dockitchen.engine import template_cli as tc
    rel = "templates/_shared/image-styles/plain.yaml"
    repo, head = make_pack({rel: yaml.safe_dump(STYLE)})
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(repo), str(clone))
    _override(clone)
    root = _workspace(tmp_workspace, repo, head)
    for args in (("init", "-q", "-b", "main"), ("config", "user.name", "Test"), ("config", "user.email", "test@example.com"), ("add", "-A"), ("commit", "-q", "-m", "start")):
        _git(root, *args)
    assert orgpack.is_override(workspace.settings())
    f = clone.resolve() / rel
    assert content.writable(f) == f
    out = tc.apply_image_style_edit(_style_rec(), git=True, rebuild=False)
    assert yaml.safe_load(f.read_text())["label"] == "Plainer"           # written into the local clone
    assert "commit and push it there" in out["note"] and str(clone.resolve()) in out["note"]
    assert out["commit"] == ""                                            # nothing committed in the workspace
    assert _git(root, "log", "--oneline").count("\n") == 0
    assert "plain.yaml" in _git(clone, "status", "--porcelain")           # left for the user to commit and push


def test_not_override_without_user_config(tmp_workspace, make_pack):
    repo, head = make_pack({})
    _workspace(tmp_workspace, repo, head)
    assert not orgpack.is_override(workspace.settings())


def test_pack_file_error_one_line_cli(tmp_workspace, make_pack, capsys, monkeypatch):
    from dockitchen import cli
    repo, head = make_pack({})
    _workspace(tmp_workspace, repo, head)

    def boom(argv):
        raise orgpack.PackFileError("x belongs to the acme pack; edit it in the pack repo and run "
                                    "`dockitchen org update`")
    monkeypatch.setattr(cli, "_main", boom)
    assert cli.main(["anything"]) == 2
    assert capsys.readouterr().err.strip().startswith("x belongs to the acme pack")


def test_path_pack_file_is_writable(tmp_workspace):
    from dockitchen.engine import template_cli as tc
    rel = "templates/_shared/image-styles/plain.yaml"
    root = tmp_workspace(org={"name": "acme", "path": "org/acme"}).resolve()
    pack = root / "org" / "acme"
    (pack / rel).parent.mkdir(parents=True)
    (pack / orgpack.PACK_FILE).write_text("name: acme\n")
    (pack / rel).write_text(yaml.safe_dump(STYLE))
    (root / "templates").mkdir()
    (root / "templates" / "schema.json").write_text(SCHEMA)
    for args in (("init", "-q", "-b", "main"), ("config", "user.name", "Test"), ("config", "user.email", "test@example.com"), ("add", "-A"), ("commit", "-q", "-m", "start")):
        _git(root, *args)
    f = workspace.settings().org_root / rel
    assert content.writable(f) == f and content.owner(f) == "workspace"
    out = tc.apply_image_style_edit(_style_rec(), git=True, rebuild=False)
    assert yaml.safe_load(f.read_text())["label"] == "Plainer"
    assert "note" not in out and out["commit"]
    assert f"org/acme/{rel}" in _git(root, "show", "--name-only", "--format=", "HEAD")
    assert "org/acme" not in _git(root, "status", "--porcelain")


# ---- Step 2.2a fix round (R21): a path pack is the workspace's own folder; new shared files land in it ------------------

@pytest.fixture
def path_pack(tmp_workspace):
    """A workspace with an in-workspace pack and NO personas/, destinations/ or templates/ folder of its own."""
    root = tmp_workspace(org={"name": "acme", "path": "org/acme"}).resolve()
    pack = root / "org" / "acme"
    files = {orgpack.PACK_FILE: "name: acme\n", "templates/schema.json": SCHEMA,
             "templates/_shared/image-styles/plain.yaml": yaml.safe_dump(STYLE),
             "personas/reviewers/a.md": "Review a.\n", "personas/writers/v/SKILL.md": "---\nname: v\n---\nVoice.\n",
             "destinations/d.yaml": "name: d\n"}
    for rel, text in files.items():
        (pack / rel).parent.mkdir(parents=True, exist_ok=True)
        (pack / rel).write_text(text)
    for args in (("init", "-q", "-b", "main"), ("config", "user.name", "Test"), ("config", "user.email", "test@example.com"), ("add", "-A"), ("commit", "-q", "-m", "start")):
        _git(root, *args)
    assert not (root / "personas").exists() and not (root / "templates").exists()
    return root, pack


def _committed(root: Path) -> str:
    return _git(root, "show", "--name-only", "--format=", "HEAD")


def test_path_pack_is_the_first_layer_without_own_folders(path_pack):
    root, pack = path_pack
    s = workspace.settings()
    for kind in ("personas", "destinations", "templates"):
        assert s.layers(kind)[0] == pack / kind
    assert tl.destinations_root() == pack / "destinations" and tl.templates_root() == pack / "templates"


def test_reviewer_save_as_lands_in_the_path_pack(path_pack):
    from dockitchen.engine import template_cli as tc
    root, pack = path_pack
    out = tc.apply_reviewer_edit({"action": "reviewer_save_as", "reviewer": "a", "name": "bb", "text": "Review b.\n",
                                  "by": "test"}, git=True, rebuild=False)
    assert (pack / "personas/reviewers/bb.md").read_text() == "Review b.\n" and not (root / "personas").exists()
    assert "note" not in out and "org/acme/personas/reviewers/bb.md" in _committed(root)


def test_reviewer_page_cannot_add_or_remove_web_access(path_pack):
    """A reviewer edited on a page keeps its base's `web: true` line and cannot add one (0.6.0): web access is set in
    the file, never from a page."""
    from dockitchen.engine import template_cli as tc
    root, pack = path_pack
    base = pack / "personas/reviewers/a.md"
    base.write_text("model: fake:m\nweb: true\n# Reviewer a\n\nReview a.\n")
    _git(root, "commit", "-qam", "a reads the web")
    tc.apply_reviewer_edit({"action": "reviewer_save", "reviewer": "a", "base_sha": sha(base.read_text()),
                            "text": "model: fake:m\n# Reviewer a\n\nReview a, harder.\n", "by": "test"},
                           git=True, rebuild=False)
    saved = content.find("personas", "reviewers/a.md").read_text()
    assert saved.startswith("web: true\n") and "Review a, harder." in saved
    tc.apply_reviewer_edit({"action": "reviewer_save_as", "reviewer": "a", "name": "bb", "by": "test",
                            "text": "# Reviewer b\n\nReview b.\n"}, git=True, rebuild=False)
    assert content.find("personas", "reviewers/bb.md").read_text().startswith("web: true\n")    # as its base
    (pack / "personas/reviewers/c.md").write_text("Review c.\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "c")
    tc.apply_reviewer_edit({"action": "reviewer_save_as", "reviewer": "c", "name": "dd", "by": "test",
                            "text": "web: true\nWEB : True\nReview d.\n"}, git=True, rebuild=False)
    from dockitchen.engine.personas import load_persona
    assert content.find("personas", "reviewers/dd.md").read_text() == "Review d.\n"
    assert load_persona("reviewers/dd").web is False and load_persona("reviewers/bb").web is True


def test_voice_save_as_lands_in_the_path_pack(path_pack):
    from dockitchen.engine import template_cli as tc
    root, pack = path_pack
    out = tc.apply_voice_edit({"action": "voice_save_as", "voice": "writers/v", "name": "ww",
                               "text": "---\nname: v\n---\nNew voice.\n", "by": "test"}, git=True, rebuild=False)
    assert (pack / "personas/writers/ww/SKILL.md").is_file() and not (root / "personas").exists()
    assert "note" not in out and "org/acme/personas/writers/ww/SKILL.md" in _committed(root)


def test_image_style_save_as_lands_in_the_path_pack(path_pack):
    from dockitchen.engine import template_cli as tc
    root, pack = path_pack
    out = tc.apply_image_style_edit({"action": "image_style_save_as", "style": "plain", "name": "fancy",
                                     "data": {**STYLE, "label": "Fancy"}, "by": "test"}, git=True, rebuild=False)
    f = pack / "templates/_shared/image-styles/fancy.yaml"
    assert f.is_file() and not (root / "templates").exists()
    assert "note" not in out and "org/acme/templates/_shared/image-styles/fancy.yaml" in _committed(root)


def test_workspace_with_its_own_folder_keeps_it_first(tmp_workspace):
    root = tmp_workspace(org={"name": "acme", "path": "org/acme"}).resolve()
    (root / "org" / "acme").mkdir(parents=True)
    (root / "org" / "acme" / orgpack.PACK_FILE).write_text("name: acme\n")
    (root / "personas").mkdir()
    assert workspace.settings().layers("personas")[0] == root / "personas"


def test_repo_pack_keeps_the_workspace_layer_first(tmp_workspace, make_pack):
    repo, head = make_pack({})
    root = _workspace(tmp_workspace, repo, head)
    assert workspace.settings().layers("personas")[0] == root / "personas"


def test_new_shared_files_go_to_the_pack_when_the_workspace_has_no_shared_folder(path_pack):
    """R21, per folder: the workspace has templates/ (its own whole templates) but no templates/_shared/."""
    from dockitchen.engine import template_cli as tc
    root, pack = path_pack
    (root / "templates").mkdir()
    (root / "templates" / "keep.txt").write_text("x\n")
    for args in (("add", "-A"), ("commit", "-q", "-m", "ws templates")):
        _git(root, *args)
    assert content.find("templates", "_shared/image-styles/new.yaml") == pack / "templates/_shared/image-styles/new.yaml"
    assert content.find("templates", "mine/template.yaml") == root / "templates/mine/template.yaml"     # whole templates stay
    tc.apply_image_style_edit({"action": "image_style_save_as", "style": "plain", "name": "fancy",
                               "data": {**STYLE, "label": "Fancy"}, "by": "test"}, git=True, rebuild=False)
    assert (pack / "templates/_shared/image-styles/fancy.yaml").is_file() and not (root / "templates/_shared").exists()
    assert "org/acme/templates/_shared/image-styles/fancy.yaml" in _committed(root)
    # with a _shared/ of its own, the workspace keeps new shared files
    (root / "templates/_shared").mkdir()
    assert content.find("templates", "_shared/x.md") == root / "templates/_shared/x.md"


# ---- Fix round 2: shadowing means a workspace-layer file over a pack file, never the pack over itself ----------------

def test_path_pack_without_workspace_folders_shadows_nothing(path_pack, capsys):
    from dockitchen import cli
    root, pack = path_pack
    s = workspace.settings()
    assert orgpack.shadowed(s, s.org_root) == []
    assert orgpack.status(s.org, s)["shadowed"] == []
    assert cli.main(["org", "status"]) == 0
    out = capsys.readouterr().out
    assert "shadowed: 0" in out and "personas/" not in out


def test_path_pack_still_lists_a_real_workspace_file_over_a_pack_file(path_pack, capsys):
    from dockitchen import cli
    root, pack = path_pack
    (root / "personas/reviewers").mkdir(parents=True)
    (root / "personas/reviewers/a.md").write_text("Workspace a.\n")
    s = workspace.settings()
    assert orgpack.shadowed(s, s.org_root) == ["personas/reviewers/a.md"]
    assert cli.main(["org", "status"]) == 0
    assert "shadowed: 1\n  personas/reviewers/a.md" in capsys.readouterr().out


# ---- 0.0.9 review: a skills/<name>/ voice saves like a personas voice -------------------------------------------------

SKILL = "---\nname: house\n---\n# House\nVoice.\n"
_INIT = (("init", "-q", "-b", "main"), ("config", "user.name", "Test"), ("config", "user.email", "test@example.com"),
         ("add", "-A"), ("commit", "-q", "-m", "start"))


def _voice_rec(text=SKILL):
    return {"action": "voice_save", "voice": "writers/house", "text": text + "More.\n", "base_sha": sha(text),
            "by": "test"}


def test_voice_save_on_a_workspace_skills_voice_is_committed(tmp_workspace, make_pack):
    from dockitchen.engine import template_cli as tc
    repo, head = make_pack({"personas/reviewers/a.md": "Review a.\n"})
    root = _workspace(tmp_workspace, repo, head, {"personas/reviewers/own.md": "Own.\n",
                                                  "skills/house/SKILL.md": SKILL})
    for args in _INIT:
        _git(root, *args)
    out = tc.apply_voice_edit(_voice_rec(), git=True, rebuild=False)
    assert (root / "skills/house/SKILL.md").read_text() == SKILL + "More.\n"
    assert "note" not in out and out["commit"]
    assert "skills/house/SKILL.md" in _git(root, "show", "--name-only", "--format=", "HEAD")


def test_voice_save_on_a_cached_pack_skills_voice_is_refused(tmp_workspace, make_pack):
    from dockitchen.engine import template_cli as tc
    from dockitchen.engine.cli import BadInput
    repo, head = make_pack({"personas/reviewers/a.md": "Review a.\n", "skills/house/SKILL.md": SKILL})
    _workspace(tmp_workspace, repo, head)
    f = workspace.settings().org_root / "skills/house/SKILL.md"
    with pytest.raises(BadInput) as e:
        tc.apply_voice_edit(_voice_rec(), git=False, rebuild=False)
    msg = str(e.value)
    assert "belongs to the acme pack" in msg and "dockitchen org update" in msg and "\n" not in msg.strip()
    assert f.read_text() == SKILL


def test_voice_save_on_an_override_clone_skills_voice_gets_the_push_note(tmp_workspace, make_pack, tmp_path):
    from dockitchen.engine import template_cli as tc
    repo, head = make_pack({"personas/reviewers/a.md": "Review a.\n", "skills/house/SKILL.md": SKILL})
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(repo), str(clone))
    _override(clone)
    root = _workspace(tmp_workspace, repo, head)
    for args in _INIT:
        _git(root, *args)
    out = tc.apply_voice_edit(_voice_rec(), git=True, rebuild=False)
    assert (clone.resolve() / "skills/house/SKILL.md").read_text() == SKILL + "More.\n"
    assert "commit and push it there" in out["note"] and str(clone.resolve()) in out["note"]
    assert out["commit"] == "" and "skills/house/SKILL.md" in _git(clone, "status", "--porcelain")


def test_writer_docs_at_the_docs_root_keeps_the_layer_order(tmp_path, monkeypatch):
    """Review P2: $WRITER_DOCS naming the workspace's documents root, which has no templates/ (personas/,
    destinations/) folder of its own, reads the layers in the same order as without it, and content_dir is the first
    of them (json_cases' org pack inside the workspace)."""
    import json_cases
    from dockitchen.engine import content
    from dockitchen.workspace import settings
    f = json_cases.build(tmp_path)
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    monkeypatch.delenv("WRITER_DOCS", raising=False)
    plain = {k: (content.content_dir(k), content.content_dirs(k)) for k in content.KINDS}
    monkeypatch.setenv("WRITER_DOCS", str(settings().docs))
    for k in content.KINDS:
        assert (content.content_dir(k), content.content_dirs(k)) == plain[k], k
        assert content.content_dirs(k)[0] == content.content_dir(k)
    (f.docs / "templates").mkdir()          # a folder of its own there still goes first
    assert content.content_dirs("templates")[0] == f.docs / "templates"
