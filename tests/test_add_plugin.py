"""`dockitchen add <doc> plugin --plugin NAME [--set k=v]` (Step 2.3 Task 3): writes a plugin step whose --set pairs
are the step's `params:`; the echo step from tests/fixtures/steps is the plugin."""
import os
import shutil
from pathlib import Path

import pytest
import yaml

from dockitchen import workspace
from dockitchen.backends.fake import FakeBackend
from dockitchen.engine.steps import list_steps
from dockitchen.engine.store import latest_run
from engine_helpers import run, use

pytestmark = pytest.mark.usefixtures("engine_env")
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "steps"


@pytest.fixture
def echo(tmp_path):
    d = tmp_path / "echo-plugin"
    shutil.copytree(FIXTURE, d)
    f = Path(os.environ["DOCKITCHEN_WORKSPACE"]) / workspace.FILE
    data = yaml.safe_load(f.read_text())
    data.setdefault("plugins", {})["echo"] = str(d / "plugin.yaml")
    f.write_text(yaml.safe_dump(data, sort_keys=False))
    workspace._load.cache_clear()
    return d / "plugin.yaml"


def _front(doc: str) -> dict:
    path = list_steps(doc)[-1].path
    return yaml.safe_load(path.read_text().split("---\n", 2)[1])


def test_add_plugin_writes_plugin_and_params(doc, echo, capsys):
    code, out = run(capsys, "add", doc, "plugin", "--plugin", "echo", "--set", "n=3", "--set", "mode=fast")
    assert code == 0, out
    front = _front(doc)
    assert front["action"] == "plugin" and front["plugin"] == "echo"
    assert front["params"] == {"n": 3, "mode": "fast"} and isinstance(front["params"]["n"], int)
    assert "model" not in front and "persona" not in front


def test_add_plugin_without_set_has_no_params(doc, echo, capsys):
    code, out = run(capsys, "add", doc, "plugin", "--plugin", "echo")
    assert code == 0, out
    assert "params" not in _front(doc)


def test_add_plugin_json_params(doc, echo, capsys):
    code, out = run(capsys, "add", doc, "plugin", "--plugin", "echo", "--set", 'env={"K": "v"}')
    assert code == 0, out
    assert _front(doc)["params"] == {"env": {"K": "v"}}


def test_add_plugin_then_run(doc, echo, capsys, monkeypatch):
    code, out = run(capsys, "add", doc, "plugin", "--plugin", "echo")
    assert code == 0, out
    step = list_steps(doc)[-1]
    use(monkeypatch, FakeBackend(["hi there"]))
    code, out = run(capsys, "run", doc, step.id)
    assert code == 0, out
    assert (latest_run(doc, step.id) / "document.md").is_file()


def test_add_plugin_unknown_lists_known(doc, echo, capsys):
    code, out = run(capsys, "add", doc, "plugin", "--plugin", "nope")
    assert code == 2
    assert "nope" in out and "known:" in out and "echo" in out and "dockitchen plugins" in out


def test_plugin_flag_on_other_action_refused(doc, capsys):
    code, out = run(capsys, "add", doc, "draft", "--plugin", "echo")
    assert code == 2 and "--plugin is only for the plugin action" in out


def test_add_plugin_without_name_refused(doc, capsys):
    code, out = run(capsys, "add", doc, "plugin")
    assert code == 2 and "plugin" in out
