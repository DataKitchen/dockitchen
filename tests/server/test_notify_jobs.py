"""Step 2.6 M2, Task 38 (reduced): a server tells its `notify:` rules when a job fails and when one has waited over an hour
in the queue (once per job, and not again after a restart). The text names the document, the kind of job, who asked and, for
a failure, the first line of the error; it carries no secret, token or prompt."""
from __future__ import annotations

import dataclasses
import datetime as dt
import time

import pytest
from dockitchen import notify
from dockitchen.server import executor as executor_mod

from .test_executor import ME, quick, req


def _rule(event: str) -> dict:
    return {"on": [event], "kind": "slack", "secret": "OPS_HOOK"}


@pytest.fixture
def sent(monkeypatch):
    got = []
    monkeypatch.setattr(notify, "send_to", lambda rules, event, payload: got.append((event, payload, rules)) or [])
    return got


def _wait(cond, timeout=30):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def _executor(info, *events):
    ex = info["app"].state.executor
    ex.cfg = dataclasses.replace(ex.cfg, notify=tuple(_rule(e) for e in events))
    return ex


def test_job_failed_notifies(served, sent, monkeypatch):
    monkeypatch.setenv("OPS_HOOK", "https://hooks.example.com/services/T0SECRET")
    info = served()
    ex = _executor(info, "job_failed")
    job = ex.submit(quick("nosuchdoc"))["job"]
    assert _wait(lambda: sent)
    (event, payload, rules), = sent
    assert event == "job_failed" and [r.on for r in rules] == [("job_failed",)]
    text = payload["text"]
    assert "nosuchdoc" in text and "Aarthy" in text and "status of nosuchdoc" in text and "failed" in text
    assert "\n" not in text and "://" not in text
    assert "hooks.example.com" not in text and "T0SECRET" not in text      # the rule's URL is never in a message
    assert ex.view(job)["status"] == "failed"
    time.sleep(1.5)
    assert len(sent) == 1                                   # settled once, told once


def test_job_waiting_notifies_once(served, sent):
    info = served()
    ex = _executor(info, "job_waiting")
    real = dt.datetime.now(dt.timezone.utc)
    ex.clock = lambda: real
    ex.pause("claude-cli", real + dt.timedelta(days=30))    # nothing is claimed: the job stays queued
    job = ex.submit(req("alpha", requester=ME))["job"]
    ex.tick()
    assert sent == []                                       # just queued
    ex.clock = lambda: real + dt.timedelta(minutes=59)
    ex.tick()
    assert sent == []
    ex.clock = lambda: real + dt.timedelta(minutes=61)
    ex.tick()
    assert _wait(lambda: len(sent) == 1)
    event, payload, _ = sent[0]
    assert event == "job_waiting" and "alpha" in payload["text"] and "Aarthy" in payload["text"]
    ex.clock = lambda: real + dt.timedelta(hours=5)
    for _ in range(3):
        ex.tick()
    # a restart: a new executor over the same state does not tell again
    fresh = executor_mod.Executor(ex.engine, ex.root, ex.cfg, ex.backend_kind, clock=ex.clock)
    fresh.tick()
    time.sleep(1.0)
    assert len(sent) == 1
    ex.cancel(job, ME)


def test_alert_errors_never_break_settling(served, sent, monkeypatch):
    info = served()
    ex = _executor(info, "job_failed")
    monkeypatch.setattr(notify, "scrub_error", lambda text: (_ for _ in ()).throw(RuntimeError("scrub")))
    job = ex.submit(quick("nosuchdoc"))["job"]
    assert _wait(lambda: ex.view(job)["status"] == "failed")
    ex._failed_alert(job, "nosuchdoc", job, "status", "Aarthy")        # raises nothing
    assert sent == []


def test_one_job_failing_to_mark_skips_only_that_job(served, sent, monkeypatch, caplog):
    from pathlib import Path
    info = served()
    ex = _executor(info, "job_waiting")
    real = dt.datetime.now(dt.timezone.utc)
    ex.clock = lambda: real
    ex.pause("claude-cli", real + dt.timedelta(days=30))
    a = ex.submit(req("alpha", requester=ME))["job"]
    b = ex.submit(req("beta", requester=ME))["job"]
    orig = Path.write_text

    def write_text(self, *args, **kw):
        if self.name == executor_mod.WAITING_MARK and self.parent.name == a:
            raise OSError("disk")
        return orig(self, *args, **kw)
    monkeypatch.setattr(Path, "write_text", write_text)
    ex.clock = lambda: real + dt.timedelta(hours=2)
    for _ in range(3):
        ex.tick()
    assert _wait(lambda: len(sent) == 1) and "beta" in sent[0][1]["text"]
    assert [r.message for r in caplog.records if "not sent" in r.message and a in r.message].__len__() == 1
    assert not any(r.exc_info for r in caplog.records if "job_waiting" in r.message)
    ex.cancel(a, ME)
    ex.cancel(b, ME)


def test_job_failed_through_a_bare_on_rule(served, sent, monkeypatch):
    """0.5.1: a rule written with `on:` unquoted (YAML 1.1 reads the key as true) still alerts."""
    import yaml
    monkeypatch.setenv("SLACK_HOOK", "https://hooks.example.com/services/T0SECRET")
    info = served()
    ex = info["app"].state.executor
    rules = yaml.safe_load("- on: [job_failed]\n  kind: slack\n  secret: SLACK_HOOK\n")
    assert True in rules[0]
    ex.cfg = dataclasses.replace(ex.cfg, notify=tuple(rules))
    ex.submit(quick("nosuchdoc"))
    assert _wait(lambda: sent)
    (event, _payload, got), = sent
    assert event == "job_failed" and got == (notify.Rule(on=("job_failed",), kind="slack", secret="SLACK_HOOK"),)
