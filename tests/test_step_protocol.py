"""The step subprocess protocol (Step 2.2b Task 6): a `plugin` step runs a manifest's command as a subprocess that
speaks JSON lines; model calls come back through the engine. The echo step (tests/fixtures/steps) is a real
subprocess."""
import json
import os
import shutil
import sys
from pathlib import Path

import pytest
import yaml

from dockitchen import workspace
from dockitchen.backends.fake import FakeBackend
from dockitchen.engine import step_host
from dockitchen.engine.runner import run_step, step_inputs
from dockitchen.engine.steps import validate
from dockitchen.engine.store import commit_run, latest_run, new_run
from dockitchen.plugins import registry
from engine_helpers import SAMPLE, add

pytestmark = pytest.mark.usefixtures("engine_env")
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "steps"
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups and signals")


@pytest.fixture
def echo(tmp_path):
    """A copy of the echo plugin, registered in the workspace's `plugins:` map; returns its manifest path."""
    d = tmp_path / "echo-plugin"
    shutil.copytree(FIXTURE, d)
    _register(d / "plugin.yaml")
    return d / "plugin.yaml"


def _register(manifest: Path, name: str = "echo") -> None:
    f = Path(os.environ["DOCKITCHEN_WORKSPACE"]) / workspace.FILE
    data = yaml.safe_load(f.read_text())
    data.setdefault("plugins", {})[name] = str(manifest)
    f.write_text(yaml.safe_dump(data, sort_keys=False))
    workspace._load.cache_clear()


def _set(manifest: Path, **kw) -> None:
    data = yaml.safe_load(manifest.read_text())
    data.update(kw)
    manifest.write_text(yaml.safe_dump(data, sort_keys=False))


@pytest.fixture
def doc(tmp_doc):
    add(tmp_doc, "s001", after="seed", action="draft")
    run = new_run(tmp_doc, "s001")
    (run / "document.md").write_text(SAMPLE)
    commit_run(tmp_doc, "s001", run, {})
    return tmp_doc


def _plugin_step(doc, mode="ok", **kw):
    params = {"mode": mode} if mode != "ok" else None
    extra = {"params": params} if params else {}
    return add(doc, "s002", after="s001", action="plugin", plugin="echo", extra=extra, **kw)


def test_plugin_step_needs_a_plugin_name():
    from dockitchen.engine.steps import Step
    assert any("plugin" in e for e in validate(Step(id="s002", after="s001", action="plugin")))
    assert validate(Step(id="s002", after="s001", action="plugin", plugin="echo")) == []


def test_happy_path_records_everything(doc, echo):
    _plugin_step(doc)
    be = FakeBackend(["hi there"])
    r = run_step(doc, "s002", be)
    assert r.stop is None, r.stop
    assert r.calls == 1 and be.calls[0][:2] == ("You echo.", "Say hi.")
    assert latest_run(doc, "s002") == r.run_dir
    text = (r.run_dir / "document.md").read_text()
    assert "YOUR PARTNER’S CSV ARRIVED BROKEN" in text and "<!-- p:p1 -->" in text
    findings = json.loads((r.run_dir / "findings.json").read_text())
    assert findings == [{"reviewer": "echo", "verdict": "fine", "findings": [
        {"target": "p1", "severity": "low", "quote": "CSV", "issue": "shouting", "suggestion": "whisper"}]}]
    assert (r.run_dir / "variants" / "short.md").read_text().startswith("<!-- t -->\n# PROFILE A TABLE")
    assert (r.run_dir / "echo.txt").read_text() == "made by echo\n"
    call = (r.run_dir / "call.md").read_text()
    assert f"plugin echo workspace:{echo}" in call
    assert f"code {step_inputs(doc, 's002')['code']}" in call
    assert "call 1: backend fake" in call and "  model: claude-sonnet-5-5" in call
    assert "log:\n  echo: starting\n  model said: hi there\n" in call
    assert "assets: echo.txt" in call and "variants: short" in call and "findings: 1 review(s)" in call
    assert "a stray print goes to stderr" not in call
    inputs = yaml.safe_load((r.run_dir / "inputs.yaml").read_text())
    assert set(inputs) >= {"step", "parent", "code"} and inputs == step_inputs(doc, "s002")


def test_step_model_is_the_explicit_model(doc, echo):
    _plugin_step(doc, model="claude-haiku-5-5")
    be = FakeBackend(["ok"])
    assert run_step(doc, "s002", be).stop is None
    assert be.calls[0][2] == "claude-haiku-5-5"


def test_backend_error_on_a_model_callback_stops(doc, echo):
    _plugin_step(doc)
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is not None and r.stop.reason == "backend-error"
    assert "ran out of responses" in r.stop.detail
    assert latest_run(doc, "s002") is None


def test_declared_secret_visible_undeclared_not(doc, echo, monkeypatch):
    monkeypatch.setenv("ECHO_TOKEN", "e-123")
    monkeypatch.setenv("OTHER_TOKEN", "o-456")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-never")
    _plugin_step(doc, mode="secrets")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None, r.stop
    call = (r.run_dir / "call.md").read_text()
    assert "ECHO_TOKEN=e-123" in call
    assert "OTHER_TOKEN=unset" in call and "ANTHROPIC_API_KEY=unset" in call
    assert "refused:" in call and "OTHER_TOKEN" in call.split("refused:")[1]


def test_junk_stdout_stops_with_plugin_name_and_stderr_tail(doc, echo):
    _plugin_step(doc, mode="junk")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is not None and r.stop.reason == "python-error"
    assert "plugin echo" in r.stop.detail and "not a JSON" in r.stop.detail
    assert "junk mode writes to stdout" in r.stop.detail
    assert latest_run(doc, "s002") is None


def test_nonzero_exit_without_result_stops(doc, echo):
    _plugin_step(doc, mode="exit")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is not None and r.stop.reason == "python-error"
    assert "plugin echo" in r.stop.detail and "code 3" in r.stop.detail
    assert "about to exit with code 3" in r.stop.detail
    assert latest_run(doc, "s002") is None
    assert "STOPPED: python-error" in (r.run_dir / "call.md").read_text()


@posix_only
def test_hang_is_killed_at_the_plugin_timeout(doc, echo):
    import time
    _set(echo, timeout=1)
    _plugin_step(doc, mode="hang")
    t0 = time.monotonic()
    r = run_step(doc, "s002", FakeBackend([]))
    assert time.monotonic() - t0 < 15
    assert r.stop is not None and r.stop.reason == "python-error"
    assert "plugin echo" in r.stop.detail and "timed out after 1 s" in r.stop.detail
    assert "hanging" in r.stop.detail
    assert latest_run(doc, "s002") is None


def test_rerun_with_unchanged_inputs_is_not_stale_and_manifest_change_is(doc, echo):
    _plugin_step(doc)
    r = run_step(doc, "s002", FakeBackend(["hi"]))
    assert r.stop is None
    recorded = yaml.safe_load((r.run_dir / "inputs.yaml").read_text())
    assert step_inputs(doc, "s002") == recorded
    _set(echo, description="changed")
    assert step_inputs(doc, "s002")["code"] != recorded["code"]


def test_files_entry_change_is_stale(doc, echo):
    _plugin_step(doc)
    before = step_inputs(doc, "s002")["code"]
    p = echo.parent / "echo_step.py"
    p.write_text(p.read_text() + "\n# changed\n")
    assert step_inputs(doc, "s002")["code"] != before


def test_non_reproducible_reuses_the_prior_run(doc, echo):
    _set(echo, reproducible=False)
    _plugin_step(doc)
    first = run_step(doc, "s002", FakeBackend(["hi"]))
    assert first.stop is None
    second = run_step(doc, "s002", FakeBackend([]))
    assert second.stop is None and second.calls == 0
    assert f"reused run {first.run_dir.name}" in (second.run_dir / "call.md").read_text()
    fresh = run_step(doc, "s002", FakeBackend(["again"]), fresh=True)
    assert fresh.stop is None and fresh.calls == 1


def test_unknown_plugin_stops(doc):
    add(doc, "s002", after="s001", action="plugin", plugin="nope")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is not None and r.stop.reason == "python-error" and "nope" in r.stop.detail


# -- the host on its own (what the runner and the contract checks call) -------------------------------------------

def _job(tmp_path, **kw):
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)
    return {"document": "# T\n\nhello\n", "target": None, "note": "", "params": {}, "sources": {},
            "run_dir": str(run_dir), "doc_root": str(tmp_path), **kw}


def test_run_plugin_step_directly(tmp_path):
    manifest = {**yaml.safe_load((FIXTURE / "plugin.yaml").read_text()), "_path": str(FIXTURE / "plugin.yaml")}
    seen = []

    def model_cb(role, system, user, model):
        seen.append((role, system, user, model))
        return "pong"

    res = step_host.run_plugin_step(manifest, _job(tmp_path), model_cb=model_cb, timeout=30)
    assert res.ok, res.error
    assert res.document == "# T\n\nHELLO\n"
    assert seen == [("writer", "You echo.", "Say hi.", None)]
    assert res.logs == ["echo: starting", "model said: pong"]
    assert res.assets == ["echo.txt"] and list(res.variants) == ["short"]
    assert "a stray print goes to stderr" in "\n".join(res.stderr_tail)


def test_model_error_goes_back_to_the_step(tmp_path):
    manifest = {**yaml.safe_load((FIXTURE / "plugin.yaml").read_text()), "_path": str(FIXTURE / "plugin.yaml")}

    def model_cb(role, system, user, model):
        raise step_host.ModelError("no such role")

    res = step_host.run_plugin_step(manifest, _job(tmp_path), model_cb=model_cb, timeout=30)
    assert not res.ok and "no such role" in res.error      # step_api raised it in the step, which reported an error


def test_protocol_errors(tmp_path):
    script = tmp_path / "bad.py"
    cases = {
        'print(json.dumps({"type": "nope"}))': "unknown message type",
        'print(json.dumps({"type": "log"}))': "missing message",
        'print(json.dumps({"type": "asset", "path": "../x"}))': "inside the run folder",
        'print(json.dumps({"type": "variant", "name": "A B", "document": "x"}))': "name",
        'print(json.dumps({"type": "review", "findings": {"reviewer": "x"}}))': "findings",
        'print(json.dumps({"type": "result", "document": "x"})); print(json.dumps({"type": "log", "message": "late"}))':
            "after its result",
        'pass': "without a result",
    }
    for body, want in cases.items():
        script.write_text("import json, sys\nsys.stdin.readline()\n" + body + "\n")
        manifest = {"name": "bad", "api_version": 1, "kind": "step", "command": ["{python}", str(script)]}
        res = step_host.run_plugin_step(manifest, _job(tmp_path), model_cb=lambda *a: "", timeout=30)
        assert not res.ok and want in res.error, (body, res.error)


def test_command_paths_resolve_against_the_manifest_folder():
    m = {"name": "x", "api_version": 1, "kind": "step", "command": ["{python}", "echo_step.py", "-v"],
         "_path": str(FIXTURE / "plugin.yaml")}
    assert step_host.command(m) == [sys.executable, str(FIXTURE / "echo_step.py"), "-v"]


def test_manifest_of_a_step_needs_a_command(tmp_path):
    bad = tmp_path / "plugin.yaml"
    bad.write_text("name: x\napi_version: 1\nkind: step\n")
    _register(bad, "x")
    with pytest.raises(registry.PluginError, match="command"):
        registry.find("step", "x")


def test_minimal_env(monkeypatch):
    monkeypatch.setenv("ECHO_TOKEN", "e")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk")
    monkeypatch.setenv("SOMETHING_ELSE", "x")
    env = step_host.minimal_env(["ECHO_TOKEN", "MISSING_TOKEN"])
    assert env["ECHO_TOKEN"] == "e" and "MISSING_TOKEN" not in env
    assert "ANTHROPIC_API_KEY" not in env and "SOMETHING_ELSE" not in env
    assert set(env) <= {"PATH", "HOME", "LANG", "TMPDIR", "SYSTEMROOT", "ECHO_TOKEN"}


def test_step_api_is_stdlib_only():
    import subprocess
    code = ("import sys, dockitchen.step_api; "
            "bad = sorted(m for m in sys.modules if m.startswith('dockitchen.') and m != 'dockitchen.step_api' "
            "or m == 'yaml'); print(bad)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"


def test_message_schema_is_published():
    data = json.loads((registry.SCHEMAS / "step-message.schema.json").read_text())
    assert {"job", "log", "model", "model_result", "model_error", "asset", "review", "variant", "result",
            "error"} <= set(data["$defs"])


@posix_only
def test_a_step_that_never_reads_a_large_job_still_times_out(tmp_path):
    import time
    script = tmp_path / "deaf.py"
    script.write_text("import time\ntime.sleep(60)\n")
    manifest = {"name": "deaf", "api_version": 1, "kind": "step", "command": ["{python}", str(script)], "timeout": 1}
    t0 = time.monotonic()
    res = step_host.run_plugin_step(manifest, _job(tmp_path, document="x" * 2_000_000), model_cb=lambda *a: "")
    assert time.monotonic() - t0 < 10 and "timed out after 1 s" in res.error


@posix_only
def test_a_step_that_never_reads_a_large_model_answer_still_times_out(tmp_path):
    import time
    script = tmp_path / "busy.py"
    script.write_text("import json, sys, time\nsys.stdin.readline()\n"
                      "print(json.dumps({'type': 'model', 'id': 1, 'role': 'writer', 'system': 's', 'user': 'u'}),"
                      " flush=True)\ntime.sleep(60)\n")
    manifest = {"name": "busy", "api_version": 1, "kind": "step", "command": ["{python}", str(script)], "timeout": 2}
    t0 = time.monotonic()
    res = step_host.run_plugin_step(manifest, _job(tmp_path), model_cb=lambda *a: "y" * 2_000_000)
    assert time.monotonic() - t0 < 8 and "timed out after 2 s" in res.error


@posix_only
def test_a_child_holding_stdout_does_not_spoil_a_result(tmp_path):
    import time
    script = tmp_path / "parent.py"
    script.write_text("import json, subprocess, sys\nsys.stdin.readline()\n"
                      "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                      "print(json.dumps({'type': 'result', 'document': 'done'}), flush=True)\n")
    manifest = {"name": "parent", "api_version": 1, "kind": "step", "command": ["{python}", str(script)],
                "timeout": 10}
    t0 = time.monotonic()
    res = step_host.run_plugin_step(manifest, _job(tmp_path), model_cb=lambda *a: "")
    assert res.ok and res.document == "done", res.error
    assert time.monotonic() - t0 < 5


def test_step_secrets_narrow_the_manifest(doc, echo, monkeypatch):
    monkeypatch.setenv("ECHO_TOKEN", "e-123")
    monkeypatch.setenv("OTHER_TOKEN", "o-456")
    _set(echo, secrets=["ECHO_TOKEN", "OTHER_TOKEN"])
    add(doc, "s002", after="s001", action="plugin", plugin="echo",
        extra={"params": {"mode": "secrets"}, "secrets": ["ECHO_TOKEN"]})
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None, r.stop
    call = (r.run_dir / "call.md").read_text()
    assert "ECHO_TOKEN=e-123" in call and "OTHER_TOKEN=unset" in call


def test_step_secrets_never_widen_the_manifest(doc, echo, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-never")
    add(doc, "s002", after="s001", action="plugin", plugin="echo",
        extra={"params": {"mode": "secrets"}, "secrets": ["ECHO_TOKEN", "ANTHROPIC_API_KEY"]})
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is not None and r.stop.reason == "python-error"
    assert "ANTHROPIC_API_KEY" in r.stop.detail and "does not declare" in r.stop.detail
    assert latest_run(doc, "s002") is None


def test_a_source_change_makes_a_plugin_step_stale(doc, echo):
    from dockitchen.engine.config import doc_paths
    src = doc_paths(doc).root / "sources"
    src.mkdir()
    (src / "data.csv").write_text("a,b\n")
    _plugin_step(doc)
    r = run_step(doc, "s002", FakeBackend(["hi"]))
    assert r.stop is None
    recorded = yaml.safe_load((r.run_dir / "inputs.yaml").read_text())
    assert "sources" in recorded and step_inputs(doc, "s002") == recorded
    (src / "data.csv").write_text("a,b\n1,2\n")
    assert step_inputs(doc, "s002")["sources"] != recorded["sources"]
    assert "sources" not in step_inputs(doc, "s001")          # other actions get no new key


def test_non_reproducible_step_reruns_after_a_source_change(doc, echo):
    from dockitchen.engine.config import doc_paths
    src = doc_paths(doc).root / "sources"
    src.mkdir()
    (src / "data.csv").write_text("a,b\n")
    _set(echo, reproducible=False)
    _plugin_step(doc)
    assert run_step(doc, "s002", FakeBackend(["hi"])).stop is None
    (src / "data.csv").write_text("a,b\n1,2\n")
    again = run_step(doc, "s002", FakeBackend(["again"]))
    assert again.stop is None and again.calls == 1
    assert "sources changed, re-ran" in (again.run_dir / "call.md").read_text()


@pytest.mark.parametrize("name", ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"])
def test_a_step_may_not_declare_a_backend_key_as_a_secret(name):
    """I4 / Minor 1: steps never see backend keys, so a manifest that declares one is refused."""
    problems = registry.step_manifest_problems({"command": ["x"], "secrets": ["ECHO_TOKEN", name]})
    assert problems and name in problems[0] and "backend key" in problems[0]
    assert registry.step_manifest_problems({"command": ["x"], "secrets": ["ECHO_TOKEN"]}) == []


def test_the_writer_thread_ends_after_a_step_that_fails(tmp_path):
    """T6-1: a step killed before its result leaves no stdin writer thread blocked on its queue (the long-lived
    server would otherwise leak one thread per failed step)."""
    import threading
    import time
    script = tmp_path / "quits.py"
    script.write_text("import sys\nsys.stdin.readline()\nsys.exit(4)\n")
    manifest = {"name": "quits", "api_version": 1, "kind": "step", "command": ["{python}", str(script)]}
    before = {t.ident for t in threading.enumerate()}
    for _ in range(3):
        res = step_host.run_plugin_step(manifest, _job(tmp_path), model_cb=lambda *a: "", timeout=30)
        assert not res.ok and "without a result" in res.error
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        left = [t for t in threading.enumerate() if t.ident not in before and t.is_alive()]
        if not left:
            break
        time.sleep(0.05)
    assert left == [], left
