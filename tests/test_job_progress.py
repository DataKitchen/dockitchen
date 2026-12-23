"""Step 2.5, Task 7: a background job's progress (Design call 13).

The worker runs its calls with DOCKITCHEN_PROGRESS=1, so each model call writes `dockitchen-progress: call done <s>`
to the job's log; `jobs.status` counts the lines against the starter's estimate (`percent`, at most 90 until done)
and works out the time left (this job's seconds per call, else the last 20 finished jobs', else 30). The line is
written nowhere else and changes nothing a step records."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone

import pytest
import yaml

import json_cases
from dockitchen import jobs, portable
from dockitchen.engine import progress

DRAFT = f"<text>{json_cases.DRAFT}</text>"
_held: list = []


@pytest.fixture
def ws(tmp_path, monkeypatch):
    f = json_cases.build(tmp_path)
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv(progress.ENV, raising=False)
    monkeypatch.chdir(f.root)
    yield f
    while _held:
        _held.pop().close()


def wait(job_id: str, root, timeout: float = 120) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        st = jobs.status(job_id, root)
        if st["status"] != "running":
            return st
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} still running: {jobs.status(job_id, root)}")


def hand_job(root, status: str = "running", log: str = "", estimate: int | None = 4, started: float | None = None,
             alive: bool = True, job_id: str | None = None) -> str:
    """A job folder written by hand; `alive`: this process holds its lock, as a live worker does."""
    job_id = job_id or jobs.new_id()
    d = jobs.ensure_dir(root) / job_id
    d.mkdir()
    when = datetime.fromtimestamp(started or time.time(), timezone.utc).isoformat(timespec="seconds")
    (d / "job.json").write_text(json.dumps({
        "id": job_id, "tool": "review", "doc": "alpha", "calls": [["status", "alpha"]], "status": status, "pid": None,
        "started_at": when, "workspace": str(root), "locked": True, "estimate_calls": estimate}))
    (d / "log.txt").write_text(log)
    if alive and status == "running":
        _held.append(portable.hold_lock(d / jobs.ALIVE))
    return job_id


def lines(*secs: float) -> str:
    return "".join(f"--- call 1/1: dockitchen x\n{progress.PREFIX}{s}\n" for s in secs)


def latest_run(f, step: str = "s001"):
    b = f.docs / "alpha" / "build" / step
    return b / "runs" / (b / "latest").read_text().strip()


def recorded(run) -> tuple[str, dict]:
    """A run's inputs.yaml and the file hashes its call.md records."""
    call = (run / "call.md").read_text()
    meta = yaml.safe_load(call.split("---\n")[1])
    return (run / "inputs.yaml").read_text(), meta["files"]


def test_model_call_done_writes_only_with_the_variable(capfd, monkeypatch):
    progress.model_call_done(2.25)
    assert capfd.readouterr().err == ""
    monkeypatch.setenv(progress.ENV, "1")
    progress.model_call_done(2.25)
    out = capfd.readouterr()
    assert out.err == "dockitchen-progress: call done 2.2\n" and out.out == ""


def test_progress_lines_counted(ws, tmp_path_factory):
    """Three model calls in a job: three lines in its log, `done_calls` 3. The runs a job makes record the same
    inputs and files as the same runs made by hand, without the variable, in a twin workspace."""
    twin = json_cases.build(tmp_path_factory.mktemp("twin"))
    twin.responses.write_text(json.dumps([DRAFT] * 3))
    call = ["run", "alpha", "s001", "--no-review", "--no-steps"]
    for _ in range(3):
        code, out, err = json_cases.run_json([*call, "--json"], twin.env, twin.root)
        assert code == 0 and "dockitchen-progress" not in err, out + err
    ws.responses.write_text(json.dumps([DRAFT] * 3))
    started = jobs.start(ws.root, "rebuild", "alpha", [call, call, call], estimate_calls=3)
    st = wait(started["job"], ws.root)
    assert st["status"] == "done", st
    assert st["done_calls"] == 3 and st["estimate_calls"] == 3 and st["percent"] == 100 and st["left_s"] is None
    assert st["label"] == "Rebuild" and st["added_steps"] == []
    log = (ws.root / jobs.DIR / started["job"] / "log.txt").read_text()
    assert log.count("dockitchen-progress: call done ") == 3
    assert recorded(latest_run(ws)) == recorded(latest_run(twin))
    for run in (ws.docs / "alpha" / "build" / "s001" / "runs").iterdir():
        for f in run.rglob("*"):
            assert "dockitchen-progress" not in f.read_text(errors="replace"), f


def test_added_steps_recorded_per_call(ws):
    ws.responses.write_text(json.dumps([DRAFT]))
    started = jobs.start(ws.root, "revise", "alpha", [["add", "alpha", "revise", "--body", "Shorter."],
                                                      ["run", "alpha", "{step}", "--no-review", "--no-steps"]],
                         estimate_calls=1)
    st = wait(started["job"], ws.root)
    assert st["status"] == "done" and st["added_steps"] == [st["step"]] and st["done_calls"] == 1


def test_percent_caps_at_90_until_done(ws):
    assert jobs.status(hand_job(ws.root, log=lines(3, 3), estimate=4), ws.root)["percent"] == 50
    assert jobs.status(hand_job(ws.root, log=lines(3, 3, 3, 3, 3), estimate=4), ws.root)["percent"] == 90
    assert jobs.status(hand_job(ws.root, log=lines(3, 3, 3, 3), estimate=4), ws.root)["percent"] == 90
    assert jobs.status(hand_job(ws.root, status="done", log=lines(3), estimate=4), ws.root)["percent"] == 100
    st = jobs.status(hand_job(ws.root, log=lines(3), estimate=None), ws.root)
    assert st["percent"] is None and st["left_s"] is None and st["done_calls"] == 1


def test_left_uses_history_then_default_30(ws):
    """No line yet and no finished job: 30 s a call. Then the mean of the finished jobs' calls. Then this job's own
    mean, less the time since its last line. Never under 1."""
    st = jobs.status(hand_job(ws.root, estimate=4), ws.root)
    assert 118 <= st["left_s"] <= 120, st
    hand_job(ws.root, status="done", log=lines(10, 20))
    hand_job(ws.root, status="failed", log=lines(500))            # only finished-well jobs count
    st = jobs.status(hand_job(ws.root, estimate=4), ws.root)
    assert 58 <= st["left_s"] <= 60, st
    listed = {j["job"]: j for j in jobs.list_jobs(ws.root)}
    assert 58 <= listed[st["job"]]["left_s"] <= 60
    own = hand_job(ws.root, estimate=4, log=lines(4, 6))
    st = jobs.status(own, ws.root)
    assert 8 <= st["left_s"] <= 10, st                              # (4 - 2) * 5 - (seconds since the last line)
    log = ws.root / jobs.DIR / own / "log.txt"
    old = time.time() - 600
    os.utime(log, (old, old))
    assert jobs.status(own, ws.root)["left_s"] == 1


def test_left_counts_from_the_start_before_the_first_line(ws):
    st = jobs.status(hand_job(ws.root, estimate=2, started=time.time() - 45), ws.root)
    assert 14 <= st["left_s"] <= 16, st


def test_history_is_the_last_20_finished(ws):
    ids = [f"j20261213-{100000 + n:06d}-{n:06x}" for n in range(3 + jobs.HISTORY)]     # oldest first
    for n, job_id in enumerate(ids):
        hand_job(ws.root, status="done", log=lines(100 if n < 3 else 2), job_id=job_id)
    assert jobs.history_per_call(ws.root / jobs.DIR) == 2


def test_labels():
    assert [jobs.label(t) for t in ("draft", "review", "publish", "rebuild", "apply_points", "make_more", None)] == [
        "First draft", "Review", "Publish", "Rebuild", "Apply your picks", "Make more", "Job"]
