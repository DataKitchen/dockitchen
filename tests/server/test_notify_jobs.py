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


def test_job_failed_notifies(served, sent):
    info = served()
    ex = _executor(info, "job_failed")
    job = ex.submit(quick("nosuchdoc"))["job"]
    assert _wait(lambda: sent)
    (event, payload, rules), = sent
    assert event == "job_failed" and [r.on for r in rules] == [("job_failed",)]
    text = payload["text"]
    assert "nosuchdoc" in text and "Aarthy" in text and "status of nosuchdoc" in text and "failed" in text
    assert "\n" not in text and "OPS_HOOK" not in text and "://" not in text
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
