"""Model strings, roles and backend selection (Step 2.2b Task 2). Never a real model call."""
import shutil

import pytest
import yaml

from dockitchen import backends, userconfig, workspace
from dockitchen.backends import BackendError, backend_for, get_backend, parse_model, resolve_model
from dockitchen.backends.claude_cli import ClaudeCLI
from dockitchen.backends.fake import FakeBackend
from dockitchen.engine import runner
from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import Step, new_step_path, save_step
from dockitchen.engine.store import commit_run, latest_run, new_run
from engine_helpers import PERSONAS


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("WRITER_BACKEND", raising=False)
    monkeypatch.delenv("DOCKITCHEN_CHECK_REPLAY", raising=False)
    workspace._load.cache_clear()
    yield
    workspace._load.cache_clear()


def _user(**keys):
    cfg = userconfig.path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(yaml.safe_dump(keys))


def _ws(tmp_workspace, models=None, **keys):
    root = tmp_workspace(**({"defaults": {"models": models}} if models else {}), **keys)
    workspace._load.cache_clear()
    return root


def test_parse_model():
    assert parse_model("anthropic:claude-opus-5-5") == ("anthropic", "claude-opus-5-5")
    assert parse_model("claude-cli:claude-sonnet-5-5") == ("claude-cli", "claude-sonnet-5-5")
    assert parse_model("claude-sonnet-5-5") == (None, "claude-sonnet-5-5")
    # A model id that carries its own colon (a cloud provider's versioned id) is not a provider prefix.
    assert parse_model("anthropic.claude-x-v1:0") == (None, "anthropic.claude-x-v1:0")


def test_resolve_order_builtin(tmp_workspace):
    _ws(tmp_workspace)
    assert resolve_model("writer") == "claude-sonnet-5-5"
    assert resolve_model("reviewer") == "claude-sonnet-5-5"
    assert resolve_model("design") == "claude-sonnet-5-5"
    assert resolve_model("meta-review") == "claude-opus-5-5"
    assert resolve_model("template") == "claude-opus-5-5"
    with pytest.raises(ValueError, match="unknown role"):
        resolve_model("nope")


def test_resolve_order_workspace(tmp_workspace):
    _ws(tmp_workspace, models={"writer": "anthropic:claude-haiku-5-5"})
    assert resolve_model("writer") == "anthropic:claude-haiku-5-5"
    assert resolve_model("reviewer") == "claude-sonnet-5-5"


def test_resolve_order_meta_review_legacy_key(tmp_workspace):
    tmp_workspace(defaults={"meta_review": {"model": "claude-fable-5-2"}})
    workspace._load.cache_clear()
    assert resolve_model("meta-review") == "claude-fable-5-2"
    assert workspace.meta_defaults()["model"] == "claude-fable-5-2"


def test_resolve_order_user_beats_workspace(tmp_workspace):
    _ws(tmp_workspace, models={"writer": "anthropic:claude-haiku-5-5"})
    _user(models={"writer": "litellm:openai/gpt-5"})
    assert resolve_model("writer") == "litellm:openai/gpt-5"


def test_resolve_order_explicit_beats_all(tmp_workspace):
    _ws(tmp_workspace, models={"writer": "anthropic:claude-haiku-5-5"})
    _user(models={"writer": "litellm:openai/gpt-5"})
    assert resolve_model("writer", "claude-opus-5-5") == "claude-opus-5-5"


def test_check_replay_ignores_user_models(tmp_workspace, monkeypatch):
    _ws(tmp_workspace)
    _user(models={"meta-review": "litellm:openai/gpt-5"}, backend="anthropic")
    monkeypatch.setenv("DOCKITCHEN_CHECK_REPLAY", "1")
    assert resolve_model("meta-review") == "claude-opus-5-5"
    assert backends.backend_name_for("claude-sonnet-5-5") == ("claude-cli", "claude-sonnet-5-5")


def test_user_config_keeps_models_and_backend_on_save(tmp_path):
    _user(models={"writer": "anthropic:claude-opus-5-5"}, backend="anthropic")
    (tmp_path / workspace.FILE).write_text("")
    userconfig.add("w", tmp_path)
    data = yaml.safe_load(userconfig.path().read_text())
    assert data["models"] == {"writer": "anthropic:claude-opus-5-5"} and data["backend"] == "anthropic"


def test_user_config_bad_models_is_an_error():
    _user(models=["writer"])
    with pytest.raises(workspace.WorkspaceError, match="models"):
        userconfig.load()


def test_bare_model_uses_claude_cli():
    be, model = backend_for("claude-sonnet-5-5")
    assert isinstance(be, ClaudeCLI) and be.name == "claude-cli" and model == "claude-sonnet-5-5"


def test_user_backend_for_bare_model():
    _user(backend="fake")
    assert backends.backend_name_for("claude-sonnet-5-5") == ("fake", "claude-sonnet-5-5")
    assert backends.backend_name_for("claude-cli:claude-sonnet-5-5") == ("claude-cli", "claude-sonnet-5-5")


def test_prefix_picks_backend(monkeypatch, tmp_path):
    f = tmp_path / "r.json"
    f.write_text('["x"]')
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(f))
    be, model = backend_for("fake:some-model")
    assert isinstance(be, FakeBackend) and model == "some-model"


def test_env_backend_wins_over_prefix(monkeypatch, tmp_path):
    f = tmp_path / "r.json"
    f.write_text('["x"]')
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(f))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    _user(backend="claude-cli")
    be, model = backend_for("anthropic:claude-opus-5-5")
    assert isinstance(be, FakeBackend) and model == "claude-opus-5-5"


def test_claude_cli_alias(monkeypatch):
    assert isinstance(get_backend("claude_cli"), ClaudeCLI)
    monkeypatch.setenv("WRITER_BACKEND", "claude_cli")
    be, _ = backend_for("claude-sonnet-5-5")
    assert isinstance(be, ClaudeCLI) and be.name == "claude-cli"
    assert backends.backend_name_for("claude_cli:claude-opus-5-5") == ("claude-cli", "claude-opus-5-5")


def test_unknown_backend_is_value_error():
    with pytest.raises(ValueError, match="nope"):
        get_backend("nope")


def test_backends_are_registered_bundled():
    from dockitchen.plugins import registry
    assert registry.find("backend", "claude-cli").source == "bundled"
    assert registry.find("backend", "fake").source == "bundled"


# -- the CLI's backend: routes per model, keeps one instance per backend ------------------------------------------

def test_lazy_backend_routes_by_prefix_and_strips_it(monkeypatch):
    from dockitchen.engine.cli import _LazyBackend
    made = {}

    def get(name=None):
        made.setdefault(name, FakeBackend(lambda s, u, m: f"{name}|{m}"))
        made[name].name = name
        return made[name]
    monkeypatch.setattr(backends, "get_backend", get)
    lb = _LazyBackend()
    assert lb.complete("s", "u", "claude-sonnet-5-5").text == "claude-cli|claude-sonnet-5-5"
    assert lb.name == "claude-cli"
    assert lb.complete("s", "u", "anthropic:claude-opus-5-5").text == "anthropic|claude-opus-5-5"
    assert lb.name == "anthropic"
    lb.complete("s", "u", "claude-sonnet-5-5")
    assert len(made) == 2          # one instance per backend: a file-fed fake keeps its place in the answers


def test_lazy_backend_unknown_prefix_is_a_backend_error():
    from dockitchen.engine.cli import _LazyBackend
    with pytest.raises(BackendError, match="nope"):
        _LazyBackend().complete("s", "u", "nope:m")


# -- the runner: roles, persona model, call.md ------------------------------------------------------------------

INC = "<!-- t -->\n# A post\n\n<!-- p:p1 -->\nIncumbent words.\n"
CAND = "<!-- t -->\n# A post\n\n<!-- p:p1 -->\nCandidate words.\n"


def _add(doc, id, body="", **kw):
    st = Step(id=id, body=body, path=new_step_path(doc, id, kw["action"]), **kw)
    save_step(st)
    return st


def _committed(doc, id, text):
    run = new_run(doc, id)
    (run / "document.md").write_text(text)
    commit_run(doc, id, run, {})


@pytest.fixture
def judged(engine_env, tmp_doc, tmp_path):
    """A recorded doc as `dockitchen new` wrote it before Task 2: bare model ids in state, a judge step run once."""
    shutil.copytree(PERSONAS, tmp_path / "personas")
    doc_paths(tmp_doc).state_file.write_text("default_model: claude-sonnet-5-5\njudge_model: claude-opus-5-5\n")
    _add(tmp_doc, "s001", after="seed", action="draft")
    _committed(tmp_doc, "s001", INC)
    _add(tmp_doc, "s002", after="s001", action="revise")
    _committed(tmp_doc, "s002", CAND)
    _add(tmp_doc, "s003", after="s002", action="judge", against="s001", extra={"rubric": "blog-post"})
    be = FakeBackend([f"<text>\nWinner: {w}\n</text>" for w in ("B", "a")])
    r = runner.run_step(tmp_doc, "s003", be)
    assert r.stop is None
    return tmp_doc


def test_state_model_unchanged_for_recorded_docs(judged, monkeypatch, engine_env):
    run = latest_run(judged, "s003")
    recorded = (run / "inputs.yaml").read_bytes()
    assert yaml.safe_load(recorded)["judge_model"] == "claude-opus-5-5"
    before = {s: runner.step_inputs(judged, s) for s in ("s001", "s002", "s003")}
    # Every role default and the user's backend changed: the doc's state still decides, so nothing is stale.
    data = yaml.safe_load((engine_env / workspace.FILE).read_text())
    data.setdefault("defaults", {})["models"] = {r: "fake:other" for r in backends.ROLES}
    (engine_env / workspace.FILE).write_text(yaml.safe_dump(data))
    _user(models={r: "litellm:openai/gpt-5" for r in backends.ROLES}, backend="anthropic")
    workspace._load.cache_clear()
    after = {s: runner.step_inputs(judged, s) for s in ("s001", "s002", "s003")}
    assert after == before
    assert runner._model(judged, Step(id="", after="s001", action="revise")) == "claude-sonnet-5-5"
    assert runner._model(judged, Step(id="", after="s001", action="judge")) == "claude-opus-5-5"
    # A replay records byte-identical inputs.
    be = FakeBackend([f"<text>\nWinner: {w}\n</text>" for w in ("B", "a")])
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    r = runner.run_step(judged, "s003", be)
    assert r.stop is None and r.run_dir != run
    assert (r.run_dir / "inputs.yaml").read_bytes() == recorded


def test_recorded_call_md_keeps_its_backend_line(judged):
    call = (latest_run(judged, "s003") / "call.md").read_text()
    assert "call 1: backend fake" in call and "cost:" not in call


def test_call_md_records_cost_when_set(judged):
    class Priced(FakeBackend):
        name = "priced"

        def complete(self, system, user, model, read_dirs=None):
            c = super().complete(system, user, model)
            c.cost_usd = 0.01234
            return c
    r = runner.run_step(judged, "s003", Priced([f"<text>\nWinner: {w}\n</text>" for w in ("B", "a")]))
    call = (r.run_dir / "call.md").read_text()
    assert "call 1: backend priced" in call and "  cost: $0.0123" in call


def test_reviewer_role_and_persona_model(engine_env, tmp_doc, tmp_path):
    shutil.copytree(PERSONAS, tmp_path / "personas")
    doc_paths(tmp_doc).state_file.write_text("default_model: claude-sonnet-5-5\njudge_model: claude-opus-5-5\n")
    from dockitchen.engine.personas import load_persona
    rev = tmp_path / "personas" / "reviewers" / "writing-editor.md"
    ref = f"reviewers/{rev.stem}"
    review = Step(id="", after="s001", action="review")
    assert runner._model(tmp_doc, review, load_persona(ref)) == "claude-sonnet-5-5"     # state default_model
    _user(models={"reviewer": "anthropic:claude-haiku-5-5"})
    assert runner._model(tmp_doc, review, load_persona(ref)) == "anthropic:claude-haiku-5-5"
    assert runner._model(tmp_doc, Step(id="", after="s001", action="review", model="claude-opus-5-5"),
                         load_persona(ref)) == "claude-opus-5-5"
    rev.write_text("model: fake:persona-model\nsees-images: true\n" + rev.read_text())
    p = load_persona(ref)
    assert p.model == "fake:persona-model" and p.sees_images
    assert runner._model(tmp_doc, Step(id="", after="s001", action="review", model="claude-opus-5-5"),
                         p) == "fake:persona-model"


def test_design_role_for_image_reviewers(engine_env, tmp_doc, tmp_path):
    shutil.copytree(PERSONAS, tmp_path / "personas")
    from dockitchen.engine.personas import load_persona
    rev = tmp_path / "personas" / "reviewers" / "writing-editor.md"
    rev.write_text("sees-images: true\n" + rev.read_text())
    _user(models={"design": "anthropic:claude-fable-5-2", "reviewer": "anthropic:claude-haiku-5-5"})
    assert runner._model(tmp_doc, Step(id="", after="s001", action="review"),
                         load_persona(f"reviewers/{rev.stem}")) == "anthropic:claude-fable-5-2"


# -- dockitchen new -------------------------------------------------------------------------------------------

def test_new_writes_role_models(cli, engine_env):
    data = yaml.safe_load((engine_env / workspace.FILE).read_text())
    data.setdefault("defaults", {})["models"] = {"meta-review": "anthropic:claude-fable-5-2"}
    (engine_env / workspace.FILE).write_text(yaml.safe_dump(data))
    _user(models={"writer": "anthropic:claude-opus-5-5"})
    workspace._load.cache_clear()
    assert cli("new", "roles-doc")[0] == 0
    state = yaml.safe_load(doc_paths("roles-doc").state_file.read_text())
    assert state["default_model"] == "anthropic:claude-opus-5-5"
    assert state["judge_model"] == "anthropic:claude-fable-5-2"


def test_new_without_config_writes_todays_ids(cli):
    assert cli("new", "plain-doc")[0] == 0
    assert yaml.safe_load(doc_paths("plain-doc").state_file.read_text()) == {
        "default_model": "claude-sonnet-5-5", "judge_model": "claude-opus-5-5"}


def test_template_role(tmp_workspace):
    from dockitchen.engine import save_template
    _ws(tmp_workspace)
    assert save_template.model() == "claude-opus-5-5"
    _user(models={"template": "anthropic:claude-fable-5-2"})
    assert save_template.model() == "anthropic:claude-fable-5-2"



def test_add_review_leaves_model_empty_so_the_reviewer_role_resolves_at_run_time(cli, engine_env):
    """I3 (Ruling F2): `dockitchen add ... review` writes no `model:` unless --model is given, so the user's
    `models.reviewer` reaches the step when it runs."""
    from dockitchen.engine.steps import list_steps
    from engine_helpers import DOC, FIRST
    assert cli("new", DOC)[0] == 0
    doc_paths(DOC).seed.write_text("Notes: a CSV arrives broken.\n")
    assert cli("add", DOC, "draft", "--body", "Draft it.")[0] == 0
    assert cli("run", DOC, "s001", responses_list=[FIRST])[0] == 0
    assert cli("add", DOC, "review", "--reviewers", "writing-editor")[0] == 0
    assert cli("add", DOC, "review", "--after", "s001", "--reviewers", "writing-editor",
               "--model", "claude-opus-5-5")[0] == 0
    steps = {s.id: s for s in list_steps(DOC)}
    assert steps["s002"].model is None and "model:" not in steps["s002"].path.read_text()
    assert steps["s003"].model == "claude-opus-5-5"
    assert steps["s001"].model == "claude-sonnet-5-5"          # a writing step still gets the document's default
    _user(models={"reviewer": "fake:reviewer-model"})
    code, out = cli("run", DOC, "s002", responses_list=["<text>\n1. [low] \"CSV\" fine.\n</text>"])
    assert code == 0, out
    assert "  model: reviewer-model" in (latest_run(DOC, "s002") / "call.md").read_text()
