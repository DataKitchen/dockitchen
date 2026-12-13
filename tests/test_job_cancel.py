"""Step 2.5, Task 7: `dockitchen job cancel` (Design call 13).

Cancel marks the job `cancelled`, kills its worker's process group and every process started from it (also one in a
session of its own, as a backend or a plugin starts), removes the half-written run of the call it cut off and drops
each step the job added whose run did not finish, so the document's steps are those it had before the job. Under
auto-sync the drop is its own commit. A finished job cannot be cancelled; a worker that starts after its job was
cancelled runs nothing."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from pathlib import Path

import jsonschema
import pytest
import yaml

import json_cases
from dockitchen import jobs, portable

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX process groups; Windows is unverified")

SCHEMAS = Path(__file__).resolve().parents[1] / "src" / "dockitchen" / "schemas" / "json"
REVISED = "<text># A title\n\n## Intro\n\nFewer words.\n\n## FAQ\n\nA question.\n</text>"

# In a job's call (not its worker, not a drop): the model call starts a helper in a session of its own (as a backend's
# CLI or a plugin's browser would), notes both pids, then waits for a release file that never comes.
BLOCK = """import os, sys
if os.environ.get("JOB_TEST_BLOCK") and sys.argv[1:3] == ["--json", "run"]:
    import subprocess, time
    from dockitchen.backends import fake
    real = fake.FakeBackend.complete
    def complete(self, system, user, model, read_dirs=None):
        count = os.environ["JOB_TEST_BLOCK"] + ".n"         # the first JOB_TEST_PASS model calls go through
        n = int(open(count).read()) + 1 if os.path.exists(count) else 1
        open(count, "w").write(str(n))
        if n <= int(os.environ.get("JOB_TEST_PASS", "0")):
            return real(self, system, user, model, read_dirs)
        helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], start_new_session=True)
        with open(os.environ["JOB_TEST_BLOCK"], "w") as f:
            f.write(f"{os.getpid()} {helper.pid}")
        while True:
            time.sleep(0.05)
    fake.FakeBackend.complete = complete
"""


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def ws(tmp_path, monkeypatch):
    f = json_cases.build(tmp_path / "ws")
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    return f


@pytest.fixture
def blocking(tmp_path, monkeypatch):
    """Calls of jobs started from here block inside their model call; the file the call writes its pids to."""
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(BLOCK)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(hook), os.environ.get("PYTHONPATH")])))
    pids = tmp_path / "pids"
    monkeypatch.setenv("JOB_TEST_BLOCK", str(pids))
    yield pids
    if pids.is_file():                  # never leave a helper behind, whatever the test did
        for pid in pids.read_text().split():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except OSError:
                pass


def steps(f, doc: str = "alpha") -> list[str]:
    return jobs.step_ids(f.root, doc)


def gone(pid: int, timeout: float = 10) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        if _zombie(pid):
            return True
        time.sleep(0.05)
    return False


def _zombie(pid: int) -> bool:
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return not out or out.startswith("Z")


def blocked_job(f, pids: Path, doc: str = "alpha") -> tuple[str, int, int]:
    """Start add + run on `doc` and wait until the run is inside its model call: (job, call pid, helper pid)."""
    started = jobs.start(f.root, "rebuild", doc, [["add", doc, "revise", "--body", "Shorter."],
                                                  ["run", doc, "{step}", "--no-review", "--no-steps"]],
                         estimate_calls=1)
    end = time.monotonic() + 60
    while not (pids.is_file() and len(pids.read_text().split()) == 2) and time.monotonic() < end:
        time.sleep(0.05)
    assert pids.is_file(), jobs.status(started["job"], f.root)
    call, helper = (int(x) for x in pids.read_text().split())
    return started["job"], call, helper


def test_cancel_kills_group_and_drops_unfinished_steps(ws, blocking):
    before = steps(ws)
    status_before = git(ws.root, "status", "--porcelain")
    job, call, helper = blocked_job(ws, blocking)
    added = [s for s in steps(ws) if s not in before]
    assert len(added) == 1
    half = list((ws.docs / "alpha" / "build" / added[0] / "runs").iterdir())
    assert half, "the run had started"
    worker = jobs._procs[job].pid
    out = jobs.cancel(job, ws.root)
    assert out == {"job": job, "status": "cancelled", "dropped": added}
    assert gone(worker) and gone(call) and gone(helper)
    assert not portable.lock_held(ws.root / jobs.DIR / job / jobs.ALIVE)
    assert steps(ws) == before                              # the document's steps are those before the job
    assert not (ws.docs / "alpha" / "build" / added[0]).exists()       # no half-written run left
    assert git(ws.root, "status", "--porcelain") == status_before
    st = jobs.status(job, ws.root)
    assert st["status"] == "cancelled" and st["dropped"] == added and st["finished_at"]
    code, out, err = json_cases.run_json(["status", "alpha", "--json"], ws.env, ws.root)
    assert code == 0 and json.loads(out)["current"] == "s001" and not json.loads(out)["problems"], out + err
    time.sleep(0.5)
    assert jobs.status(job, ws.root)["status"] == "cancelled"          # no late write turns it into done or lost
    code, out, err = json_cases.run_json(["job", "result", job, "--json"], ws.env, ws.root)
    assert code == 2 and "cancelled" in json.loads(out)["error"]


def test_cancel_keeps_the_steps_whose_run_finished(ws, blocking, monkeypatch):
    """A job whose first two calls made and ran a step, cut off in its fourth: only the fourth's step is dropped."""
    monkeypatch.setenv("JOB_TEST_PASS", "1")
    ws.responses.write_text(json.dumps([REVISED]))
    before = steps(ws)
    started = jobs.start(ws.root, "rebuild", "alpha", [
        ["add", "alpha", "revise", "--body", "Shorter."],
        ["run", "alpha", "{step}", "--no-review", "--no-steps"],
        ["add", "alpha", "revise", "--body", "Shorter still."],
        ["run", "alpha", "{step}", "--no-review", "--no-steps"]])
    job = started["job"]
    end = time.monotonic() + 60
    while not blocking.is_file() and time.monotonic() < end:
        time.sleep(0.05)
    assert blocking.is_file(), jobs.status(job, ws.root)
    kept, cut = jobs.status(job, ws.root)["added_steps"][0], None
    cut = [s for s in steps(ws) if s not in before and s != kept]
    assert len(cut) == 1
    out = jobs.cancel(job, ws.root)
    assert out["dropped"] == cut and steps(ws) == sorted([*before, kept])
    assert jobs.status(job, ws.root)["added_steps"] == [kept, *cut]


def test_cancel_finished_refused(ws):
    started = jobs.start(ws.root, "status", "alpha", [["status", "alpha"]])
    end = time.monotonic() + 60
    while jobs.status(started["job"], ws.root)["status"] == "running" and time.monotonic() < end:
        time.sleep(0.05)
    with pytest.raises(jobs.JobError, match=f"job {started['job']} has finished"):
        jobs.cancel(started["job"], ws.root)
    code, out, err = json_cases.run_json(["job", "cancel", started["job"], "--json"], ws.env, ws.root)
    assert code == 2 and json.loads(out) == {"error": f"job {started['job']} has finished", "code": 2}


def test_cancel_cli_json(ws):
    code, out, err = json_cases.run_json(json_cases.CASES["job cancel"](ws), ws.env, ws.root)
    assert code == 0, out + err
    obj = json.loads(out)
    jsonschema.validate(obj, json.loads((SCHEMAS / "job-cancel.json").read_text()))
    assert obj["status"] == "cancelled" and obj["dropped"] == []
    code, out, err = json_cases.run_json(["job", "status", obj["job"], "--json"], ws.env, ws.root)
    jsonschema.validate(json.loads(out), json.loads((SCHEMAS / "job-status.json").read_text()))
    code, out, err = json_cases.run_json(["job", "list", "--json"], ws.env, ws.root)
    jsonschema.validate(json.loads(out), json.loads((SCHEMAS / "job-list.json").read_text()))


def test_cancel_lost_job_drops_what_it_left_half_done(ws):
    """A worker killed mid-call (the machine stopped): the step its call had added, with no finished run, is
    dropped by a later cancel; a step that ran stays."""
    before = steps(ws)
    code, out, err = json_cases.run_json(["add", "alpha", "revise", "--body", "Half.", "--json"], ws.env, ws.root)
    half = json.loads(out)["step"]
    job_id = jobs.new_id()
    d = jobs.ensure_dir(ws.root) / job_id
    d.mkdir()
    (d / "log.txt").write_text("")
    (d / "job.json").write_text(json.dumps({
        "id": job_id, "tool": "rebuild", "doc": "alpha", "calls": [["status", "alpha"]], "status": "running",
        "pid": None, "started_at": jobs._now(), "workspace": str(ws.root), "locked": True,
        "steps_before_call": before, "call_started_at": time.time() - 5}))
    assert jobs.status(job_id, ws.root)["status"] == "lost"
    assert jobs.cancel(job_id, ws.root)["dropped"] == [half]
    assert steps(ws) == before


def test_late_worker_runs_nothing(ws):
    job_id = jobs.new_id()
    d = jobs.ensure_dir(ws.root) / job_id
    d.mkdir()
    (d / "log.txt").write_text("")
    (d / "job.json").write_text(json.dumps({
        "id": job_id, "tool": "draft", "doc": "alpha", "calls": [["add", "alpha", "revise", "--body", "x"]],
        "status": "cancelled", "pid": None, "started_at": jobs._now(), "workspace": str(ws.root)}))
    before = steps(ws)
    assert jobs.run(job_id, ws.root) == 2
    assert steps(ws) == before and (d / "log.txt").read_text() == ""
    assert jobs.status(job_id, ws.root)["status"] == "cancelled"


def test_cancel_under_autosync_commits_drop(ws, blocking, tmp_path):
    (ws.root / ".gitignore").write_text("docs/*/.state/\ndocs/*/current.*\ndocs/*/graph.md\n")
    wsfile = ws.root / "dockitchen.workspace.yaml"
    wsfile.write_text(yaml.safe_dump({**yaml.safe_load(wsfile.read_text()), "git": {"sync": "auto"}}))
    git(ws.root, "commit", "-qam", "auto")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    git(ws.root, "remote", "add", "origin", str(origin))
    git(ws.root, "push", "-q", "-u", "origin", "main")
    before = steps(ws)
    job, call, helper = blocked_job(ws, blocking)
    added = [s for s in steps(ws) if s not in before]
    assert git(origin, "log", "-1", "--format=%s", "main") == f"DocKitchen: add alpha (step {added[0]})\n"
    assert jobs.cancel(job, ws.root)["dropped"] == added
    subjects = git(origin, "log", "-2", "--format=%s", "main").splitlines()
    assert subjects[0].startswith("DocKitchen: drop alpha") and subjects[1].startswith("DocKitchen: add alpha")
    assert added[0] not in git(origin, "ls-tree", "-r", "--name-only", "main", "--", "docs")
    assert not git(ws.root, "status", "--porcelain", "--", "docs")
    assert steps(ws) == before
