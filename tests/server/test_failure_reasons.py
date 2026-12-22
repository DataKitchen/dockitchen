"""D1a (0.6): a job that fails or stops says why in words a writer can act on, from its own first error: the
`job_finished` line the pages show (beside the status, and on the canvas), and claude -p's error cut to its reason."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from dockitchen import jobs
from dockitchen.backends.claude_cli import _why
from dockitchen.server import executor
from dockitchen.server.busy import KEY_REFUSED, finished_line, plain_reason

CLAUDE_401 = json.dumps({"type": "result", "is_error": True, "api_error_status": 401, "terminal_reason": "api_error",
                         "result": "Invalid API key · Please run /login", "usage": {"input_tokens": 0},
                         "modelUsage": {}, "permission_denials": []})


@pytest.mark.parametrize("error", [
    f"claude -p failed (exit 1): {_why(CLAUDE_401, '')}",
    "call 2: Error code: 401 - {'type': 'error', 'error': {'type': 'authentication_error'}}",
    "OAuth token has expired", "Your credit balance is too low to access the Anthropic API"])
def test_a_refused_key_says_who_fixes_it(error):
    assert plain_reason(error) == KEY_REFUSED


def test_other_reasons():
    assert plain_reason("claude -p failed (exit 75): usage limit reached").startswith("the AI model is over its usage")
    assert plain_reason("call 1: call 2: the template has no step geo") == "the template has no step geo"
    assert plain_reason("") is None and plain_reason(None) is None
    assert len(plain_reason("x" * 900)) == 200


def test_claude_cli_failure_is_its_reason_not_the_usage_counters():
    assert _why(CLAUDE_401, "") == "Invalid API key · Please run /login (HTTP 401)"
    assert _why("", CLAUDE_401) == "Invalid API key · Please run /login (HTTP 401)"
    assert _why("not json", "boom on stderr") == "boom on stderr"
    assert _why(json.dumps({"usage": {}}), "") == json.dumps({"usage": {}})      # nothing to say: as it was


def test_finished_lines():
    assert finished_line("Bea", "Write it", "failed", KEY_REFUSED) == \
        f"Bea's Write it failed because {KEY_REFUSED}. The document is as it was before it"
    assert finished_line("Bea", "Write it", "stopped", KEY_REFUSED) == \
        f"Bea's Write it stopped because {KEY_REFUSED}. The document is as it was before it"
    assert finished_line("Bea", "Review", "stopped", None, unchanged=False) == \
        "Bea's Review stopped. Open the document to see where"
    assert finished_line("Bea", "Review", "done") == "Bea's Review finished: the document has a new draft"
    assert finished_line("Bea", "Review", "failed") == "Bea's Review failed: the document is as it was before it"


def _event(monkeypatch, tmp_path, status, job, result=None):
    seen = []
    monkeypatch.setattr(executor, "_publish", lambda type, **d: seen.append((type, d)))
    folder = tmp_path / "j1"
    folder.mkdir()
    if result is not None:
        (folder / "result.json").write_text(json.dumps(result))
    alerts = []
    me = SimpleNamespace(_job_json=lambda _id: job, _folder=lambda _id: folder, cfg=SimpleNamespace(instance="team"),
                         _alert=lambda event, text: alerts.append((event, text)))
    executor.Executor._finished_event(me, status, "doc", "j1", "draft", "Bea")
    assert seen and seen[0][0] == "job_finished"
    return {**seen[0][1], "alerts": alerts}


def test_a_stopped_draft_says_why_not_finished(monkeypatch, tmp_path):
    """This morning's failure: the job 'ended' done with code 1 (a STOP on backend-error) and the page said it
    finished with a new draft."""
    d = _event(monkeypatch, tmp_path, "done", {"status": "done", "code": 1},
               {"code": 1, "stop": {"step": "s1", "reason": "backend-error",
                                    "detail": f"claude -p failed (exit 1): {_why(CLAUDE_401, '')}"}})
    assert d["stopped"] is True and d["reason"] == KEY_REFUSED and d["status"] == "done"
    assert d["line"] == f"Bea's {jobs.label('draft')} stopped because {KEY_REFUSED}. The document is as it was before it"
    assert [e for e, _ in d["alerts"]] == ["job_failed"] and "(asked by Bea) stopped: the AI model refused" in d["alerts"][0][1]


def test_a_failed_job_uses_its_own_error(monkeypatch, tmp_path):
    d = _event(monkeypatch, tmp_path, "failed", {"status": "failed", "error": "call 2: the brief is empty"})
    assert d["reason"] == "the brief is empty" and "failed because the brief is empty." in d["line"]


def test_a_done_job_is_unchanged(monkeypatch, tmp_path):
    d = _event(monkeypatch, tmp_path, "done", {"status": "done", "code": 0})
    assert d["stopped"] is False and d["reason"] is None and d["line"].endswith("finished: the document has a new draft")
    assert d["alerts"] == []


# ---------- the server checks its own model credential (housekeeping: at start, then daily) ----------

import dataclasses  # noqa: E402
import datetime as dt  # noqa: E402
import subprocess  # noqa: E402
import urllib.error  # noqa: E402

from dockitchen.server import housekeeping, settings_models  # noqa: E402
from dockitchen.server.config import ModelSetting, ServerConfig  # noqa: E402
from dockitchen.server.settings_models import check_model_credential as REAL_CHECK  # noqa: E402  (conftest stubs it)


def _cfg(tmp_path, backend="claude-cli", **models):
    return ServerConfig(state_dir=tmp_path / "state", workspace=tmp_path / "ws", single_user=True,
                        public_url="http://127.0.0.1:8765", models=ModelSetting(backend=backend, **models),
                        notify=({"on": ["subscription_expiring"], "kind": "slack", "secret": "OPS_HOOK"},))


def _claude(stdout, rc=1):
    return lambda cmd, **kw: subprocess.CompletedProcess(cmd, rc, stdout=stdout, stderr="")


def test_a_refused_claude_token_is_a_problem_and_an_answer_is_not(tmp_path):
    cfg = _cfg(tmp_path)
    assert settings_models.credential_problem(cfg, run=_claude(CLAUDE_401)) is not None
    assert settings_models.credential_problem(cfg, run=_claude(json.dumps({"is_error": False, "result": "OK"}), 0)) is None

    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 60)
    assert settings_models.credential_problem(cfg, run=slow) is None            # a slow answer is not a refusal
    assert settings_models.credential_problem(_cfg(tmp_path, backend="fake")) is None


def test_a_refused_anthropic_key(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000")

    def refuse(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)
    assert settings_models.credential_problem(_cfg(tmp_path, backend="anthropic"), opener=refuse)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert settings_models.credential_problem(_cfg(tmp_path, backend="anthropic")) == \
        "no Anthropic API key is set on the server"


def test_the_alert_goes_to_the_subscription_rules_and_names_no_secret(tmp_path, monkeypatch):
    sent = []
    from dockitchen import notify
    monkeypatch.setattr(notify, "send_to", lambda rules, event, payload: sent.append((event, payload)) or [])
    monkeypatch.setattr(settings_models, "credential_problem", lambda cfg: "Invalid API key sk-ant-abc123 · run /login")
    REAL_CHECK(None, dt.datetime.now(dt.UTC), dataclasses.replace(_cfg(tmp_path), instance="team"))
    assert [e for e, _ in sent] == ["subscription_expiring"]
    text = sent[0][1]["text"]
    assert text.startswith(f"DocKitchen team: {KEY_REFUSED}.") and "Write it" in text
    assert "sk-ant-abc123" not in text and "Invalid API key *** · run /login" in text
    monkeypatch.setattr(settings_models, "credential_problem", lambda cfg: None)
    REAL_CHECK(None, dt.datetime.now(dt.UTC), _cfg(tmp_path))
    assert len(sent) == 1                                                       # it works: nothing sent


def test_housekeeping_runs_the_check(monkeypatch):
    ran = []
    monkeypatch.setattr(settings_models, "check_model_credential", lambda s, now, cfg: ran.append(cfg))
    assert housekeeping._check_model_credential in housekeeping.JOBS
    housekeeping._check_model_credential(None, None, "cfg")
    assert ran == ["cfg"]
