import pytest
import yaml


@pytest.fixture(autouse=True)
def _no_outside_workspace(monkeypatch):
    """A test never picks up a workspace or a documents folder from the shell that runs pytest."""
    monkeypatch.delenv("DOCKITCHEN_WORKSPACE", raising=False)
    monkeypatch.delenv("WRITER_DOCS", raising=False)


@pytest.fixture(autouse=True)
def _no_real_user_config(monkeypatch, tmp_path_factory):
    """A test never reads or writes the real ~/.config/dockitchen/config.yaml."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("DOCKITCHEN_CACHE", str(home / ".cache" / "dockitchen"))   # org packs: never the real cache


@pytest.fixture
def tmp_workspace(monkeypatch, tmp_path):
    """make(**keys) writes dockitchen.workspace.yaml with these keys in a fresh folder, points
    DOCKITCHEN_WORKSPACE at it and returns the folder."""
    from dockitchen.workspace import FILE
    n = 0

    def make(**keys):
        nonlocal n
        n += 1
        root = tmp_path / f"ws{n}"
        root.mkdir()
        (root / FILE).write_text(yaml.safe_dump(keys) if keys else "")
        monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
        return root
    return make


@pytest.fixture
def tmp_doc(monkeypatch, tmp_path):
    from dockitchen.engine.config import doc_paths
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))
    name = "demo"
    p = doc_paths(name)
    p.steps_dir.mkdir(parents=True)
    p.code_dir.mkdir(parents=True)
    p.seed.write_text("# Seed\n")
    return name


@pytest.fixture(autouse=True)
def _no_auto_review(monkeypatch):
    """Tests drive each step themselves; the review round after a draft (cli._review_after_draft) is tested on its own."""
    monkeypatch.setenv("WRITER_AUTO_REVIEW", "0")


@pytest.fixture(autouse=True)
def _templates_optional(monkeypatch):
    """Most engine tests build documents without a template; test_templates.py turns the requirement back on."""
    monkeypatch.setenv("WRITER_REQUIRE_TEMPLATE", "0")


@pytest.fixture(autouse=True)
def _no_template_steps(monkeypatch):
    """The template's steps after a draft (images in the Playwright venv, design review, GEO) are tested on their own."""
    monkeypatch.setenv("WRITER_TEMPLATE_STEPS", "0")


@pytest.fixture
def template_ws(monkeypatch, tmp_path):
    """A git workspace in tmp for the template commands (Step 2.1, Task 11): docs/ with personas, a destination, the
    `post` template (title and audience inputs, one revise step, panel [editor]) and the `notes` template (a `sources`
    input), the fake backend, DOCKITCHEN_USER chris. Returns {"root", "docs", "responses"}: write a JSON list to
    `responses` for the model calls."""
    import json
    import os
    import subprocess
    from pathlib import Path
    from dockitchen.workspace import FILE
    home = Path(os.environ["HOME"])
    (home / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                     "[init]\n\tdefaultBranch = main\n")
    monkeypatch.delenv("DOCKITCHEN_REQUESTED_BY", raising=False)
    monkeypatch.delenv("GIT_DIR", raising=False)
    root = tmp_path / "ws"
    docs = root / "docs"
    (docs / "personas" / "writers" / "house").mkdir(parents=True)
    (docs / "personas" / "writers" / "house" / "SKILL.md").write_text("house voice\n")
    (docs / "personas" / "reviewers").mkdir(parents=True)
    (docs / "personas" / "reviewers" / "editor.md").write_text("an editor\n")
    (docs / "destinations").mkdir()
    (docs / "destinations" / "site.yaml").write_text(yaml.safe_dump(
        {"name": "site", "label": "Site", "runs": "site_draft", "how": "a file", "requires": ["section:faq"]}))
    t = docs / "templates"
    (t / "post").mkdir(parents=True)
    (t / "schema.json").write_text(json.dumps({"type": "object", "$defs": {"destination": {"type": "object"}}}))
    (t / "post" / "template.yaml").write_text(yaml.safe_dump({
        "name": "post", "label": "Post", "description": "a post", "version": 1, "voice": "writers/house",
        "inputs": [{"key": "title", "label": "Title", "required": True}, {"key": "audience", "label": "Reader"}],
        "brief": "brief.md", "shape": {"required": ["section:faq"]},
        "steps": [{"id": "tidy", "label": "Tidy", "action": "revise", "body": "tidy.md", "calls": 1}],
        "review": {"panel": ["editor"]}, "destinations": ["site"]}, sort_keys=False))
    (t / "post" / "brief.md").write_text("# {title}\n\nA post for {audience}.\n")
    (t / "post" / "tidy.md").write_text("Tidy the post.\n")
    (t / "notes").mkdir()
    (t / "notes" / "template.yaml").write_text(yaml.safe_dump({
        "name": "notes", "label": "Notes", "version": 1, "voice": "writers/house",
        "inputs": [{"key": "sources", "label": "Sources", "type": "text", "required": True}],
        "brief": "brief.md"}, sort_keys=False))
    (t / "notes" / "brief.md").write_text("Notes from the sources.\n")
    (root / FILE).write_text("")
    (root / ".gitignore").write_text(".dockitchen/\ndocs/*/.state/\ndocs/*/current.*\ndocs/*/graph.md\n")
    for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "-m", "start")):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    responses = tmp_path / "responses.json"
    responses.write_text("[]")
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
    monkeypatch.setenv("WRITER_DOCS", str(docs))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))
    monkeypatch.setenv("DOCKITCHEN_USER", "chris")
    return {"root": root, "docs": docs, "responses": responses}
