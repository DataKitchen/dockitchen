"""Step 2.4, Task 9: background jobs (`dockitchen job list|status|result|run`, Design call 4, Review Focus 4).

A job is a list of CLI calls run one after another by a detached worker (`python -m dockitchen job run <id>`); a
later call may use `{step}` (the step of the call before) and `{file:<name>}` (a file of the job's own, so free text
never passes through argv quoting). Jobs live in `.dockitchen/jobs/` under the workspace root, which ignores itself;
one live job per document; a running job whose worker died is `lost`."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import jsonschema
import pytest
import yaml

import json_cases
from dockitchen import jobs, portable
from dockitchen.engine.steps import list_steps

SCHEMAS = Path(__file__).resolve().parents[1] / "src" / "dockitchen" / "schemas" / "json"
DRAFT = json_cases.DRAFT
REVISED = "# A title\n\n## Intro\n\nFewer words.\n\n## FAQ\n\nA question.\n"


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def ws(tmp_path, monkeypatch):
    """json_cases' workspace (document `alpha` with a run draft s001, fake backend), its variables set here too, so a
    job started in this process runs its worker with them."""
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
    raise AssertionError(f"job {job_id} still running after {timeout} s: {jobs.status(job_id, root)}")


_held: list = []     # `.alive` locks this test process holds for hand-made "live" jobs


@pytest.fixture(autouse=True)
def _release_held():
    yield
    while _held:
        _held.pop().close()


def fake_job(root: Path, doc: str | None, pid: int | None, status: str = "running", log: str = "",
             alive: bool = False, locked: bool = True) -> str:
    """A job folder written by hand (no worker): its id. `alive`: this process holds its `.alive` lock, as a live
    worker does; `locked`: its worker took the lock once (so the start grace is over)."""
    job_id = jobs.new_id()
    d = jobs.ensure_dir(root) / job_id
    d.mkdir()
    (d / "job.json").write_text(json.dumps({
        "id": job_id, "tool": "draft", "doc": doc, "calls": [["status", doc or "alpha"]], "status": status,
        "pid": pid, "started_at": "2026-12-13T10:00:00+00:00", "workspace": str(root), "locked": locked}))
    (d / "log.txt").write_text(log)
    if alive:
        _held.append(portable.hold_lock(d / jobs.ALIVE))
    return job_id


def load_step(step_id: str, doc: str = "alpha"):
    return {s.id: s for s in list_steps(doc)}[step_id]


def dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_new_id_shape():
    import re
    assert re.fullmatch(r"j\d{8}-\d{6}-[0-9a-f]{6}", jobs.new_id())
    assert jobs.new_id() != jobs.new_id()


def test_start_writes_job_and_ignores_itself(ws):
    # no .dockitchen/ (the Library's folder is ignored on its own, as a workspace with `state:` elsewhere has it)
    (ws.root / ".gitignore").write_text(".dockitchen/library/\ndocs/*/.state/\ndocs/*/current.*\ndocs/*/graph.md\n")
    git(ws.root, "commit", "-qam", "no .dockitchen in .gitignore")
    assert git(ws.root, "status", "--porcelain", "--untracked-files=all") == ""
    started = jobs.start(ws.root, "status", "alpha", [["status", "alpha"]], files={"note.md": "hi\n"},
                         estimate_calls=0)
    assert set(started) == {"job", "status", "doc", "estimate_calls"}
    assert started["status"] == "running" and started["doc"] == "alpha" and started["estimate_calls"] == 0
    d = ws.root / jobs.DIR / started["job"]
    job = json.loads((d / "job.json").read_text())
    assert {"id", "tool", "doc", "calls", "status", "pid", "started_at", "workspace"} <= set(job)
    assert job["id"] == started["job"] and job["tool"] == "status" and job["calls"] == [["status", "alpha"]]
    assert job["workspace"] == str(ws.root) and isinstance(job["pid"], int)
    assert (ws.root / jobs.DIR / ".gitignore").read_text() == "*\n"
    st = wait(started["job"], ws.root)
    assert st["status"] == "done" and st["code"] == 0, st
    assert git(ws.root, "status", "--porcelain", "--untracked-files=all") == ""
    assert f"!! {jobs.DIR}/" in git(ws.root, "status", "--porcelain", "--ignored", "--", jobs.DIR)


def test_job_runs_add_then_run_with_step_substituted(ws):
    ws.responses.write_text(json.dumps([f"<text>{REVISED}</text>"]))
    started = jobs.start(ws.root, "revise", "alpha", [["add", "alpha", "revise", "--body", "Shorter."],
                                                      ["run", "alpha", "{step}", "--no-review", "--no-steps"]],
                         estimate_calls=1)
    st = wait(started["job"], ws.root)
    assert st["status"] == "done" and st["code"] == 0, st
    res = jobs.result(started["job"], ws.root)
    assert res["code"] == 0 and res["step"] and res["step"] != "s001"
    assert res["path"] == f"docs/alpha/build/{res['step']}"
    assert (ws.root / res["path"]).is_dir()
    assert st["step"] == res["step"] and st["path"] == res["path"] and st["finished_at"]
    step = load_step(res["step"])
    assert step.action == "revise" and step.after == "s001"
    log = (ws.root / jobs.DIR / started["job"] / "log.txt").read_text()
    assert f"run alpha {res['step']}" in log                    # {step} was replaced before the call ran


def test_failed_call_stops_the_job(ws):
    before = sorted(s.id for s in list_steps("alpha"))
    started = jobs.start(ws.root, "run_step", "alpha", [["run", "alpha", "s999"],
                                                        ["add", "alpha", "revise", "--body", "Never."]])
    st = wait(started["job"], ws.root)
    assert st["status"] == "failed" and st["code"] == 2, st
    res = jobs.result(started["job"], ws.root)
    assert set(res) == {"error", "code"} and res["code"] == 2 and "s999" in res["error"]
    assert sorted(s.id for s in list_steps("alpha")) == before          # the add never ran
    assert "add alpha revise" not in (ws.root / jobs.DIR / started["job"] / "log.txt").read_text()


@pytest.mark.parametrize("stop_on", [1, 2])
def test_stop_on_1_ends_the_job_at_a_stop(ws, stop_on):
    """A call that stops (exit 1: the fake backend has no answer) ends a `stop_on=1` job, whose code is then 1; by
    default the job runs on after an exit 1, as before."""
    ws.responses.write_text("[]")
    started = jobs.start(ws.root, "revise", "alpha", [["add", "alpha", "revise", "--body", "Shorter."],
                                                      ["run", "alpha", "{step}", "--no-review", "--no-steps"],
                                                      ["status", "alpha"]], stop_on=stop_on)
    st = wait(started["job"], ws.root)
    log = (ws.root / jobs.DIR / started["job"] / "log.txt").read_text()
    assert "--- call 2 exit 1" in log, log
    if stop_on == 1:
        assert st["status"] == "done" and st["code"] == 1, st
        assert "status alpha" not in log                                    # the call after the stop never ran
    else:
        assert st["status"] == "done" and st["code"] == 0, st
        assert "--- call 3 exit 0" in log
    assert ("stop_on" in json.loads((ws.root / jobs.DIR / started["job"] / "job.json").read_text())) == (stop_on == 1)


def test_missing_step_for_substitution_fails(ws):
    started = jobs.start(ws.root, "x", "alpha", [["status", "alpha"], ["run", "alpha", "{step}"]])
    st = wait(started["job"], ws.root)
    assert st["status"] == "failed" and st["code"] == 2
    assert "{step}" in jobs.result(started["job"], ws.root)["error"]


def test_second_job_on_same_doc_refused(ws):
    first = fake_job(ws.root, "alpha", os.getpid(), alive=True)             # a live worker: this process
    with pytest.raises(jobs.JobError) as e:
        jobs.start(ws.root, "draft", "alpha", [["status", "alpha"]])
    assert str(e.value) == f"job {first} is still running on alpha"
    assert len([p for p in (ws.root / jobs.DIR).iterdir() if p.is_dir()]) == 1     # nothing started
    other = jobs.start(ws.root, "status", "beta", [["status", "alpha"]])           # another document: fine
    wait(other["job"], ws.root)
    fake_job(ws.root, None, os.getpid(), alive=True)                         # a job with no document blocks nothing
    wait(jobs.start(ws.root, "status", None, [["status", "alpha"]])["job"], ws.root)


def test_second_job_allowed_after_first_lost_or_done(ws):
    fake_job(ws.root, "alpha", dead_pid())
    fake_job(ws.root, "alpha", os.getpid(), status="done", alive=True)
    started = jobs.start(ws.root, "status", "alpha", [["status", "alpha"]])
    assert wait(started["job"], ws.root)["status"] == "done"


def test_second_real_job_refused_while_first_runs(ws):
    """Two real starts in a row on one document: the second is refused while the first's worker lives."""
    first = jobs.start(ws.root, "draft", "alpha", [["status", "alpha"]])
    job = ws.root / jobs.DIR / first["job"] / "job.json"
    try:
        with pytest.raises(jobs.JobError, match=f"job {first['job']} is still running on alpha"):
            jobs.start(ws.root, "draft", "alpha", [["status", "alpha"]])
    finally:
        wait(first["job"], ws.root)
    assert json.loads(job.read_text())["status"] == "done"


def test_lost_when_worker_died(ws):
    job_id = fake_job(ws.root, "alpha", dead_pid())
    st = jobs.status(job_id, ws.root)
    assert st["status"] == "lost" and st["code"] is None
    assert json.loads((ws.root / jobs.DIR / job_id / "job.json").read_text())["status"] == "lost"   # kept
    assert jobs.result(job_id, ws.root)["status"] == "lost"


def test_lost_when_killed(ws):
    """A worker killed mid-job (SIGKILL / TerminateProcess) is `lost`, never `running` forever: also while the
    process that started it is still alive and has not reaped it."""
    started = jobs.start(ws.root, "x", "alpha", [["status", "alpha"]])
    job = json.loads((ws.root / jobs.DIR / started["job"] / "job.json").read_text())
    proc = jobs._procs[started["job"]]
    portable.kill_group(proc)
    proc.wait()
    st = jobs.status(started["job"], ws.root)
    if st["status"] == "done":          # the worker finished before the kill landed: nothing to check
        pytest.skip("the job finished before it was killed")
    assert st["status"] == "lost" and job["pid"] == proc.pid


def test_status_progress_tail(ws):
    job_id = fake_job(ws.root, "alpha", os.getpid(), alive=True, log="".join(f"line {i}\n" for i in range(1, 9)))
    st = jobs.status(job_id, ws.root)
    assert st["status"] == "running" and st["progress"] == [f"line {i}" for i in range(4, 9)]
    assert set(st) == {"job", "tool", "doc", "status", "code", "started_at", "finished_at", "elapsed_s", "step",
                       "path", "progress",
                       "done_calls", "estimate_calls", "percent", "left_s", "label", "added_steps", "ran_steps",
                       "phase"}   # 2.5 Task 7; `phase` 0.6.0
    assert st["job"] == job_id and st["finished_at"] is None and st["elapsed_s"] >= 0
    res = jobs.result(job_id, ws.root)                    # read once: elapsed_s moves on between two reads
    assert res == {**st, "elapsed_s": res["elapsed_s"]} and res["elapsed_s"] >= st["elapsed_s"]


BODY = 'First line.\n\nSay "it" and \'that\'; $(rm -rf ~) `uname` $HOME \\n * ? [a]\n--yes\n'


def test_files_carry_free_text(ws):
    started = jobs.start(ws.root, "revise", "alpha",
                         [["add", "alpha", "revise", "--scope", "document", "--body-file", "{file:body.md}"]],
                         files={"body.md": BODY})
    st = wait(started["job"], ws.root)
    assert st["status"] == "done", (st, jobs.result(started["job"], ws.root))
    step_id = st["step"]
    step = load_step(step_id)
    assert step.body == BODY
    assert (ws.root / jobs.DIR / started["job"] / "files" / "body.md").read_text() == BODY


@pytest.mark.parametrize("name", ["../x.md", "a/b.md", "", ".hidden", "job.json\n"])
def test_file_names_must_be_plain(ws, name):
    with pytest.raises(jobs.JobError):
        jobs.start(ws.root, "x", "alpha", [["status", "alpha"]], files={name: "text"})


def test_unknown_file_reference_fails(ws):
    started = jobs.start(ws.root, "x", "alpha", [["add", "alpha", "revise", "--body-file", "{file:nope.md}"]])
    st = wait(started["job"], ws.root)
    assert st["status"] == "failed" and "nope.md" in jobs.result(started["job"], ws.root)["error"]


@pytest.mark.parametrize("bad", ["../j20261213-000000-abcdef", "x", "j20261213-000000-abcdeg"])
def test_bad_or_unknown_job_id(ws, bad):
    with pytest.raises(jobs.JobError):
        jobs.status(bad, ws.root)


def test_list_jobs(ws):
    a = fake_job(ws.root, "alpha", dead_pid())
    b = fake_job(ws.root, "beta", os.getpid(), alive=True)
    rows = jobs.list_jobs(ws.root)
    assert [r["job"] for r in rows] == sorted([a, b])
    assert {r["job"]: r["status"] for r in rows} == {a: "lost", b: "running"}


def schema(name: str) -> dict:
    return json.loads((SCHEMAS / f"{name}.json").read_text())


def test_job_cli_json(ws):
    ws.responses.write_text(json.dumps([f"<text>{REVISED}</text>"]))
    started = jobs.start(ws.root, "revise", "alpha", [["add", "alpha", "revise", "--body", "Shorter."],
                                                      ["run", "alpha", "{step}", "--no-review", "--no-steps"]])
    wait(started["job"], ws.root)
    code, out, err = json_cases.run_json(["job", "status", started["job"], "--json"], ws.env, ws.root)
    assert code == 0, out + err
    st = json.loads(out)
    jsonschema.validate(st, schema("job-status"))
    assert st["status"] == "done" and st["job_code"] == 0 and st["job"] == started["job"]
    code, out, err = json_cases.run_json(["job", "result", started["job"], "--json"], ws.env, ws.root)
    assert code == 0, out + err
    res = json.loads(out)
    jsonschema.validate(res, schema("job-result"))
    assert res == json.loads((ws.root / jobs.DIR / started["job"] / "result.json").read_text())
    code, out, err = json_cases.run_json(["job", "list", "--json"], ws.env, ws.root)
    assert code == 0, out + err
    jsonschema.validate(json.loads(out), schema("job-list"))
    assert [j["job"] for j in json.loads(out)["jobs"]] == [started["job"]]
    # human text
    code, out, err = json_cases.run_json(["job", "status", started["job"]], ws.env, ws.root)
    assert code == 0 and out.startswith(f"job {started['job']}: done"), out + err
    code, out, err = json_cases.run_json(["job", "result", started["job"]], ws.env, ws.root)
    assert code == 0 and out.rstrip("\n").splitlines()[-1].startswith("step "), out + err


def test_job_cli_result_of_failed_and_lost_jobs(ws):
    started = jobs.start(ws.root, "run_step", "alpha", [["run", "alpha", "s999"]])
    wait(started["job"], ws.root)
    code, out, err = json_cases.run_json(["job", "result", started["job"], "--json"], ws.env, ws.root)
    assert code == 2 and set(json.loads(out)) == {"error", "code"} and "s999" in json.loads(out)["error"]
    lost = fake_job(ws.root, "beta", dead_pid())
    code, out, err = json_cases.run_json(["job", "result", lost, "--json"], ws.env, ws.root)
    assert code == 2 and json.loads(out) == {"error": json.loads(out)["error"], "code": 2}
    assert "lost" in json.loads(out)["error"]
    running = fake_job(ws.root, "gamma", os.getpid(), alive=True)
    code, out, err = json_cases.run_json(["job", "result", running, "--json"], ws.env, ws.root)
    assert code == 0 and json.loads(out)["status"] == "running"
    jsonschema.validate(json.loads(out), schema("job-result"))
    code, out, err = json_cases.run_json(["job", "status", "j20990101-000000-000000", "--json"], ws.env, ws.root)
    assert code == 2 and json.loads(out) == {"error": "no job j20990101-000000-000000", "code": 2}


def test_job_run_prints_nothing_and_is_not_wrapped(ws):
    job_id = fake_job(ws.root, "alpha", None, locked=False)
    code, out, err = json_cases.run_json(["job", "run", job_id, "--json"], ws.env, ws.root)
    assert out == ""
    assert json.loads((ws.root / jobs.DIR / job_id / "job.json").read_text())["status"] == "done"


def test_job_under_auto_sync_commits_each_call_and_never_the_jobs_folder(ws, tmp_path):
    """Each call of a job is its own outermost command: under `git.sync: auto` each one pulls, commits its own
    paths and pushes; the jobs folder never reaches git, and never counts as a stray change."""
    (ws.root / ".gitignore").write_text("docs/*/.state/\ndocs/*/current.*\ndocs/*/graph.md\n")
    wsfile = ws.root / "dockitchen.workspace.yaml"
    wsfile.write_text(yaml.safe_dump({**yaml.safe_load(wsfile.read_text()), "git": {"sync": "auto"}}))
    git(ws.root, "commit", "-qam", "auto")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    git(ws.root, "remote", "add", "origin", str(origin))
    git(ws.root, "push", "-q", "-u", "origin", "main")
    ws.responses.write_text(json.dumps([f"<text>{REVISED}</text>"]))
    started = jobs.start(ws.root, "revise", "alpha", [["add", "alpha", "revise", "--body", "Shorter."],
                                                      ["run", "alpha", "{step}", "--no-review", "--no-steps"]])
    st = wait(started["job"], ws.root)
    assert st["status"] == "done", (st, jobs.result(started["job"], ws.root))
    subjects = git(origin, "log", "-2", "--format=%s", "main").splitlines()
    assert subjects == [f"DocKitchen: run alpha (step {st['step']})", f"DocKitchen: add alpha (step {st['step']})"]
    assert ".dockitchen" not in git(origin, "log", "--name-only", "--format=", "main")
    assert "jobs" not in git(ws.root, "status", "--porcelain", "--untracked-files=all")
    assert not git(ws.root, "status", "--porcelain", "--", "docs")      # both calls committed their paths


def test_pid_alive():
    assert portable.pid_alive(os.getpid())
    assert not portable.pid_alive(dead_pid())
    assert not portable.pid_alive(0) and not portable.pid_alive(-5)


def test_secrets_never_reach_job_files(ws, monkeypatch):
    canary = "sk-ant-canary-0123456789abcdefJOBS"
    monkeypatch.setenv("ANTHROPIC_API_KEY", canary)
    started = jobs.start(ws.root, "doctor", None, [["doctor"], ["connect", "model"]])
    wait(started["job"], ws.root)
    for f in (ws.root / jobs.DIR / started["job"]).rglob("*"):
        if f.is_file():
            text = f.read_text(errors="replace")
            assert canary not in text and canary[-8:] not in text, f


def test_live_unrelated_pid_without_lock_is_lost(ws):
    """After a kill or a restart the recorded pid may belong to another process (here: this test's own): with no
    `.alive` lock held the job is lost, and it blocks no new job on its document."""
    job_id = fake_job(ws.root, "alpha", os.getpid())
    assert portable.pid_alive(os.getpid())
    assert jobs.status(job_id, ws.root)["status"] == "lost"
    started = jobs.start(ws.root, "status", "alpha", [["status", "alpha"]])
    assert wait(started["job"], ws.root)["status"] == "done"


def test_held_lock_is_running_whatever_the_pid(ws):
    job_id = fake_job(ws.root, "alpha", dead_pid(), alive=True)
    assert jobs.status(job_id, ws.root)["status"] == "running"
    with pytest.raises(jobs.JobError, match=f"job {job_id} is still running on alpha"):
        jobs.start(ws.root, "status", "alpha", [["status", "alpha"]])
    _held.pop().close()
    assert jobs.status(job_id, ws.root)["status"] == "lost"


def test_new_job_counts_as_alive_before_its_worker_locks(ws):
    job_id = fake_job(ws.root, "alpha", None, locked=False)
    job = json.loads((ws.root / jobs.DIR / job_id / "job.json").read_text())
    job["started_at"] = jobs._now()
    (ws.root / jobs.DIR / job_id / "job.json").write_text(json.dumps(job))
    assert jobs.status(job_id, ws.root)["status"] == "running"


SLOW_CALL = """import os, sys, time
if os.environ.get("JOBS_TEST_SLOW") and sys.argv[1:2] == ["--json"]:     # a job's call, not its worker
    open(os.environ["JOBS_TEST_STARTED"], "w").close()                    # says it started
    release = os.environ["JOBS_TEST_RELEASE"]                             # runs until the test releases it
    deadline = time.monotonic() + 120
    while not os.path.exists(release) and time.monotonic() < deadline:
        time.sleep(0.05)
"""


def test_worker_lends_its_lock_to_the_call(ws, tmp_path, monkeypatch):
    """A call the worker runs holds the job's `.alive` lock with it: when the worker is killed while the call still
    writes, the job stays `running` until the call ends, then it is `lost`."""
    if portable.WINDOWS:
        pytest.skip("POSIX only: the call inherits the lock's descriptor")
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(SLOW_CALL)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(hook), os.environ.get("PYTHONPATH")])))
    release, began = tmp_path / "release", tmp_path / "started"
    monkeypatch.setenv("JOBS_TEST_SLOW", "1")
    monkeypatch.setenv("JOBS_TEST_RELEASE", str(release))
    monkeypatch.setenv("JOBS_TEST_STARTED", str(began))
    started = jobs.start(ws.root, "status", "alpha", [["status", "alpha"]])
    d = ws.root / jobs.DIR / started["job"]
    end = time.monotonic() + 30
    while not began.exists() and time.monotonic() < end:      # the call itself runs (not just its log line)
        time.sleep(0.05)
    assert began.exists(), "the job's call did not start within 30 s"
    proc = jobs._procs[started["job"]]
    try:
        os.kill(proc.pid, 9)                # the worker only; its call goes on until released
        proc.wait()
        assert portable.lock_held(d / jobs.ALIVE)
        assert jobs.status(started["job"], ws.root)["status"] == "running"
        with pytest.raises(jobs.JobError, match="still running on alpha"):
            jobs.start(ws.root, "status", "alpha", [["status", "alpha"]])
    finally:
        release.write_text("go")
    end = time.monotonic() + 60
    while portable.lock_held(d / jobs.ALIVE) and time.monotonic() < end:
        time.sleep(0.1)
    assert jobs.status(started["job"], ws.root)["status"] == "lost"


@pytest.mark.parametrize("text", ["[]", '{"id": "j2026', '"just a string"', '{"tool": "x"}'])
def test_unreadable_job_json(ws, text):
    good = fake_job(ws.root, "beta", dead_pid())
    bad = fake_job(ws.root, "alpha", dead_pid())
    (ws.root / jobs.DIR / bad / "job.json").write_text(text)
    with pytest.raises(jobs.JobError, match=bad):
        jobs.status(bad, ws.root)
    assert [r["job"] for r in jobs.list_jobs(ws.root)] == [good]
    wait(jobs.start(ws.root, "status", "alpha", [["status", "alpha"]])["job"], ws.root)    # skipped, not blocking
    code, out, err = json_cases.run_json(["job", "status", bad, "--json"], ws.env, ws.root)
    assert code == 2 and set(json.loads(out)) == {"error", "code"} and bad in json.loads(out)["error"]


@pytest.mark.parametrize("name", ["CON", "nul.md", "Aux.txt", "com1", "LPT9.log", "prn"])
def test_windows_device_names_refused(ws, name):
    with pytest.raises(jobs.JobError):
        jobs.start(ws.root, "x", "alpha", [["status", "alpha"]], files={name: "text"})


def test_result_exits_with_the_jobs_code(ws):
    """A job whose last call stopped (exit 1) is `done` with code 1, and `job result` exits 1."""
    job_id = fake_job(ws.root, "alpha", None, status="done")
    d = ws.root / jobs.DIR / job_id
    job = json.loads((d / "job.json").read_text())
    (d / "job.json").write_text(json.dumps({**job, "code": 1, "finished_at": jobs._now()}))
    (d / "result.json").write_text(json.dumps({"code": 1, "lines": ["stopped"], "warnings": []}))
    code, out, err = json_cases.run_json(["job", "result", job_id, "--json"], ws.env, ws.root)
    assert code == 1 and json.loads(out) == {"code": 1, "lines": ["stopped"], "warnings": []}


HELD_AFTER_RUN = """import os, sys, time
if os.environ.get("SYNC_TEST_RELEASE") and sys.argv[1:2] == ["--json"]:    # a job's call: hold it before its commit
    from dockitchen.engine import stepcmd
    _after = stepcmd.after

    def after(*a, **k):
        open(os.environ["SYNC_TEST_HELD"], "w").close()
        deadline = time.monotonic() + 120
        while not os.path.exists(os.environ["SYNC_TEST_RELEASE"]) and time.monotonic() < deadline:
            time.sleep(0.05)
        return _after(*a, **k)
    stepcmd.after = after
"""


def test_comment_while_a_jobs_step_runs(ws, tmp_path, monkeypatch):
    """Review I2: a comment added while a job's step command runs (after its run, before its commit) neither waits
    for the step (the sync lock is not held across the run) nor lands in the step's commit: the comment's commit holds
    only its file, the step's commit no comments/ path."""
    from dockitchen import comments
    wf = ws.root / "dockitchen.workspace.yaml"
    wf.write_text(wf.read_text() + "git: {sync: auto}\n")
    git(ws.root, "commit", "-qam", "auto")
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(HELD_AFTER_RUN)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(hook), os.environ.get("PYTHONPATH")])))
    held, release = tmp_path / "held", tmp_path / "release"
    monkeypatch.setenv("SYNC_TEST_HELD", str(held))
    monkeypatch.setenv("SYNC_TEST_RELEASE", str(release))
    started = jobs.start(ws.root, "add_step", "alpha", [["add", "alpha", "review", "--scope", "document"]])
    try:
        end = time.monotonic() + 60
        while not held.exists() and time.monotonic() < end:
            time.sleep(0.05)
        assert held.exists(), (ws.root / jobs.DIR / started["job"] / "log.txt").read_text()
        monkeypatch.delenv("SYNC_TEST_RELEASE")
        c = comments.add("alpha", "While the step runs.")
        assert git(ws.root, "show", "--name-only", "--format=", "HEAD").split() == [
            f"docs/alpha/comments/{c.id}.yaml"]
    finally:
        release.write_text("go")
    st = wait(started["job"], ws.root)
    assert st["status"] == "done", st
    assert git(ws.root, "log", "-1", "--format=%s").startswith("DocKitchen: add alpha")
    files = git(ws.root, "show", "--name-only", "--format=", "HEAD").split()
    assert files and all(f.startswith("docs/alpha/") and "/comments/" not in f for f in files), files
    assert git(ws.root, "status", "--porcelain") == ""


def test_worker_of_a_lost_job_runs_nothing(ws):
    """Review P26: a job marked lost before its worker got going is left as it is: the worker runs no call and
    writes nothing."""
    job_id = fake_job(ws.root, "alpha", None, status="lost", locked=False)
    d = ws.root / jobs.DIR / job_id
    before = (d / "job.json").read_bytes()
    assert jobs.run(job_id, ws.root) == 2
    assert (d / "job.json").read_bytes() == before
    assert not (d / "result.json").exists() and (d / "log.txt").read_text() == ""


def test_write_retries_a_windows_sharing_violation(tmp_path, monkeypatch):
    """Review P25: on Windows a replace refused for a moment (another process has job.json open) is tried again."""
    calls = []
    real = os.replace

    def flaky(a, b):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("in use")
        return real(a, b)
    monkeypatch.setattr(jobs.os, "replace", flaky)
    monkeypatch.setattr(jobs.portable, "WINDOWS", True)
    jobs._write(tmp_path / "job.json", {"a": 1})
    assert len(calls) == 3 and json.loads((tmp_path / "job.json").read_text()) == {"a": 1}
    monkeypatch.setattr(jobs.portable, "WINDOWS", False)
    calls.clear()
    with pytest.raises(PermissionError):
        jobs._write(tmp_path / "job.json", {"a": 2})
    assert len(calls) == 1


def test_pid_alive_zombie_is_not_alive():
    import subprocess
    import sys
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        deadline = time.time() + 10
        while portable.pid_alive(p.pid) and time.time() < deadline:     # exited, not yet reaped: a zombie
            time.sleep(0.02)
        assert not portable.pid_alive(p.pid)
        assert p.poll() is None or p.returncode == 0
    finally:
        p.wait()


@pytest.mark.parametrize("tool", ["draft", "rebuild"])
def test_a_draft_that_stops_leaves_no_unrun_step(ws, tool):
    """A draft or rebuild job whose run stops (here: the fake model has no answer) takes back the step it added, so the
    document stays on its last finished draft. Otherwise the next draft hangs off the unrun step and fails with
    "parent ... has not run" (seen on a team server, 2026-12-21)."""
    ws.responses.write_text("[]")
    before = sorted(s.id for s in list_steps("alpha"))
    started = jobs.start(ws.root, tool, "alpha", [["add", "alpha", "revise", "--body", "Shorter."],
                                                  ["run", "alpha", "{step}", "--no-review", "--no-steps"]], stop_on=1)
    st = wait(started["job"], ws.root)
    assert st["status"] == "done" and st["code"] == 1, st
    assert sorted(s.id for s in list_steps("alpha")) == before          # the unrun step is gone
    res = jobs.result(started["job"], ws.root)
    assert len(res["dropped"]) == 1 and res["dropped"][0] not in before, res
    # the next draft runs on the last finished one
    ws.responses.write_text(json.dumps([f"<text>{REVISED}</text>"]))
    again = jobs.start(ws.root, tool, "alpha", [["add", "alpha", "revise", "--body", "Shorter."],
                                                ["run", "alpha", "{step}", "--no-review", "--no-steps"]], stop_on=1)
    st = wait(again["job"], ws.root)
    assert st["status"] == "done" and st["code"] == 0, (st, jobs.result(again["job"], ws.root))


def test_other_jobs_keep_a_stopped_step(ws):
    """A job that is not a single draft (a loop, a branch, a hand-made list) keeps its stopped step: its printed
    command finishes it later."""
    ws.responses.write_text("[]")
    before = sorted(s.id for s in list_steps("alpha"))
    started = jobs.start(ws.root, "loop", "alpha", [["add", "alpha", "revise", "--body", "Shorter."],
                                                    ["run", "alpha", "{step}", "--no-review", "--no-steps"]], stop_on=1)
    wait(started["job"], ws.root)
    assert len(list_steps("alpha")) == len(before) + 1
