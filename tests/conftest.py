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
