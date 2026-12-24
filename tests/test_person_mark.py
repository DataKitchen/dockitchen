"""0.6.2 review: a person's mark on a publish job comes only from an explicit `person` flag that the app's Publish box
and Unpublish set, stored in job.json. Approving code and running a refused job again ("Trust: approve and run again")
re-uses the stored flag, so an agent's draft publish never turns into a live one because a person pressed a button."""
from __future__ import annotations

import json
from pathlib import Path

from dockitchen import jobs
from dockitchen.app import bridge
from dockitchen.app.api import trust as trust_api
from dockitchen.identity import Requester

APP = Requester("aarthy", "Aarthy", "aarthy@example.com", "app")


def _req(person=False, tool="publish"):
    return jobs.JobRequest(tool=tool, doc=None, calls=[["publish", "alpha", "s001", "--to=web"]], files={},
                           requester=APP, backend="", estimate_calls=0, person=person)


def test_job_json_records_person_only_when_set(tmp_path):
    agent = jobs.enqueue(tmp_path, _req())
    person = jobs.enqueue(tmp_path, _req(person=True))
    other = jobs.enqueue(tmp_path, _req(person=True, tool="rebuild"))
    load = lambda j: json.loads((tmp_path / jobs.DIR / j / "job.json").read_text())      # noqa: E731
    assert "person" not in load(agent)
    assert load(person)["person"] is True
    assert "person" not in load(other)              # only a publish or unpublish carries the mark


def _stored(tmp_path: Path, job: dict) -> str:
    d = tmp_path / jobs.DIR / "j1"
    (d / "files").mkdir(parents=True)
    (d / "job.json").write_text(json.dumps({"id": "j1", "status": "done", "calls": [["publish", "alpha"]], **job}))
    return "j1"


def _restart(tmp_path, monkeypatch, job: dict) -> dict:
    seen = {}
    monkeypatch.setattr(trust_api, "_ended", lambda job_id, root: True)
    monkeypatch.setattr(trust_api, "_undo", lambda root, job: None)
    monkeypatch.setattr(jobs, "_live_on", lambda d, doc: None)

    def start_job(tool, doc, calls, files=None, estimate_calls=None, stop_on=2, person=False):
        seen.update(tool=tool, person=person)
        return {"job": "j2"}
    monkeypatch.setattr(bridge, "start_job", start_job)
    trust_api._restart(tmp_path, _stored(tmp_path, job))
    return seen


def test_run_again_keeps_an_agents_publish_an_agents(tmp_path, monkeypatch):
    seen = _restart(tmp_path, monkeypatch, {"tool": "publish", "doc": "alpha",
                                            "requester": {"via": "mcp", "user_id": "bot"}})
    assert seen == {"tool": "publish", "person": False}


def test_run_again_keeps_a_persons_publish_a_persons(tmp_path, monkeypatch):
    seen = _restart(tmp_path, monkeypatch, {"tool": "publish", "doc": "alpha", "person": True})
    assert seen == {"tool": "publish", "person": True}
