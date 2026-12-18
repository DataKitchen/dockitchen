"""Step 2.6 M0, Task 7: per-job identity. Every job, and its git commit, records who asked for it."""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path

import pytest
import yaml

import json_cases
from dockitchen import gitsync, jobs, mcp_tools
from dockitchen.app import bridge
from dockitchen.identity import Requester

REVISED = "# A title\n\n## Intro\n\nFewer words.\n\n## FAQ\n\nA question.\n"


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def ws(tmp_path, monkeypatch):
    f = json_cases.build(tmp_path)
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    return f


def wait(job_id: str, root: Path, timeout: float = 120) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        st = jobs.status(job_id, root)
        if st["status"] != "running":
            return st
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} still running: {jobs.status(job_id, root)}")


def auto_sync(ws, tmp_path) -> None:
    """`git.sync: auto`, so every call of a job commits its own paths (as in test_jobs.py)."""
    (ws.root / ".gitignore").write_text("docs/*/.state/\ndocs/*/current.*\ndocs/*/graph.md\n")
    wsfile = ws.root / "dockitchen.workspace.yaml"
    wsfile.write_text(yaml.safe_dump({**yaml.safe_load(wsfile.read_text()), "git": {"sync": "auto"}}))
    git(ws.root, "commit", "-qam", "auto")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    git(ws.root, "remote", "add", "origin", str(origin))
    git(ws.root, "push", "-q", "-u", "origin", "main")


def second_doc(ws) -> None:
    json_cases._must(["new", "beta", "--template", "post", "--input", "title=B", "--input", "audience=x"],
                     ws.env, ws.root)
    json_cases.add_step(ws, "s001", doc="beta", after="seed", action="draft", persona="writers/house",
                        body="Draft it.\n")
    ws.responses.write_text(json.dumps([f"<text>{json_cases.DRAFT}</text>"]))
    json_cases._must(["run", "beta", "s001", "--no-review", "--no-steps"], ws.env, ws.root)
    git(ws.root, "add", "-A")
    git(ws.root, "commit", "-qm", "beta")


A = Requester("alice", "Alice Ng", "alice@example.com", "mcp")
B = Requester("bob", "Bob Roy", "bob@example.com", "mcp")


def test_two_requesters_each_author_their_steps(ws, tmp_path):
    second_doc(ws)
    auto_sync(ws, tmp_path)
    ws.responses.write_text(json.dumps([f"<text>{REVISED}</text>"] * 2))
    started = {}

    def go(who, doc):
        started[who.user_id] = jobs.start(
            ws.root, "revise", doc, [["add", doc, "revise", "--body", "Shorter."],
                                      ["run", doc, "{step}", "--no-review", "--no-steps"]], requester=who)

    ts = [threading.Thread(target=go, args=(A, "alpha")), threading.Thread(target=go, args=(B, "beta"))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    for who, doc in ((A, "alpha"), (B, "beta")):
        st = wait(started[who.user_id]["job"], ws.root)
        assert st["status"] == "done", (st, jobs.result(started[who.user_id]["job"], ws.root))
        assert st["step"].endswith("-" + who.user_id), st["step"]
        assert git(ws.root, "log", "-1", "--format=%an %ae", "--", f"docs/{doc}").strip() == f"{who.name} {who.email}"
        trailers = [ln for ln in git(ws.root, "log", "-1", "--format=%B", "--", f"docs/{doc}").splitlines() if ln]
        assert trailers[-1] == f"Requested-by: {who.name} <{who.email}> (mcp)"


def test_server_env_untouched(ws):
    before = dict(os.environ)
    ws.responses.write_text(json.dumps([f"<text>{REVISED}</text>"]))
    st = jobs.start(ws.root, "status", "alpha", [["status", "alpha"]], requester=A)
    wait(st["job"], ws.root)
    mcp_tools.run_sync(["status", "alpha"], ws.root, {}, requester=A)
    assert dict(os.environ) == before
    for k in A.worker_env():
        if k not in before:
            assert k not in os.environ


@pytest.mark.parametrize("name,email", [("Eve\nRequested-by: Chris", "e@x.io"), ("Eve", "e\r@x.io"),
                                         ("Eve\x7f", "e@x.io"), ("Eve", "e@@x.io"), ("Eve", "nobody")])
def test_newline_in_name_refused(name, email):
    with pytest.raises(ValueError):
        Requester("eve", name, email, "app")


def test_user_id_must_be_normalized():
    with pytest.raises(ValueError):
        Requester("Eve.1", "Eve", "e@x.io", "app")


def test_requested_by_env_with_newline_refused_at_commit(ws, monkeypatch):
    (ws.root / "docs" / "alpha" / "note.txt").write_text("x\n")
    head = git(ws.root, "rev-parse", "HEAD")
    monkeypatch.setenv("DOCKITCHEN_REQUESTED_BY", "Eve\nRequested-by: Chris")
    with pytest.raises(ValueError):
        gitsync.commit(ws.root, ["docs/alpha/note.txt"], "msg")
    assert git(ws.root, "rev-parse", "HEAD") == head
    assert "Chris" not in git(ws.root, "log", "--format=%B")


def test_job_json_records_requester(ws):
    st = jobs.start(ws.root, "status", "alpha", [["status", "alpha"]], requester=A)
    wait(st["job"], ws.root)
    rec = json.loads((ws.root / jobs.DIR / st["job"] / "job.json").read_text())
    assert rec["requester"] == {"user_id": "alice", "name": "Alice Ng", "email": "alice@example.com", "via": "mcp"}
    st2 = jobs.start(ws.root, "status", "alpha", [["status", "alpha"]])
    wait(st2["job"], ws.root)
    assert "requester" not in json.loads((ws.root / jobs.DIR / st2["job"] / "job.json").read_text())


def test_app_job_carries_requester(ws, tmp_path):
    auto_sync(ws, tmp_path)
    ws.responses.write_text(json.dumps([f"<text>{REVISED}</text>"]))
    bridge.set_root(ws.root)
    app_user = Requester("carol", "Carol Wu", "carol@example.com", "app")
    tok = bridge.current_requester.set(app_user)
    try:
        started = bridge.start_job("revise", "alpha", [["add", "alpha", "revise", "--body", "Shorter."],
                                                       ["run", "alpha", "{step}", "--no-review", "--no-steps"]])
    finally:
        bridge.current_requester.reset(tok)
    st = wait(started["job"], ws.root)
    assert st["status"] == "done", st
    rec = json.loads((ws.root / jobs.DIR / started["job"] / "job.json").read_text())
    assert rec["requester"]["user_id"] == "carol" and rec["requester"]["via"] == "app"
    assert git(ws.root, "log", "-1", "--format=%an %ae", "--", "docs/alpha") .strip() == "Carol Wu carol@example.com"
    assert bridge.current_requester.get() is None
