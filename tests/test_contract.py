"""Contract checks for plugins (Step 2.2b Task 10): dockitchen.testing.contract and `dockitchen plugin check`."""
import os
import textwrap

import pytest
import yaml

from dockitchen import cli, workspace
from dockitchen.plugins import registry
from dockitchen.testing import contract


def _bundled():
    return [(p.kind, p.name) for p in registry.all_plugins() if p.source == "bundled"]


@pytest.mark.parametrize("kind,name", _bundled())
def test_every_bundled_plugin_passes(kind, name):
    assert contract.CHECKS[kind](name) == []


def test_bundled_backend_complete_is_canned_under_the_env(monkeypatch):
    from dockitchen.backends import get_backend
    monkeypatch.setenv("DOCKITCHEN_CONTRACT", "1")
    monkeypatch.setenv("PATH", "")                      # no claude or codex to run
    for name in ("claude-cli", "anthropic", "litellm", "codex-cli", "fake"):
        assert get_backend(name).complete("s", "u", "m").text == "contract check"


def test_backend_complete_is_not_canned_without_the_env(monkeypatch):
    from dockitchen.backends import BackendError
    from dockitchen.backends.codex_cli import CodexCLI
    monkeypatch.delenv("DOCKITCHEN_CONTRACT", raising=False)
    monkeypatch.setenv("PATH", "")
    with pytest.raises(BackendError):
        CodexCLI().complete("s", "u", "m")


def _step(tmp_path, monkeypatch, body, name="probe", **manifest):
    d = tmp_path / name
    d.mkdir()
    (d / f"{name}.py").write_text(body)
    (d / "plugin.yaml").write_text(yaml.safe_dump({
        "name": name, "api_version": 1, "kind": "step", "command": ["{python}", f"{name}.py"], "timeout": 20,
        **manifest}))
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    (ws / workspace.FILE).write_text(yaml.safe_dump({"plugins": {name: str(d / "plugin.yaml")}}))
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(ws))
    workspace._load.cache_clear()
    registry._reset()
    return name


GOOD = "from dockitchen import step_api\nstep_api.run(lambda doc, ctx: doc)\n"


def test_a_good_outside_step_passes(tmp_path, monkeypatch):
    name = _step(tmp_path, monkeypatch, GOOD)
    assert contract.check_step(name) == []


def test_a_step_with_no_result_fails_with_a_sentence(tmp_path, monkeypatch):
    name = _step(tmp_path, monkeypatch, "print('hello')\n")
    problems = contract.check_step(name)
    assert len(problems) == 1 and "did not return a result" in problems[0] and "step probe" in problems[0]


def test_a_step_never_sees_the_api_key_the_host_strips(tmp_path, monkeypatch):
    body = "import os\nfrom dockitchen import step_api\nstep_api.run(lambda d, c: d + os.environ.get('ANTHROPIC_API_KEY', ''))\n"
    name = _step(tmp_path, monkeypatch, body)
    assert contract.check_step(name) == []


def test_a_step_that_reports_its_own_error_passes(tmp_path, monkeypatch):
    body = "from dockitchen import step_api\ndef fn(d, c):\n    raise ValueError('needs params.x')\nstep_api.run(fn)\n"
    name = _step(tmp_path, monkeypatch, body)
    assert contract.check_step(name) == []


def test_a_declared_secret_is_not_an_undeclared_read(tmp_path, monkeypatch):
    body = "import os\nfrom dockitchen import step_api\nstep_api.run(lambda d, c: d + os.environ.get('ANTHROPIC_API_KEY',''))\n"
    name = _step(tmp_path, monkeypatch, body, secrets=["ANTHROPIC_API_KEY"])
    assert contract.check_step(name) == []


def test_a_canary_in_the_output_is_reported(tmp_path, monkeypatch):
    """A step that finds the key some other way (here: its parent's environment via /proc is not portable, so the
    host is faked to leak) is caught by the canary scan."""
    from dockitchen.engine import step_host
    name = _step(tmp_path, monkeypatch, GOOD)
    real = step_host.minimal_env
    monkeypatch.setattr(step_host, "minimal_env", lambda secrets: {**real(secrets), "ANTHROPIC_API_KEY":
                                                                   os.environ["ANTHROPIC_API_KEY"]})
    body = "import os\nfrom dockitchen import step_api\nstep_api.run(lambda d, c: d + os.environ['ANTHROPIC_API_KEY'])\n"
    (tmp_path / name / f"{name}.py").write_text(body)
    problems = contract.check_step(name)
    assert len(problems) == 1 and "ANTHROPIC_API_KEY" in problems[0] and "secrets" in problems[0]
    assert "ANTHROPIC_API_KEY" not in os.environ or not os.environ["ANTHROPIC_API_KEY"].startswith("canary-")


def test_a_bad_findings_shape_fails(tmp_path, monkeypatch):
    body = textwrap.dedent("""
        from dockitchen import step_api
        def fn(doc, ctx):
            ctx.review({"reviewer": "r", "verdict": "v", "findings": [{"target": "p1"}]})
            return doc
        step_api.run(fn)
    """)
    name = _step(tmp_path, monkeypatch, body)
    assert any("did not return a result" in p for p in contract.check_step(name))


def test_an_unknown_plugin_is_one_problem(tmp_workspace):
    tmp_workspace()
    assert contract.check_step("nope")[0].startswith("step nope: no step plugin of that name")


def test_a_backend_with_a_bad_check_fails(monkeypatch):
    class Bad:
        def check(self):
            return "great"

        def complete(self, system, user, model, read_dirs=None):
            raise AssertionError

    registry.register_bundled("backend", "badcheck", Bad)
    monkeypatch.setitem(registry._bundled, ("backend", "badcheck"),
                        registry.Plugin("badcheck", "backend", 1, "entry-point:x", Bad))
    problems = contract.check_backend("badcheck")
    assert len(problems) == 1 and "check() must return (status, reason)" in problems[0]
    registry._bundled.pop(("backend", "badcheck"))


def test_a_destination_that_writes_on_dry_run_fails(monkeypatch):
    class Writer:
        name = "writer"

        def validate(self, settings):
            return []

        def preview(self, doc, settings):
            return ""

        def publish(self, doc, settings, dry_run=False):
            open("out.txt", "w").write("x")

    monkeypatch.setitem(registry._bundled, ("destination", "writer"),
                        registry.Plugin("writer", "destination", 1, "entry-point:x", Writer))
    problems = contract.check_destination("writer")
    assert len(problems) == 1 and "dry run must write nothing" in problems[0]


def test_cli_check_exit_codes(tmp_path, monkeypatch, capsys):
    name = _step(tmp_path, monkeypatch, GOOD, name="fine")
    assert cli.main(["plugin", "check", name]) == 0
    assert "ok" in capsys.readouterr().out
    bad = _step(tmp_path, monkeypatch, "print('x')\n", name="broken")
    assert cli.main(["plugin", "check", bad, "--kind", "step"]) == 1
    assert "did not return a result" in capsys.readouterr().out
    assert cli.main(["plugin", "check", "missing-one"]) == 1
    assert "no plugin of that name" in capsys.readouterr().out


def test_cli_check_covers_every_kind_with_the_name(capsys):
    assert cli.main(["plugin", "check", "fake"]) == 0
    assert cli.main(["plugin", "check", "fake", "--kind", "step"]) == 1
