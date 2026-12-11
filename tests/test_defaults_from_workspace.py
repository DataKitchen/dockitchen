"""Step 2.1, Task 2: the default voice, the meta-review defaults, the labels and the page-title words come from the
workspace file, not from the package."""
import pytest

from dockitchen.workspace import WorkspaceError

# The DataKitchen workspace's title words, as its dockitchen.workspace.yaml has them.
TITLE_WORDS = {"dq": "DQ", "sp": "SP", "ai": "AI", "nbrx": "NBRx", "testgen": "TestGen", "cli": "CLI", "dbt": "dbt",
               "obs": "Observability", "datadog": "Datadog", "sqlserver": "SQL Server", "vs": "vs"}


# -- the default voice -----------------------------------------------------------------------------------------------

def test_no_default_writer_constant(tmp_workspace):
    from dockitchen.engine import runner
    from dockitchen.engine.steps import Step
    assert not hasattr(runner, "DEFAULT_WRITER")
    tmp_workspace()                                          # no defaults.voice
    with pytest.raises(WorkspaceError, match=r"set defaults\.voice in dockitchen\.workspace\.yaml"):
        runner.default_writer()
    with pytest.raises(WorkspaceError, match=r"defaults\.voice"):
        runner._persona_refs(Step(id="s010", after="seed", action="draft"))
    # a step that names its own persona needs no default
    assert runner._persona_refs(Step(id="s010", after="seed", action="draft", persona="writers/own")) == ["writers/own"]


def test_voice_from_workspace(tmp_workspace, tmp_doc):
    from dockitchen.engine import cli, runner
    from dockitchen.engine.steps import Step
    tmp_workspace(defaults={"voice": "writers/house-voice"})
    assert runner.default_writer() == "writers/house-voice"
    assert runner._persona_refs(Step(id="s010", after="seed", action="revise")) == ["writers/house-voice"]
    assert cli.writer_for(tmp_doc) == "writers/house-voice"      # no template snapshot: the workspace's voice


def test_canvas_persona_default_from_workspace(tmp_workspace):
    from dockitchen import flow_canvas as fc
    tmp_workspace(defaults={"voice": "writers/acme-house-voice"}, title_words={"acme": "ACME"})
    assert fc.step_persona({}) == "writers/acme-house-voice"
    assert fc.step_persona({"persona": "writers/other"}) == "writers/other"
    assert fc.persona_title("writers/acme-house-voice") == "ACME house voice"
    tmp_workspace()                                          # no voice: the canvas still builds, with no persona
    assert fc.step_persona({}) == ""
    assert fc.persona_title("writers/acme-house-voice") == "Acme house voice"


# -- meta-review defaults --------------------------------------------------------------------------------------------

def test_meta_defaults_overlay(tmp_workspace, tmp_doc):
    from dockitchen import meta_review
    from dockitchen.engine import cli
    from dockitchen.engine.runner import JUDGE_MODEL
    from dockitchen.workspace import meta_defaults
    tmp_workspace()
    base = {"persona": "judges/meta-reviewer", "model": JUDGE_MODEL, "priorities": "", "max_picks": None,
            "auto": True}
    assert meta_defaults() == base
    tmp_workspace(defaults={"meta_review": {"persona": "judges/picky", "model": "model-x", "max_picks": 4}})
    want = {**base, "persona": "judges/picky", "model": "model-x", "max_picks": 4}
    assert meta_defaults() == want
    assert cli.meta_settings(tmp_doc) == want                # both settings functions start from it
    assert {k: meta_review.settings(tmp_doc)[k] for k in want} == want


def test_meta_defaults_outside_a_workspace(monkeypatch, tmp_path):
    from dockitchen.engine.runner import JUDGE_MODEL
    from dockitchen.workspace import meta_defaults
    monkeypatch.chdir(tmp_path)
    assert meta_defaults()["model"] == JUDGE_MODEL


def test_template_show_names_the_workspace_meta_model(tmp_workspace, capsys):
    """`template show` prints the meta-review model: the template's, else the workspace default."""
    from dockitchen.engine import template_cli
    tmp_workspace(defaults={"meta_review": {"model": "model-x"}})
    assert "model model-x," in template_cli.meta_line({})
    assert "model model-y," in template_cli.meta_line({"model": "model-y"})


# -- labels ----------------------------------------------------------------------------------------------------------

def test_labels(tmp_workspace):
    from dockitchen import library
    tmp_workspace(publish_labels={"blog_draft:pharma": "Partner blog"},
                  reviewer_labels={"skeptical-data-engineer": "engineer"})
    assert library.publish_label("blog_draft:pharma") == "Partner blog"
    assert library.reviewer_label("skeptical-data-engineer") == "engineer"
    assert library.reviewer_label("design-reviewer") == "design-reviewer"     # unlabelled: its own name
    assert library.publish_label("no-such-target") == "no-such-target"       # no label, no destination: the key
    tmp_workspace()
    assert library.publish_label("blog_draft:pharma") == "blog_draft:pharma"
    assert library.reviewer_label("skeptical-data-engineer") == "skeptical-data-engineer"
    assert not hasattr(library, "TARGETS")


def test_last_publish_uses_the_label(tmp_workspace, tmp_path):
    import json
    from dockitchen import library
    tmp_workspace(publish_labels={"gdoc": "Shared doc"})
    d = tmp_path / "doc"
    d.mkdir()
    (d / "published.json").write_text(json.dumps({"gdoc@s010": {"at": "2026-12-10T10:00"}}))
    assert library.last_publish(d) == {"label": "Shared doc", "at": "2026-12-10T10:00"}


def test_meta_review_prompt_uses_reviewer_labels(tmp_workspace):
    from dockitchen import meta_review
    tmp_workspace(reviewer_labels={"writing-editor": "editor"})
    assert not hasattr(meta_review, "LABELS")
    assert meta_review.review_heading("writing-editor") == "## editor (writing-editor)"
    assert meta_review.review_heading("design-reviewer") == "## design-reviewer (design-reviewer)"


# -- page titles -----------------------------------------------------------------------------------------------------

def test_page_title(tmp_workspace):
    from dockitchen import flow_canvas as fc
    tmp_workspace(title_words=TITLE_WORDS)
    assert fc.page_title("obs-fix-sqlserver-freshness") == "Observability Fix SQL Server Freshness · DocKitchen"
    tmp_workspace()
    assert fc.page_title("obs-fix-sqlserver-freshness") == "Obs Fix Sqlserver Freshness · DocKitchen"
    assert not hasattr(fc, "TITLES") and not hasattr(fc, "WORDS")


def test_canvas_page_carries_the_title(tmp_workspace):
    """The page template's <title> is the placeholder build_canvas and view replace."""
    from dockitchen import flow_canvas as fc
    assert fc.TITLE_TAG in (fc.HERE / "flow_canvas.html").read_text()


# -- the website repo's clone URL ------------------------------------------------------------------------------------

def test_site_repo_url_from_workspace(tmp_workspace, tmp_path):
    from dockitchen import publishers
    tmp_workspace(site_repo_url="git@example.com:acme/site.git")
    with pytest.raises(ValueError, match=r"git clone git@example\.com:acme/site\.git"):
        publishers.require_site_repo(tmp_path / "nowhere")
    tmp_workspace()
    with pytest.raises(ValueError) as e:
        publishers.require_site_repo(tmp_path / "nowhere")
    assert "git clone" not in str(e.value) and "site_repo=<path>" in str(e.value)
    assert not hasattr(publishers, "SITE_REPO_URL")
