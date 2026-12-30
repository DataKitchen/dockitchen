"""Step 2.6 M0, Task 10: the jobs table and the executor: caps, the busy result, cancel, reconcile, pause."""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

import json_cases
from dockitchen import jobs, portable
from dockitchen.identity import Requester
from dockitchen.server import dbupgrade
from dockitchen.server.config import Caps, ModelSetting, ServerConfig
from dockitchen.server.executor import Executor
from dockitchen.server.busy import Busy

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX process groups")

# In a worker or a job's call (a sitecustomize on PYTHONPATH, which conftest hands workers): JOB_TEST_BLOCK_DIR makes the
# model call start a helper in a session of its own and wait forever (a file named for the call's pid holds the helper's),
# or until the file JOB_TEST_RELEASE exists (then the call fails);
# JOB_TEST_DUMP dumps the worker's environment.
HOOK = """import os, sys
dump = os.environ.get("JOB_TEST_DUMP")
if dump and sys.argv[1:3] == ["job", "run"]:
    import json
    open(dump + "." + sys.argv[3], "w").write(json.dumps(dict(os.environ)))
d = os.environ.get("JOB_TEST_BLOCK_DIR")
if d and sys.argv[1:3] == ["--json", "run"]:
    import subprocess, time
    from dockitchen.backends import fake
    def complete(self, system, user, model, read_dirs=None):
        helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], start_new_session=True)
        with open(os.path.join(d, str(os.getpid())), "w") as f:
            f.write(str(helper.pid))
        release = os.environ.get("JOB_TEST_RELEASE")
        while not (release and os.path.exists(release)):
            time.sleep(0.05)
        os.kill(helper.pid, 9)
        raise RuntimeError("released")
    fake.FakeBackend.complete = complete
"""

ME = Requester("aarthy", "Aarthy", "aarthy@example.com", "mcp")
T0 = dt.datetime(2026, 12, 18, 12, 0, tzinfo=dt.timezone.utc)

TEST_CAPS = Caps(server=2, subscription=2, api=4)     # a default argument of mk's make(); Caps is frozen


def git(root: Path, *args: str, env: dict | None = None) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True,
                          env={**os.environ, **env} if env else None).stdout


def build_ws(base: Path, monkeypatch=None):
    f = json_cases.build(base)
    for doc in ("beta", "gamma"):
        json_cases._must(["new", doc, "--template", "post", "--input", f"title={doc}", "--input", "audience=x"],
                         f.env, f.root)
    git(f.root, "add", "-A", env=f.env)
    git(f.root, "commit", "-qm", "more docs", env=f.env)        # as the fixture's git user (its $HOME's .gitconfig)
    return f


@pytest.fixture
def ws(tmp_path, monkeypatch):
    f = build_ws(tmp_path / "a")
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    return f


@pytest.fixture
def hook(tmp_path, monkeypatch):
    """Workers get the test hook (conftest hands them PYTHONPATH and the JOB_TEST_ variables)."""
    d = tmp_path / "hook"
    d.mkdir()
    (d / "sitecustomize.py").write_text(HOOK)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(d), os.environ.get("PYTHONPATH")])))


@pytest.fixture
def hooked(tmp_path, hook, monkeypatch):
    """The folder the blocked calls note their pids in."""
    pids = tmp_path / "pids"
    pids.mkdir()
    monkeypatch.setenv("JOB_TEST_BLOCK_DIR", str(pids))
    return pids


@pytest.fixture
def engines(pg):
    made = []

    def make(uri=None):
        eng = create_engine(uri or pg)
        dbupgrade.upgrade(eng)
        made.append(eng)
        return eng
    yield make
    for e in made:
        e.dispose()


@pytest.fixture
def clock():
    box = [T0]

    class Clock:
        def __call__(self):
            return box[0]

        def set(self, t):
            box[0] = t
    return Clock()


@pytest.fixture
def mk(ws, engines, clock, tmp_path):
    """Executor factory; at the end every job still running is stopped and no helper is left."""
    made = []

    def make(workspace=None, engine=None, caps=TEST_CAPS, kind=None, models=None, **cfg):
        w = workspace or ws
        config = ServerConfig(state_dir=tmp_path / "state", workspace=w.root, caps=caps,
                              models=models or ModelSetting(backend="fake"), **cfg)
        ex = Executor(engine or engines(), w.root, config,
                      kind or (lambda b: "subscription" if b == "claude-cli" else "api"), clock=clock)
        made.append(ex)
        return ex
    yield make
    for ex in made:
        ex.stop(drain=False)
        with ex.engine.connect() as c:
            ids = [r[0] for r in c.execute(text("SELECT id FROM job WHERE status = 'running'"))]
        for jid in ids:
            try:
                ex.cancel(jid, ME)
            except Exception:
                pass
    for proc in list(jobs._procs.values()):
        try:
            portable.kill_group(proc)
        except Exception:
            pass
    time.sleep(0.2)
    for f in (tmp_path / "pids").glob("*") if (tmp_path / "pids").is_dir() else ():
        try:
            os.kill(int(f.read_text()), signal.SIGKILL)
        except (OSError, ValueError):
            pass


def req(doc="alpha", backend="claude-cli", tool="rebuild", calls=None, requester=ME):
    calls = calls or [["add", doc, "revise", "--body", "Shorter."], ["run", doc, "{step}", "--no-review", "--no-steps"]]
    return jobs.JobRequest(tool=tool, doc=doc, calls=calls, files={}, requester=requester, backend=backend,
                           estimate_calls=1)


def quick(doc="alpha", backend="claude-cli"):
    return req(doc, backend, "status", [["status", doc]])


def rows(ex):
    with ex.engine.connect() as c:
        return {r.id: r for r in c.execute(text("SELECT * FROM job ORDER BY created"))}


def status_of(ex, job):
    return rows(ex)[job].status


def until(ex, cond, timeout=90):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        ex.tick()
        if cond():
            return
        time.sleep(0.1)
    raise AssertionError(f"timed out: {[(r.doc, r.status) for r in rows(ex).values()]}")


def blocked(pids: Path, n: int) -> list[tuple[int, int]]:
    """Wait until `n` calls are blocked: [(call pid, helper pid)]."""
    end = time.monotonic() + 90
    while time.monotonic() < end:
        found = [(int(f.name), int(f.read_text())) for f in pids.iterdir() if f.read_text()]
        if len(found) >= n:
            return found
        time.sleep(0.05)
    raise AssertionError(f"only {len(list(pids.iterdir()))} calls blocked")


def gone(pid: int, timeout: float = 10) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        if not out or out.startswith("Z"):
            return True
        time.sleep(0.05)
    return False


def test_second_job_same_doc_busy_other_docs_queue(mk, hooked):
    ex = mk(caps=Caps(server=2, subscription=2, api=4))
    first = ex.submit(req("alpha"))
    assert first["status"] == "queued" and first["doc"] == "alpha" and first["position"] == 1
    with pytest.raises(Busy) as busy:
        ex.submit(req("alpha"))
    assert busy.value.result["job"] == first["job"]
    assert busy.value.result["busy"] and busy.value.result["by"] == "Aarthy"
    assert busy.value.result["line"].startswith("Busy: Aarthy (via Claude Code) is running Rebuild (started ")
    ex.submit(req("beta"))
    third = ex.submit(req("gamma"))
    assert third["position"] == 3
    ex.tick()
    by_doc = {r.doc: r.status for r in rows(ex).values()}
    assert by_doc == {"alpha": "running", "beta": "running", "gamma": "queued"}
    with pytest.raises(Busy):               # a running doc is busy too
        ex.submit(req("beta"))


def test_backend_cap(mk, hooked):
    ex = mk(caps=Caps(server=4, subscription=1, api=4))
    ex.submit(req("alpha", "claude-cli"))
    ex.submit(req("beta", "claude-cli"))
    ex.submit(req("gamma", "anthropic"))
    ex.tick()
    assert {r.doc: r.status for r in rows(ex).values()} == {"alpha": "running", "beta": "queued", "gamma": "running"}


def test_server_cap_holds_even_under_backend_caps(mk, hooked):
    ex = mk(caps=Caps(server=1, subscription=2, api=4))
    ex.submit(req("alpha"))
    ex.submit(req("beta"))
    ex.tick()
    assert sorted(r.status for r in rows(ex).values()) == ["queued", "running"]


def test_queued_job_json_starts_queued_and_runs_in_created_order(mk):
    ex = mk(caps=Caps(server=1, subscription=1, api=1))
    a = ex.submit(quick("alpha"))["job"]
    b = ex.submit(quick("beta"))["job"]
    assert jobs.status(a, ex.root)["status"] == "queued"
    ex.tick()
    assert (status_of(ex, a), status_of(ex, b)) == ("running", "queued")     # created order, one at a time
    until(ex, lambda: status_of(ex, b) == "done")
    r = rows(ex)
    assert r[a].status == "done" and r[a].finished and r[a].started and r[a].pid


def test_failed_job_row_carries_its_error(mk):
    ex = mk()
    j = ex.submit(quick("nosuchdoc"))["job"]
    until(ex, lambda: status_of(ex, j) == "failed")
    assert rows(ex)[j].error


def test_cancel_mid_run_leaves_no_child_and_row_cancelled(mk, ws, hooked):
    ex = mk()
    heads = (ws.docs / "alpha" / "heads.yaml")
    before_steps = jobs.step_ids(ws.root, "alpha")
    porcelain = lambda: git(ws.root, "status", "--porcelain", "--", ":!docs/alpha/flow")    # flow/ is a cache every command rewrites
    before_porcelain = porcelain()
    before_heads = heads.read_bytes() if heads.exists() else None
    j = ex.submit(req("alpha"))["job"]
    ex.tick()
    (call, helper), = blocked(hooked, 1)
    worker = rows(ex)[j].pid
    assert worker and os.getpgid(worker) == worker
    tree = set(jobs._tree(worker))
    assert {call, helper} <= tree
    t0 = time.monotonic()
    out = ex.cancel(j, ME)
    assert out["status"] == "cancelled" and time.monotonic() - t0 < jobs.CANCEL_GRACE_S + 5
    assert all(gone(p) for p in tree)                                        # a: no process of the tree is left
    with pytest.raises(ProcessLookupError):
        os.killpg(worker, 0)
    assert status_of(ex, j) == "cancelled"                                    # b
    assert porcelain() == before_porcelain                                    # c: nothing half-written stays
    assert jobs.step_ids(ws.root, "alpha") == before_steps                    # d: the document is as it was
    assert (heads.read_bytes() if heads.exists() else None) == before_heads
    assert not portable.lock_held(ws.root / jobs.DIR / j / jobs.ALIVE)
    time.sleep(0.6)
    ex.tick()
    assert status_of(ex, j) == "cancelled"                                    # no later settle overwrites it


def test_cancel_queued_job(mk):
    ex = mk()
    j = ex.submit(req("alpha"))["job"]
    assert ex.cancel(j, ME)["status"] == "cancelled"
    assert status_of(ex, j) == "cancelled" and jobs.status(j, ex.root)["status"] == "cancelled"
    ex.tick()
    assert status_of(ex, j) == "cancelled"
    ex.submit(req("alpha"))                 # the doc is free again


def kill_worker(ex, j, helper):
    worker = rows(ex)[j].pid
    os.killpg(worker, signal.SIGKILL)
    os.kill(helper, signal.SIGKILL)
    proc = jobs._procs.pop(j, None)
    if proc is not None:
        proc.wait(timeout=10)
    deadline = time.time() + 10                 # SIGKILL is asynchronous: wait until both are really gone, or the
    while time.time() < deadline and (portable.pid_alive(worker) or portable.pid_alive(helper)):   # lock may still be held
        time.sleep(0.02)


def test_reconcile_marks_lost_and_requeues_uncommitted(mk, ws, hooked):
    ex = mk()
    before = jobs.step_ids(ws.root, "alpha")
    j = ex.submit(req("alpha"))["job"]
    ex.tick()
    (call, helper), = blocked(hooked, 1)
    assert len(jobs.step_ids(ws.root, "alpha")) == len(before) + 1          # the call had added its step
    kill_worker(ex, j, helper)
    restarted = mk()                                                          # the server restarted
    assert restarted.reconcile() == [j]
    row = rows(restarted)[j]
    assert row.status == "queued" and row.made_commit is False and row.pid is None
    assert jobs.step_ids(ws.root, "alpha") == before                          # what it left half done is dropped
    assert jobs.status(j, ws.root)["status"] == "queued"
    assert rows(restarted)[j].created == rows(ex)[j].created                  # it keeps its place


def test_reconcile_lost_with_commit_not_requeued(mk, ws, hooked):
    ex = mk()
    j = ex.submit(req("alpha"))["job"]
    ex.tick()
    (call, helper), = blocked(hooked, 1)
    jobs._update(ws.root / jobs.DIR / j, made_commit=True, cost_usd=0.25)
    kill_worker(ex, j, helper)
    restarted = mk()
    assert restarted.reconcile() == [j]
    row = rows(restarted)[j]
    assert row.status == "lost" and row.made_commit is True and float(row.cost_usd) == 0.25
    restarted.tick()
    assert status_of(restarted, j) == "lost"


def test_reconcile_leaves_a_live_worker_alone(mk, hooked):
    ex = mk()
    j = ex.submit(req("alpha"))["job"]
    ex.tick()
    blocked(hooked, 1)
    restarted = mk()
    assert restarted.reconcile() == []
    assert status_of(restarted, j) == "running"


CLAUDE_SHIM = '''#!%s
import json, sys
sys.stdin.read()
print(json.dumps({"type": "result", "is_error": True, "result": %r}))
sys.exit(1)
''' % (sys.executable, "%s")


CLI = ModelSetting(backend="claude-cli")


def hit_limit(tmp_path, monkeypatch, message):
    """Model calls answer with `message` (a usage limit) from a claude shim on PATH."""
    b = tmp_path / "limitbin"
    b.mkdir(exist_ok=True)
    (b / "claude").write_text(CLAUDE_SHIM.replace("%s", message))
    (b / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{b}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("WRITER_BACKEND", "claude-cli")


def limited(ex, doc, backend="claude-cli"):
    j = ex.submit(req(doc, backend))["job"]
    until(ex, lambda: status_of(ex, j) == "queued" and rows(ex)[j].claimed is None and pauses(ex))
    return j


def pauses(ex):
    with ex.engine.connect() as c:
        return {r.backend: r.until for r in c.execute(text("SELECT backend, until FROM backend_pause"))}


def test_paused_backend_holds_queue_and_requeues(mk, monkeypatch, clock, tmp_path):
    ex = mk(caps=Caps(server=1, subscription=1, api=1), models=CLI)
    resets = T0 + dt.timedelta(hours=2)
    hit_limit(tmp_path, monkeypatch, f"Claude AI usage limit reached|{int(resets.timestamp())}")
    a = limited(ex, "alpha")
    assert pauses(ex) == {"claude-cli": resets}
    assert rows(ex)[a].resets_at == resets
    b = ex.submit(req("beta"))["job"]
    g = ex.submit(quick("gamma", "fake"))["job"]
    until(ex, lambda: status_of(ex, g) == "done")                              # a backend that is not paused goes on
    assert status_of(ex, a) == "queued" and status_of(ex, b) == "queued"      # the pause holds the queue
    clock.set(resets + dt.timedelta(seconds=1))
    ex.tick()
    assert pauses(ex) == {}
    r = rows(ex)
    assert r[a].status == "running" and r[b].status == "queued"               # the head of the queue goes first, by created


def test_pause_without_reset_uses_15_minutes(mk, monkeypatch, clock, tmp_path):
    ex = mk(models=CLI)
    hit_limit(tmp_path, monkeypatch, "5-hour limit reached")
    limited(ex, "alpha")
    assert pauses(ex) == {"claude-cli": T0 + dt.timedelta(minutes=15)}


def test_pause_is_configurable_and_lifts(mk, clock):
    ex = mk(pause_retry_s=60)
    ex.pause("claude-cli", T0 + dt.timedelta(seconds=60))
    ex.submit(quick("alpha"))
    ex.tick()
    assert [r.status for r in rows(ex).values()] == ["queued"]
    clock.set(T0 + dt.timedelta(seconds=61))
    until(ex, lambda: [r.status for r in rows(ex).values()] == ["done"])


def test_executors_of_two_instances_independent(mk, tmp_path, monkeypatch, pg, engines, hooked):
    eng_b_uri = make_url(pg).set(database="instance_b")
    ctl = create_engine(pg, isolation_level="AUTOCOMMIT")
    with ctl.connect() as c:
        c.execute(text("DROP DATABASE IF EXISTS instance_b"))
        c.execute(text("CREATE DATABASE instance_b"))
    ctl.dispose()
    other = build_ws(tmp_path / "b")
    a = mk()
    b = mk(workspace=other, engine=engines(eng_b_uri.render_as_string(hide_password=False)))
    a.submit(req("alpha"))
    b.submit(req("alpha"))                  # no Busy: instance B has its own table
    assert len(rows(a)) == 1 and len(rows(b)) == 1
    a.tick()
    assert [r.status for r in rows(a).values()] == ["running"] and [r.status for r in rows(b).values()] == ["queued"]


def test_worker_env_built_by_worker_env(mk, hook, monkeypatch, tmp_path):
    dump = tmp_path / "dump"
    monkeypatch.setenv("JOB_TEST_DUMP", str(dump))
    monkeypatch.setenv("DOCKITCHEN_SERVER_SESSION_KEY", "sk")
    monkeypatch.setenv("DOCKITCHEN_SERVER_DATABASE_URL", "postgresql://secret")
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    monkeypatch.setenv("DK_CLAUDE", "claude-token")
    monkeypatch.setenv("DK_ANTHROPIC", "anthropic-key")
    models = ModelSetting(backend="claude-cli", default="claude-cli:claude-sonnet-5-5",
                          secret={"CLAUDE_CODE_OAUTH_TOKEN": "DK_CLAUDE", "ANTHROPIC_API_KEY": "DK_ANTHROPIC"})
    ex = mk(models=models)
    j = ex.submit(quick("alpha"))["job"]
    until(ex, lambda: status_of(ex, j) == "done")
    env = json.loads(Path(f"{dump}.{j}").read_text())
    assert env["DOCKITCHEN_USER"] == "aarthy" and env["GIT_AUTHOR_EMAIL"] == "aarthy@example.com"
    assert env["DOCKITCHEN_WORKSPACE"] == str(ex.root)
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "claude-token"                  # the one backend's credential
    assert env["WRITER_BACKEND"] == "claude-cli"
    for k in ("ANTHROPIC_API_KEY", "DOCKITCHEN_SERVER_SESSION_KEY", "DOCKITCHEN_SERVER_DATABASE_URL", "DATABASE_URL", "DK_CLAUDE",
              "DK_ANTHROPIC"):
        assert k not in env


def test_worker_env_names_only_the_backends_the_config_names(mk, hook, monkeypatch, tmp_path):
    dump = tmp_path / "dump"
    monkeypatch.setenv("JOB_TEST_DUMP", str(dump))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "tok")
    ex = mk(models=ModelSetting(backend="claude-cli"))
    j = ex.submit(quick("alpha"))["job"]
    until(ex, lambda: status_of(ex, j) == "done")
    env = json.loads(Path(f"{dump}.{j}").read_text())
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "tok" and "ANTHROPIC_API_KEY" not in env


def test_cli_cancel_uses_same_grace(ws, hooked, monkeypatch):
    assert not hasattr(jobs, "KILL_WAIT") and jobs.CANCEL_GRACE_S == 10
    seen = []
    real = jobs.terminate_group

    def spy(pgid, grace=jobs.CANCEL_GRACE_S):
        seen.append(grace)
        return real(pgid, grace)
    monkeypatch.setattr(jobs, "terminate_group", spy)
    started = jobs.start(ws.root, "rebuild", "alpha", [["add", "alpha", "revise", "--body", "Shorter."],
                                                      ["run", "alpha", "{step}", "--no-review", "--no-steps"]],
                         estimate_calls=1)
    try:
        blocked(hooked, 1)
        jobs.cancel(started["job"], ws.root)
    finally:
        for proc in list(jobs._procs.values()):
            portable.kill_group(proc)
    assert seen == [jobs.CANCEL_GRACE_S]


def test_terminate_group_takes_the_tree_down(tmp_path):
    """A worker whose child lives in a session of its own: nothing is left after terminate_group."""
    code = ("import subprocess, sys, time\n"
            "h = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'], start_new_session=True)\n"
            "open(sys.argv[1], 'w').write(str(h.pid))\n"
            "time.sleep(600)\n")
    pidfile = tmp_path / "helper"
    import sys
    proc = portable.popen_group([sys.executable, "-c", code, str(pidfile)])
    end = time.monotonic() + 20
    while not (pidfile.exists() and pidfile.read_text()) and time.monotonic() < end:
        time.sleep(0.05)
    helper = int(pidfile.read_text())
    jobs.terminate_group(proc.pid, grace=2)
    proc.wait(timeout=5)
    assert gone(helper)


def test_terminate_group_kills_what_ignores_term(tmp_path):
    import sys
    code = ("import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "open(%r, 'w').write('up')\ntime.sleep(600)\n") % str(tmp_path / "up")
    proc = portable.popen_group([sys.executable, "-c", code])
    end = time.monotonic() + 20
    while not (tmp_path / "up").exists() and time.monotonic() < end:
        time.sleep(0.05)
    time.sleep(0.2)
    t0 = time.monotonic()
    jobs.terminate_group(proc.pid, grace=1)
    proc.wait(timeout=5)
    assert 0.9 < time.monotonic() - t0 < 5


def test_estimate_calls_per_tool(ws):
    est = jobs.estimate_calls
    # the reviewers, then the meta-review and its apply (the template applies the meta-reviewer's picks on its own)
    assert est("review", {"doc": "alpha", "reviewers": ["a", "b", "c"]}, ws.root) == 5
    assert est("review", {"doc": "alpha"}, ws.root) == 3                     # the template's panel: one reviewer (editor)
    assert est("comment_add", {"doc": "alpha", "body": "x"}, ws.root) == 0
    assert est("draft", {"doc": "alpha", "instruction": "x"}, ws.root) == 1
    assert est("run_step", {"doc": "alpha", "step": "s001"}, ws.root) == 1
    assert est("apply_points", {"doc": "alpha"}, ws.root) == 1
    assert est("loop", {"doc": "alpha", "max_calls": 9}, ws.root) == 9
    assert est("make_image", {"doc": "alpha", "max_calls": 4}, ws.root) == 4
    assert est("status", {"doc": "alpha"}, ws.root) == 0
    assert est("nonsense", {}, ws.root) == 0


def test_job_request_defaults():
    r = req()
    assert r.stop_on == 2 and isinstance(r, jobs.JobRequest)


REVISED = "<text># A title\n\n## Intro\n\nFewer words.\n\n## FAQ\n\nA question.\n</text>"


def step_dirs(ws, doc="alpha"):
    return sorted(p.name for p in (ws.docs / doc / "build").iterdir())


def test_paused_multi_call_job_resumes_with_one_step_and_no_orphan(mk, ws, monkeypatch, clock, tmp_path):
    ex = mk(models=CLI)
    before, dirs = jobs.step_ids(ws.root, "alpha"), step_dirs(ws)
    resets = T0 + dt.timedelta(hours=1)
    hit_limit(tmp_path, monkeypatch, f"Claude AI usage limit reached|{int(resets.timestamp())}")
    j = limited(ex, "alpha")
    assert jobs.step_ids(ws.root, "alpha") == before and step_dirs(ws) == dirs       # the unfinished add was dropped
    job = jobs._load(ws.root / jobs.DIR / j)
    assert job["status"] == "queued" and "made_commit" not in job and job["added_steps"] == []
    ex.cfg = dataclasses.replace(ex.cfg, models=ModelSetting(backend="fake"))      # the server's backend is its config's
    ws.responses.write_text(json.dumps([REVISED]))
    clock.set(resets + dt.timedelta(seconds=1))
    until(ex, lambda: status_of(ex, j) == "done")
    after = jobs.step_ids(ws.root, "alpha")
    assert len(after) == len(before) + 1
    assert len(step_dirs(ws)) == len(dirs) + 1


def test_requeued_job_later_lost_is_handled_like_any_other(mk, ws, hooked, monkeypatch, clock, tmp_path):
    ex = mk()
    j = ex.submit(req("alpha"))["job"]
    ex.tick()
    (call, helper), = blocked(hooked, 1)
    d = ws.root / jobs.DIR / j
    kill_worker(ex, j, helper)
    for f in hooked.iterdir():
        f.unlink()
    jobs._update(d, made_commit=True)
    jobs._update(d, status="paused", usage_limit={"backend": "claude-cli", "resets_at": None})
    ex.tick()                                                                         # paused: requeued
    assert status_of(ex, j) == "queued" and rows(ex)[j].made_commit is False
    assert "made_commit" not in jobs._load(d) and "start_head" not in jobs._load(d)
    clock.set(T0 + dt.timedelta(minutes=16))
    until(ex, lambda: status_of(ex, j) == "running")
    assert jobs._load(d)["start_head"]                                                # fresh at this start
    kill_worker(ex, j, blocked(hooked, 1)[0][1])
    restarted = mk()
    assert restarted.reconcile() == [j]
    assert status_of(restarted, j) == "queued"                                        # uncommitted: queued again


def test_worker_lost_between_add_and_run_ends_with_step_dropped(mk, ws, hooked):
    ex = mk()
    before = jobs.step_ids(ws.root, "alpha")
    j = ex.submit(req("alpha"))["job"]
    ex.tick()
    (call, helper), = blocked(hooked, 1)
    assert len(jobs.step_ids(ws.root, "alpha")) == len(before) + 1                    # `add` ran, `run` is blocked
    jobs._update(ws.root / jobs.DIR / j, made_commit=True)                            # HEAD moved with the add
    kill_worker(ex, j, helper)
    restarted = mk()
    assert restarted.reconcile() == [j]
    assert status_of(restarted, j) == "lost"
    assert jobs.step_ids(ws.root, "alpha") == before


def test_pause_is_keyed_by_the_canonical_backend_name(mk, clock):
    from dockitchen.backends import ALIASES
    alias, canon = next(iter(ALIASES.items()))
    ex = mk()
    ex.pause(alias, T0 + dt.timedelta(minutes=5))
    assert pauses(ex) == {canon: T0 + dt.timedelta(minutes=5)}
    ex.submit(req("alpha", alias))
    ex.tick()
    assert [r.status for r in rows(ex).values()] == ["queued"]


# --- Task 11: budgets at submit and at claim, spend from job.json ---

from sqlalchemy.orm import Session  # noqa: E402
from decimal import Decimal  # noqa: E402
from dockitchen.server.busy import BudgetExceeded  # noqa: E402
from dockitchen.server.models import Job  # noqa: E402

def _req(ws, doc="beta", n=1):
    return jobs.JobRequest(tool="draft", doc=doc, calls=[["status"]], files={}, requester=ME,
                           backend="claude-cli", estimate_calls=n)


def test_executor_refuses_at_submit_with_the_budget_result(mk, ws):
    from dockitchen.server.config import Budgets as Bu
    ex = mk(budgets=Bu(daily_calls=5, api_monthly_usd=10.0))
    with pytest.raises(BudgetExceeded) as e:
        ex.submit(_req(ws, n=6))
    r = e.value.result
    assert r["budget"] == "daily" and r["resets_at"] == "2026-12-19T00:00:00+00:00"
    assert r["error"] == "budget reached: 0 of 5 model calls today (6 more requested)"
    assert not list((ws.root / jobs.DIR).glob("*/job.json"))


def test_executor_leaves_row_queued_when_claim_is_over_budget(mk, ws, clock):
    from dockitchen.server.config import Budgets as Bu
    ex = mk(budgets=Bu(daily_calls=5, api_monthly_usd=10.0))
    out = ex.submit(_req(ws, n=3))
    with Session(ex.engine) as s:
        s.add(Job(id="direct", tool="draft", requester_id=ME.user_id, backend="claude-cli", estimate_calls=4,
                  claimed=clock(), status="done"))
        s.commit()
    ex.tick()
    with Session(ex.engine) as s:
        assert s.get(Job, out["job"]).status == "queued"


def test_settle_adds_cost_to_the_row(mk, ws, clock):
    ex = mk()
    out = ex.submit(_req(ws, n=1))
    with Session(ex.engine) as s:
        s.get(Job, out["job"]).status, s.get(Job, out["job"]).claimed = "running", clock()
        s.commit()
    jobs._update(ws.root / jobs.DIR / out["job"], status="done", cost_usd=1.25)
    ex.tick()
    with Session(ex.engine) as s:
        row = s.get(Job, out["job"])
        assert row.status == "done" and row.cost_usd == Decimal("1.25")


def _call_md(ws, cost, run="r1"):
    d = jobs._docs_dir(ws.root) / "alpha" / "build" / "s9" / "runs" / run
    d.mkdir(parents=True, exist_ok=True)
    (d / "call.md").write_text(f"call 1: backend anthropic\n  cost: ${cost:.4f}\n")


def test_cancel_after_a_priced_call_records_its_cost(mk, ws, hooked):
    ex = mk()
    j = ex.submit(req("alpha"))["job"]
    ex.tick()
    blocked(hooked, 1)
    _call_md(ws, 0.4)
    ex.cancel(j, ME)
    assert float(rows(ex)[j].cost_usd) == pytest.approx(0.4)
    assert jobs._load(ws.root / jobs.DIR / j)["cost_usd"] == pytest.approx(0.4)


def test_lost_worker_records_the_cost_of_calls_made(mk, ws, hooked):
    ex = mk()
    j = ex.submit(req("alpha"))["job"]
    ex.tick()
    (call, helper), = blocked(hooked, 1)
    jobs._update(ws.root / jobs.DIR / j, made_commit=True)
    _call_md(ws, 0.25)
    kill_worker(ex, j, helper)
    restarted = mk()
    assert restarted.reconcile() == [j]
    row = rows(restarted)[j]
    assert row.status == "lost" and float(row.cost_usd) == pytest.approx(0.25)


def test_running_job_spend_counts_against_the_monthly_cap(mk, ws, hooked):
    from dockitchen.server.config import Budgets as Bu
    ex = mk(budgets=Bu(daily_calls=100, api_monthly_usd=1.0), kind=lambda b: "api")
    ex.submit(req("alpha"))
    ex.tick()
    blocked(hooked, 1)
    ex.submit(req("beta"))                      # nothing spent yet: accepted
    _call_md(ws, 1.5)
    with pytest.raises(BudgetExceeded) as e:
        ex.submit(req("gamma"))
    assert e.value.result["budget"] == "monthly"


def test_worker_backend_is_the_servers_choice(mk, ws, monkeypatch):
    """WRITER_BACKEND in the server's own environment, or a user-config backend, never picks a server job's backend."""
    monkeypatch.setenv("WRITER_BACKEND", "anthropic")
    ex = mk(models=ModelSetting(default="claude-cli:claude-sonnet-5-5"))
    assert ex._worker_env("claude-cli", None)["WRITER_BACKEND"] == "claude-cli"
    ex = mk(models=ModelSetting(backend="fake"))
    assert ex._worker_env("fake", None)["WRITER_BACKEND"] == "fake"
    assert mk(models=ModelSetting())._worker_env("claude-cli", None)["WRITER_BACKEND"] == "claude-cli"
    assert ex._worker_env("fake", None)["DOCKITCHEN_SERVER_JOB"] == "1"


def test_user_config_backend_has_no_effect_on_a_server_job(mk, ws, monkeypatch, tmp_path):
    uc = tmp_path / "user.yaml"
    uc.write_text("backend: anthropic\n")
    monkeypatch.setenv("DOCKITCHEN_USER_CONFIG", str(uc))
    env = mk(models=ModelSetting())._worker_env("claude-cli", None)
    assert env["WRITER_BACKEND"] == "claude-cli"


# ---- code_approval: off runs a worker's unapproved code; ask refuses it as before

UNAPPROVED_STEP = ('from pathlib import Path\n'
                   'def run(doc, target, note, ctx):\n'
                   '    Path(ctx.run_dir, "ran.txt").write_text("ran")\n'
                   '    return doc\n')


def _unapproved_step(ws) -> Path:
    code = ws.docs / json_cases.DOC / "recipe" / "code" / "step.py"
    code.parent.mkdir(parents=True, exist_ok=True)
    code.write_text(UNAPPROVED_STEP)
    json_cases.add_step(ws, "s002", after="s001", action="python", run="code/step.py")
    git(ws.root, "add", "-A")
    git(ws.root, "commit", "-qm", "an unapproved python step")
    return code


def _run_step(ex) -> str:
    j = ex.submit(req(backend="fake", calls=[["run", json_cases.DOC, "s002", "--no-review", "--no-steps"]]))["job"]
    until(ex, lambda: status_of(ex, j) in ("done", "failed"))
    return j


@pytest.mark.trust_gate
def test_code_approval_off_lets_a_worker_run_unapproved_code(mk, ws, monkeypatch):
    monkeypatch.delenv("DOCKITCHEN_TRUST", raising=False)
    _unapproved_step(ws)
    ex = mk(code_approval="off")
    assert ex._worker_env("fake", None)["DOCKITCHEN_TRUST"] == "all"
    assert ex._publish_env({}, None)["DOCKITCHEN_TRUST"] == "all"
    j = _run_step(ex)
    assert status_of(ex, j) == "done", rows(ex)[j].error
    assert list((ws.docs / json_cases.DOC).rglob("ran.txt"))
    assert not list(ws.root.glob(".dockitchen/trust/pending/*.json"))


@pytest.mark.trust_gate
def test_code_approval_ask_refuses_unapproved_code(mk, ws, monkeypatch):
    monkeypatch.delenv("DOCKITCHEN_TRUST", raising=False)
    _unapproved_step(ws)
    ex = mk()
    assert ex.cfg.code_approval == "ask"
    assert "DOCKITCHEN_TRUST" not in ex._worker_env("fake", None)
    assert "DOCKITCHEN_TRUST" not in ex._publish_env({}, None)
    j = _run_step(ex)
    assert status_of(ex, j) == "failed"
    assert "unapproved code: python-step" in (rows(ex)[j].error or "")
    assert not list((ws.docs / json_cases.DOC).rglob("ran.txt"))


@pytest.mark.trust_gate
def test_trust_variable_in_the_environment_wins_over_code_approval_off(mk, ws, monkeypatch):
    monkeypatch.setenv("DOCKITCHEN_TRUST", "refuse")
    assert mk(code_approval="off")._worker_env("fake", None)["DOCKITCHEN_TRUST"] == "refuse"


def test_view_of_a_job_that_just_finished_says_done_before_the_next_tick(mk):
    """0.6.2: MCP job_status read the jobs table, which only a tick settles, so the first poll after the worker wrote
    `done` still said running (and a tick held up by housekeeping made that longer). view() settles an ended job."""
    ex = mk()
    j = ex.submit(quick("alpha"))["job"]
    ex.tick()
    assert status_of(ex, j) == "running"
    end = time.monotonic() + 90
    while jobs._load(ex._folder(j)).get("status") == "running" and time.monotonic() < end:   # no tick meanwhile
        time.sleep(0.05)
    assert jobs._load(ex._folder(j))["status"] == "done"
    assert status_of(ex, j) == "running"        # the table has not caught up: no tick ran
    v = ex.view(j)
    assert v["status"] == "done", v
    assert status_of(ex, j) == "done" and rows(ex)[j].finished


def test_a_job_on_a_document_whose_last_job_just_ended_is_not_busy(mk):
    """0.6.2 (test_make_image_with_an_unapproved_maker_asks_then_runs on macOS CI): Run it restarts the refused job as
    soon as its job.json says it ended, but submit read the table, which the next tick settles: under a slow tick
    the restart was refused (busy), the trust dialog closed anyway and no image came. submit settles it first."""
    ex = mk()
    j = ex.submit(quick("alpha"))["job"]
    ex.tick()
    end = time.monotonic() + 90
    while jobs._load(ex._folder(j)).get("status") == "running" and time.monotonic() < end:   # no tick meanwhile
        time.sleep(0.05)
    assert status_of(ex, j) == "running"
    k = ex.submit(quick("alpha"))
    assert k["status"] == "queued" and status_of(ex, j) == "done"


def _job_json_at_finished_event(ex, monkeypatch) -> list:
    seen = []
    real = ex._finished_event

    def spy(status, doc, job_id, *rest):
        seen.append((status, jobs.status(job_id, ex.root)["status"]))
        return real(status, doc, job_id, *rest)
    monkeypatch.setattr(ex, "_finished_event", spy)
    return seen


def test_cancel_tells_the_page_only_once_job_json_says_cancelled(mk, monkeypatch):
    """0.6.2 (test_mcp_job_ui_buttons_disabled on macOS CI): the job_finished event went out before job.json said
    cancelled. The page refreshed on it, read the job as still live (Rebuild off, "Wait") and nothing refreshed it
    again. The event now follows job.json."""
    ex = mk()
    seen = _job_json_at_finished_event(ex, monkeypatch)
    j = ex.submit(req("alpha"))["job"]
    ex.cancel(j, ME)
    assert seen == [("cancelled", "cancelled")]


def test_cancel_of_a_running_job_tells_the_page_after_job_json(mk, hooked, monkeypatch):
    ex = mk()
    seen = _job_json_at_finished_event(ex, monkeypatch)
    j = ex.submit(req("alpha"))["job"]
    ex.tick()
    blocked(hooked, 1)
    ex.cancel(j, ME)
    assert seen == [("cancelled", "cancelled")]


# ---------- paid attribution (0.6.2): the matching after a job is a job of its own, under the budgets ----------

def _attribution_on(ws):
    import yaml
    from dockitchen import workspace
    wf = ws.root / "dockitchen.workspace.yaml"
    data = yaml.safe_load(wf.read_text()) or {}
    data.setdefault("defaults", {})["attribution"] = True
    wf.write_text(yaml.safe_dump(data, sort_keys=False))
    workspace._load.cache_clear()


def _ran_apply(ws, step="s900", run="001"):
    """A finished apply-review step of alpha, as a job's worker leaves it (step file, build/<step>/latest)."""
    docs = jobs._docs_dir(ws.root)
    steps = docs / "alpha" / "recipe" / "steps"
    (steps / f"{step}-apply.md").write_text(f"---\nid: {step}\nafter: s001\naction: apply-review\n"
                                            f"from_review: s001\n---\nDo it.\n")
    (docs / "alpha" / "build" / step / "runs" / run).mkdir(parents=True)
    (docs / "alpha" / "build" / step / "latest").write_text(run)
    return docs


def _settled_job(ex, ws, clock, step, n=1):
    """A job on alpha that ran `step`, claimed now and finished (job.json), not yet settled."""
    out = ex.submit(_req(ws, doc="alpha", n=n))
    with Session(ex.engine) as s:
        s.get(Job, out["job"]).status, s.get(Job, out["job"]).claimed = "running", clock()
        s.commit()
    jobs._update(ws.root / jobs.DIR / out["job"], status="done", ran_steps=[step])
    return out["job"]


def _stored(docs, step, run="001"):
    return json.loads((docs / "alpha" / ".state" / "attribution" / step / f"{run}.json").read_text())


def test_matching_after_a_job_is_queued_as_a_job_under_the_budgets(mk, ws, clock):
    from dockitchen.server.config import Budgets as Bu
    _attribution_on(ws)
    _ran_apply(ws)
    ex = mk(budgets=Bu(daily_calls=10, api_monthly_usd=10.0))
    first = _settled_job(ex, ws, clock, "s900")
    ex._settle()
    after = [r for r in rows(ex).values() if r.tool == "attribute"]
    assert len(after) == 1
    row = after[0]
    # its call is counted once, in the daily budget, by the estimate of the job it follows (`matching_calls`): not again
    assert row.doc is None and row.status == "queued" and row.estimate_calls == 0
    assert row.requester_id == rows(ex)[first].requester_id and row.backend == "claude-cli"
    assert jobs._load(ws.root / jobs.DIR / row.id)["calls"] == [["attribute", "alpha", "s900", "--after-job"]]


def test_matching_off_queues_nothing(mk, ws, clock):
    _ran_apply(ws)
    ex = mk()
    _settled_job(ex, ws, clock, "s900")
    ex._settle()
    assert not [r for r in rows(ex).values() if r.tool == "attribute"]


def test_a_budget_that_refuses_the_matching_at_submit_marks_it_failed(mk, ws, clock):
    from dockitchen import attribution
    from dockitchen.server.config import Budgets as Bu
    _attribution_on(ws)
    docs = _ran_apply(ws)
    ex = mk(budgets=Bu(daily_calls=1, api_monthly_usd=10.0))
    _settled_job(ex, ws, clock, "s900", n=1)         # the day's one call is spent
    with Session(ex.engine) as s:                    # and more: the person went over it meanwhile
        s.add(Job(id="direct", tool="draft", requester_id=ME.user_id, backend="claude-cli", estimate_calls=1,
                  claimed=clock(), status="done"))
        s.commit()
    ex._settle()
    assert not [r for r in rows(ex).values() if r.tool == "attribute"]
    got = _stored(docs, "s900")
    assert got["state"] == "failed" and got["error"].startswith("budget reached: 2 of 1 model calls today")
    assert attribution.job_targets({"calls": [["attribute", "alpha", "s900", "--after-job"]]}) == ("alpha", ["s900"])


def test_a_budget_that_refuses_the_matching_at_claim_ends_it_failed(mk, ws, clock):
    from dockitchen.server.config import Budgets as Bu
    _attribution_on(ws)
    docs = _ran_apply(ws)
    ex = mk(budgets=Bu(daily_calls=3, api_monthly_usd=10.0))
    out = ex.submit(jobs.JobRequest(tool="attribute", doc=None, calls=[["attribute", "alpha", "s900", "--after-job"]],
                                    files={}, requester=ME, backend="claude-cli", estimate_calls=1))
    with Session(ex.engine) as s:          # meanwhile the person spent the day's calls
        s.add(Job(id="direct", tool="draft", requester_id=ME.user_id, backend="claude-cli", estimate_calls=3,
                  claimed=clock(), status="done"))
        s.commit()
    ex._claim()
    row = rows(ex)[out["job"]]
    assert row.status == "failed" and row.error.startswith("budget reached")
    assert jobs._load(ws.root / jobs.DIR / out["job"])["status"] == "failed"
    got = _stored(docs, "s900")
    assert got["state"] == "failed" and got["error"].startswith("budget reached")


def test_a_draft_job_over_budget_at_claim_still_waits(mk, ws, clock):
    """Only the matching job ends at a refused claim; any other job stays queued, as before."""
    test_executor_leaves_row_queued_when_claim_is_over_budget(mk, ws, clock)


def test_publish_env_marks_a_person_only_from_the_jobs_flag(mk):
    """0.6.2 review: the app's account (`via: app`) is not a person's mark; job.json's `person` is (the Publish box)."""
    from dockitchen import live_gate
    ex = mk()
    app = dataclasses.replace(ME, via="app")
    assert live_gate.ENV not in ex._publish_env({"tool": "publish"}, app)          # a re-run of an agent's job
    assert ex._publish_env({"tool": "publish", "person": True}, app)[live_gate.ENV] == "1"
    assert ex._publish_env({"tool": "unpublish", "person": True}, ME)[live_gate.ENV] == "1"
    assert live_gate.ENV not in ex._publish_env({"tool": "rebuild", "person": True}, app)


# ---- 0.7.1: nothing slow runs under the row lock (the 0.6.2 review: "executor.view settles under the global lock while
# alerts are sent"). A settle or a cancel only changes rows under `_lock`; what it tells (alerts, the page's event, a ci
# job's announcement and worktree prune, the matching job) runs once the lock is let go, so a slow notify receiver or a
# git sync lock held by a push never holds up submit, cancel, claim or a status poll.

def _slow(ex, monkeypatch, name):
    """Make `ex.<name>` block until released; (entered, release)."""
    import threading
    entered, release = threading.Event(), threading.Event()

    def slow(*a, **k):
        entered.set()
        release.wait(30)
    monkeypatch.setattr(ex, name, slow)
    return entered, release


def _row_lock_free(ex, entered) -> bool:
    """While the slow hook is blocked, another row transition (report_lost takes the row lock) still completes."""
    import threading
    assert entered.wait(60), "the hook was never called"
    t = threading.Thread(target=ex.report_lost, args=("nobody",), daemon=True)
    t.start()
    t.join(3)
    return not t.is_alive()


def _ended_on_disk(ex, job_id, timeout=60):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if jobs.status(job_id, ex.root)["status"] in ("done", "failed"):
            return
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not end")


def test_a_status_poll_settles_and_alerts_outside_the_row_lock(mk, monkeypatch):
    import threading
    ex = mk()
    entered, release = _slow(ex, monkeypatch, "_alert")
    j = ex.submit(quick("nosuchdoc"))["job"]
    ex.tick()                                   # claims and starts it; the status of a missing document fails
    _ended_on_disk(ex, j)
    seen = {}
    poll = threading.Thread(target=lambda: seen.update(ex.view(j)), daemon=True)
    poll.start()                                # view settles the ended job (0.6.2) and so sends job_failed
    try:
        assert _row_lock_free(ex, entered)
    finally:
        release.set()
        poll.join(30)
    assert seen["status"] == "failed"


def test_cancelling_a_queued_job_tells_the_page_outside_the_row_lock(mk, monkeypatch):
    import threading
    ex = mk()
    entered, release = _slow(ex, monkeypatch, "_finished_event")
    j = ex.submit(req("alpha"))["job"]          # never ticked: it stays queued
    out = {}
    t = threading.Thread(target=lambda: out.update(ex.cancel(j, ME)), daemon=True)
    t.start()
    try:
        assert _row_lock_free(ex, entered)
    finally:
        release.set()
        t.join(30)
    assert out["status"] == "cancelled" and rows(ex)[j].status == "cancelled"


def test_a_settled_job_tells_once_and_in_order(mk, monkeypatch):
    """Settled from a poll and the tick at once, a failed job's event and alert go out once, the event first."""
    import threading
    ex = mk()
    told = []
    monkeypatch.setattr(ex, "_finished_event", lambda status, doc, job_id, *r: told.append(("event", job_id, status)))
    monkeypatch.setattr(ex, "_alert", lambda event, text: told.append(("alert", event)))
    j = ex.submit(quick("nosuchdoc"))["job"]
    ex.tick()
    _ended_on_disk(ex, j)
    ts = [threading.Thread(target=f, daemon=True) for f in (lambda: ex.view(j), ex._settle, lambda: ex.view(j))]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert told == [("event", j, "failed"), ("alert", "job_failed")]


# --- 0.7.1: a stop lets running jobs finish, for a while, then stops them cleanly (systemd's KillMode=mixed would
# SIGKILL them the moment serve exits) ---

def test_stop_jobs_waits_for_a_job_that_ends_in_time(mk, ws, hooked, monkeypatch, tmp_path):
    import threading
    release = tmp_path / "release"
    monkeypatch.setenv("JOB_TEST_RELEASE", str(release))
    ex = mk()
    j = ex.submit(req("alpha"))["job"]
    ex.tick()
    blocked(hooked, 1)
    threading.Timer(1.5, release.touch).start()
    t0 = time.monotonic()
    assert ex.stop_jobs(wait_s=30) == []                 # nothing had to be stopped
    assert 1.4 < time.monotonic() - t0 < 25
    assert status_of(ex, j) in ("done", "failed")        # it ended on its own and is settled before the database goes


def test_stop_jobs_stops_a_job_past_the_wait_and_queues_it_again(mk, ws, hooked):
    ex = mk()
    before = jobs.step_ids(ws.root, "alpha")
    j = ex.submit(req("alpha"))["job"]
    ex.tick()
    (call, helper), = blocked(hooked, 1)
    worker = rows(ex)[j].pid
    t0 = time.monotonic()
    assert ex.stop_jobs(wait_s=1) == [j]
    assert time.monotonic() - t0 < 1 + jobs.CANCEL_GRACE_S + 10
    assert gone(worker) and gone(call) and gone(helper)          # the call's own helper too (a session of its own)
    row = rows(ex)[j]
    assert row.status == "queued" and row.pid is None             # it runs whole on the next start
    assert jobs.step_ids(ws.root, "alpha") == before              # what it left half done is dropped
    assert jobs.status(j, ws.root)["status"] == "queued"
    restarted = mk()
    assert restarted.reconcile() == []                            # nothing left for the next start to find


def test_stop_jobs_keeps_the_commit_of_a_job_stopped_after_it_committed(mk, ws, hooked):
    ex = mk()
    j = ex.submit(req("alpha"))["job"]
    ex.tick()
    blocked(hooked, 1)
    jobs._update(ws.root / jobs.DIR / j, made_commit=True)
    assert ex.stop_jobs(wait_s=0) == [j]
    row = rows(ex)[j]
    assert row.status == "lost" and row.made_commit is True       # never run again on top of its commit


def test_stop_jobs_hurry_cuts_the_wait_short(mk, ws, hooked):
    """A second Ctrl-C (or SIGTERM) while serve waits for its jobs: stop them now."""
    import threading
    ex = mk()
    j = ex.submit(req("alpha"))["job"]
    ex.tick()
    blocked(hooked, 1)
    threading.Timer(0.5, ex.hurry).start()
    t0 = time.monotonic()
    assert ex.stop_jobs(wait_s=120) == [j]
    assert time.monotonic() - t0 < 0.5 + jobs.CANCEL_GRACE_S + 10


def test_stop_jobs_with_nothing_running_returns_at_once(mk):
    ex = mk()
    t0 = time.monotonic()
    assert ex.stop_jobs(wait_s=60) == []
    assert time.monotonic() - t0 < 5


# --- 0.7.1 server review: a stop cut off part way never leaves a document busy; publishes are never run twice ---

def _half_done(ex, ws, j, status, **extra):
    """The state a stop cut off mid-settle leaves: job.json already moved on (`status`), the row still `running`."""
    with ex.engine.begin() as c:
        c.execute(text("UPDATE job SET status = 'running', pid = 999999 WHERE id = :j"), {"j": j})
    jobs._update(ws.root / jobs.DIR / j, status=status, **extra)


def test_a_running_row_whose_job_was_already_queued_again_is_queued_on_the_next_start(mk, ws):
    """S1: `_rewind` wrote job.json `queued` (jobs.requeue) and the process died before the row's session committed:
    the next start's reconcile queues the row again, so the document is not busy forever."""
    ex = mk()
    j = ex.submit(quick("alpha"))["job"]
    _half_done(ex, ws, j, "queued")
    restarted = mk()
    restarted.reconcile()
    row = rows(restarted)[j]
    assert row.status == "queued" and row.pid is None
    restarted.tick()                                    # and it runs
    until(restarted, lambda: status_of(restarted, j) in ("done", "failed"))
    assert restarted.busy_answer("alpha") is None


def test_a_running_row_whose_job_was_already_cancelled_is_cancelled_on_the_next_start(mk, ws):
    ex = mk()
    j = ex.submit(quick("alpha"))["job"]
    _half_done(ex, ws, j, "cancelled", dropped=[])
    restarted = mk()
    restarted.reconcile()
    assert status_of(restarted, j) == "cancelled"
    assert restarted.busy_answer("alpha") is None
    restarted.tick()
    assert status_of(restarted, j) == "cancelled"


def test_a_cancel_cut_off_before_its_cleanup_finished_is_cleaned_up_on_the_next_start(mk, ws):
    """job.json `cancelled` without `dropped`: jobs.cancel never got to the end. The next start finishes its cleanup."""
    ex = mk()
    j = ex.submit(quick("alpha"))["job"]
    _half_done(ex, ws, j, "cancelled")
    restarted = mk()
    restarted.reconcile()
    assert status_of(restarted, j) == "cancelled"
    assert "dropped" in jobs._load(ws.root / jobs.DIR / j)
    assert restarted.busy_answer("alpha") is None


@pytest.mark.parametrize("tool", ["publish", "unpublish"])
def test_a_lost_publish_job_is_never_queued_again(mk, ws, tool, monkeypatch):
    """F3: a publish or unpublish stopped after its remote publish and before its commit would publish twice if it ran
    again: it is `lost`, its error says to check the destination first, and the failure alert goes out."""
    ex = mk()
    j = ex.submit(req("alpha", tool=tool, calls=[["status", "alpha"]]))["job"]
    _half_done(ex, ws, j, "lost")
    restarted = mk()
    told = []
    monkeypatch.setattr(restarted, "_failed_alert", lambda job_id, *a: told.append(job_id))
    restarted.reconcile()
    row = rows(restarted)[j]
    assert row.status == "lost"
    assert "check the destination" in row.error
    assert jobs._load(ws.root / jobs.DIR / j)["status"] != "queued"
    assert told == [j]
    restarted.tick()
    assert status_of(restarted, j) == "lost"


def test_settle_takes_the_rows_with_no_git_work_first(mk, ws, monkeypatch):
    """S1 (c): a stop's settle settles every row it can without git (done, failed, cancelled, queued) before those
    whose cleanup drops steps, so a cut-off settle leaves the fewest rows behind."""
    ex = mk()
    lost = ex.submit(quick("alpha"))["job"]
    done = ex.submit(quick("beta"))["job"]
    _half_done(ex, ws, lost, "lost")
    _half_done(ex, ws, done, "done", code=0)
    order = []
    real = ex._settle_one
    monkeypatch.setattr(ex, "_settle_one", lambda job_id, *a: (order.append(job_id), real(job_id, *a))[1])
    ex._settle(strict=True)
    assert order == [done, lost]


def test_settle_stops_at_its_deadline(mk, ws):
    """S1 (a): past the stop's deadline the settle leaves what is left to the next start (which now always recovers)."""
    ex = mk()
    j = ex.submit(quick("alpha"))["job"]
    _half_done(ex, ws, j, "lost")
    assert ex._settle(strict=True, deadline=time.monotonic() - 1) == []
    assert status_of(ex, j) == "running"


def test_stop_jobs_runs_once(mk, ws, monkeypatch):
    """F4: the lifespan and Prepared.close (run()'s finally) both call it; only the first does anything."""
    ex = mk()
    j = ex.submit(quick("alpha"))["job"]
    _half_done(ex, ws, j, "done", code=0)
    calls = []
    real = ex._settle
    monkeypatch.setattr(ex, "_settle", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    ex.stop_jobs(wait_s=0)
    ex.stop_jobs(wait_s=0)
    assert calls == [1]


def test_stop_jobs_does_not_wait_forever_for_a_stuck_pass(mk, ws):
    """F4: an executor pass still holding the tick lock (stop()'s join timed out) does not hold the stop up."""
    ex = mk()
    j = ex.submit(quick("alpha"))["job"]
    _half_done(ex, ws, j, "done", code=0)
    ex._tick_lock.acquire()
    try:
        t0 = time.monotonic()
        ex.stop_jobs(wait_s=0, deadline=time.monotonic() + 3)
        assert time.monotonic() - t0 < 6
    finally:
        ex._tick_lock.release()


def test_stop_jobs_holds_the_git_sync_lock_while_it_stops_a_worker(mk, ws, hooked, monkeypatch):
    """F2: as a cancel does, the stop takes the clone's git sync lock first, so a kill never lands mid-commit or
    mid-push."""
    from dockitchen import gitsync
    ex = mk()
    j = ex.submit(req("alpha"))["job"]
    ex.tick()
    blocked(hooked, 1)
    f = gitsync.lock_file(jobs._docs_dir(ws.root) / "alpha")
    assert f is not None
    seen = []
    real = jobs.stop_worker

    def stop_worker(job, d, grace=jobs.CANCEL_GRACE_S):
        with gitsync.hold(f, 0) as got:         # another thread: refused while the stop holds it
            seen.append(got)
        return real(job, d, grace)
    monkeypatch.setattr(jobs, "stop_worker", stop_worker)
    assert ex.stop_jobs(wait_s=0) == [j]
    assert seen == [False]


# --- 0.7.2 (T4, the 0.7.1 server review's F1): a settle's cleanup (a lost or paused worker's drops, which wait up to
# SYNC_WAIT for the clone's git sync lock and run `drop` subprocesses) runs after the row lock is let go, so a push in
# progress never holds up submit, cancel or a status poll. The lock order stays: the row lock is never taken while
# waiting for the git lock is part of the same step.

def _git_lock_held_elsewhere(folder):
    """Hold `folder`'s git sync lock in another thread; (release event, thread)."""
    import threading
    from dockitchen import gitsync
    f = gitsync.lock_file(folder)
    assert f is not None
    held, release = threading.Event(), threading.Event()

    def hold():
        with gitsync.hold(f):
            held.set()
            release.wait(60)
    t = threading.Thread(target=hold, daemon=True)
    t.start()
    assert held.wait(10)
    return release, t


@pytest.mark.parametrize("state", ["lost", "paused"])
def test_a_settle_waits_for_the_git_lock_outside_the_row_lock(mk, ws, monkeypatch, state):
    import threading
    ex = mk()
    j = ex.submit(quick("alpha"))["job"]
    _half_done(ex, ws, j, state)
    release, holder = _git_lock_held_elsewhere(jobs._docs_dir(ws.root) / "alpha")
    entered = threading.Event()
    real = jobs._sync_lock

    def sync_lock(folder, wait=None):
        entered.set()
        return real(folder, wait)
    monkeypatch.setattr(jobs, "_sync_lock", sync_lock)
    settle = threading.Thread(target=lambda: ex._settle(strict=True), daemon=True)
    settle.start()
    try:
        assert _row_lock_free(ex, entered)              # the cleanup waits on the git lock; the row lock is free
        assert status_of(ex, j) == "running"            # the row moves only once its cleanup is done
    finally:
        release.set()
        holder.join(10)
        settle.join(60)
    assert not settle.is_alive()
    assert status_of(ex, j) == "queued"
    assert jobs._load(ws.root / jobs.DIR / j)["status"] == "queued"
    if state == "paused":
        assert pauses(ex)


def test_a_cancel_while_a_settle_cleans_up_stays_cancelled(mk, ws, monkeypatch):
    """A cancel that lands while the deferred cleanup runs wins: the row and job.json both end cancelled, never queued."""
    ex = mk()
    j = ex.submit(quick("alpha"))["job"]
    _half_done(ex, ws, j, "lost")
    real = ex._rewind

    def rewind(job_id, requeue=True):
        real(job_id, requeue)
        with ex.engine.begin() as c:            # the cancel's row transition, as ex.cancel makes it
            c.execute(text("UPDATE job SET status = 'cancelled' WHERE id = :j"), {"j": j})
    monkeypatch.setattr(ex, "_rewind", rewind)
    ex._settle(strict=True)
    assert status_of(ex, j) == "cancelled"
    assert jobs._load(ws.root / jobs.DIR / j)["status"] == "cancelled"


@pytest.mark.parametrize("when", ["before_rewind", "before_requeue", "after_rewind"])
def test_a_real_cancel_while_a_settle_cleans_up_is_taken_and_the_job_never_runs_again(mk, ws, monkeypatch, when):
    """0.7.2 server/CLI review, must-fix 1: the user's real `cancel()` landing while the deferred cleanup runs (job.json
    lost, then cancelled by `_rewind`'s own `jobs.cancel`, then queued by its requeue) is taken, not refused with "has
    finished", and the row and job.json both end cancelled: the job is never queued to run again."""
    ex = mk()
    j = ex.submit(quick("alpha"))["job"]
    _half_done(ex, ws, j, "lost")
    told = []
    monkeypatch.setattr(ex, "_finished_event", lambda status, doc, job_id, *r: told.append((job_id, status)))
    out = []

    def cancel():
        out.append(ex.cancel(j, None, is_admin=True))
    real_rewind, real_requeue = ex._rewind, jobs.requeue

    def rewind(job_id, requeue=True):
        if when == "before_rewind":
            cancel()
        real_rewind(job_id, requeue)
        if when == "after_rewind":
            cancel()

    def requeue(job_id, root):
        if when == "before_requeue":
            cancel()
        real_requeue(job_id, root)
    monkeypatch.setattr(ex, "_rewind", rewind)
    monkeypatch.setattr(jobs, "requeue", requeue)
    ex._settle(strict=True)
    assert out and out[0]["status"] == "cancelled"
    assert status_of(ex, j) == "cancelled"
    assert jobs._load(ws.root / jobs.DIR / j)["status"] == "cancelled"
    assert told == [(j, "cancelled")]
    assert j not in ex._cleaning
    ex.tick()
    assert status_of(ex, j) == "cancelled"


@pytest.mark.parametrize("left", ["queued", "cancelled"])
def test_a_cancel_whose_job_json_a_settle_moved_on_stays_cancelled(mk, ws, left):
    """A cancel whose own `jobs.cancel` finds job.json already `queued` or `cancelled` (a settle's cleanup got there)
    is not refused and never puts the row back running, which had it queued to run again."""
    ex = mk()
    j = ex.submit(quick("alpha"))["job"]
    _half_done(ex, ws, j, left)
    assert ex.cancel(j, None, is_admin=True)["status"] == "cancelled"
    assert status_of(ex, j) == "cancelled"
    assert jobs._load(ws.root / jobs.DIR / j)["status"] == "cancelled"
