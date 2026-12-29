# ruff: noqa: F811  (the executor tests' fixtures are imported by name, then used as arguments)
"""Step 2.6 M2, Task 36: `dockitchen ci` as a server action. It runs as a job in its own git worktree (B16 ruling 7), so
the shared clone's branch, HEAD and files never move (M2 Review Focus 4); it pushes only its own `dockitchen-ci/` branch,
never `main` and never the site repo; and its token (DOCKITCHEN_CI_GH_TOKEN) reaches ci jobs only."""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml
from dockitchen import jobs, notify, portable
from dockitchen.server import ci_action, housekeeping
from dockitchen.server.config import CiSetting, Caps

import json_cases

from .test_admin import add, signed_in_client
from .test_executor import ME, T0, clock, engines, git, mk, rows, status_of, until, ws  # noqa: F401 - fixtures

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX process groups")

OLD = "The API has two calls.\n"
NEW = "The API has three calls.\n"
DRAFT = "# The API\n\nIt has two calls.\n"
NEW_DRAFT = "# The API\n\nIt has three calls now.\n"

# In every python process a job starts (a sitecustomize on PYTHONPATH): the fake model call notes that it started and then
# waits, but only in a workspace other than $JOB_TEST_CI_MAIN (the ci worktree), so a job on the shared clone is not slowed.
HOOK = """import os, time
main = os.environ.get("JOB_TEST_CI_MAIN")
if main and os.path.realpath(os.environ.get("DOCKITCHEN_WORKSPACE", main)) != os.path.realpath(main):
    from dockitchen.backends import fake
    real = fake.FakeBackend.complete

    def complete(self, system, user, model, read_dirs=None):
        open(os.environ["JOB_TEST_CI_MARK"], "w").write(os.environ["DOCKITCHEN_WORKSPACE"])
        time.sleep(float(os.environ.get("JOB_TEST_CI_DELAY", "0")))
        return real(self, system, user, model, read_dirs)
    fake.FakeBackend.complete = complete
"""


def sh(root, *args) -> str:
    return git(root, *args).strip()


@pytest.fixture
def ci_ws(ws, tmp_path, monkeypatch):
    """The executor tests' workspace plus a `spec` template with a file input, notes/api.md, document `api` made from it with
    one draft run, all committed, and a local bare repo as `origin` (main pushed)."""
    root = ws.root
    t = root / "org" / "templates" / "spec"
    t.mkdir()
    (t / "template.yaml").write_text(yaml.safe_dump({
        "name": "spec", "label": "Spec", "version": 1, "voice": "writers/house",
        "inputs": [{"key": "title", "label": "Title", "required": True},
                   {"key": "source", "label": "Source file", "type": "file", "required": True}],
        "brief": "brief.md"}, sort_keys=False))
    (t / "brief.md").write_text("Write about {title}.\n")
    (root / "notes").mkdir()
    (root / "notes" / "api.md").write_text(OLD)
    json_cases._must(["new", "api", "--template", "spec", "--input", "title=The API", "--input",
                      "source=notes/api.md"], ws.env, root)
    json_cases.add_step(ws, "s001", doc="api", after="seed", action="draft", persona="writers/house", body="Draft it.\n")
    ws.responses.write_text(json.dumps([f"<text>{DRAFT}</text>"]))
    json_cases._must(["run", "api", "s001", "--no-review", "--no-steps"], ws.env, root)
    ws.responses.write_text("[]")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "the api document")
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
    git(root, "remote", "add", "origin", str(bare))
    git(root, "push", "-q", "-u", "origin", "main")
    ws.bare = bare
    return ws


def change_source(ws) -> str:
    """Change the watched file, commit and push it; the commit before it (what a ci run compares with)."""
    before = sh(ws.root, "rev-parse", "HEAD")
    (ws.root / "notes" / "api.md").write_text(NEW)
    git(ws.root, "add", "-A")
    git(ws.root, "commit", "-qm", "change the api notes")
    git(ws.root, "push", "-q", "origin", "main")
    ws.responses.write_text(json.dumps([f"<text>{NEW_DRAFT}</text>"]))
    return before


def ci_job(ex, ws, requester=None, since=None):
    """Start the ci action as if a run had covered `since`, and return its start() answer."""
    (ex.cfg.state_dir).mkdir(parents=True, exist_ok=True)
    if since is not None:
        (ex.cfg.state_dir / ci_action.SINCE_FILE).write_text(since + "\n")
    return ci_action.start(ex, ex.cfg, requester)


def ci_branches(bare) -> list[str]:
    return git(bare, "branch", "--list", "dockitchen-ci/*").replace("*", "").split()


def finish(ex, job, status="done"):
    until(ex, lambda: status_of(ex, job) in ("done", "failed", "cancelled", "lost"))
    assert status_of(ex, job) == status, rows(ex)[job].error


@pytest.fixture
def gh(tmp_path, monkeypatch):
    """A `gh` first on PATH that records its calls, and no token in the server's environment."""
    bindir = tmp_path / "ghbin"
    bindir.mkdir()
    calls = tmp_path / "gh-calls.txt"
    shim = bindir / "gh"
    shim.write_text(f"#!{sys.executable}\nimport sys\nopen({str(calls)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
                    "print('https://git.example.com/acme/docs/pull/7')\n")
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("DOCKITCHEN_CI_GH_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    return calls


def test_ci_action_commits_as_server_on_branch(ci_ws, mk, gh):
    ex = mk()
    since = change_source(ci_ws)
    main_before = sh(ci_ws.bare, "rev-parse", "main")
    out = ci_job(ex, ci_ws, requester=None, since=since)
    assert out["status"] == "queued"
    ex.tick()
    finish(ex, out["job"])
    branches = ci_branches(ci_ws.bare)
    assert len(branches) == 1 and branches[0].startswith("dockitchen-ci/2")
    assert sh(ci_ws.bare, "rev-parse", "main") == main_before                      # the base branch is never pushed
    assert sh(ci_ws.bare, "rev-list", "--count", f"main..{branches[0]}") == "1"
    fmt = sh(ci_ws.bare, "log", "-1", "--format=%an <%ae>|%cn <%ce>|%B", branches[0])
    assert fmt.startswith("Test Person <test@example.com>|Test Person <test@example.com>|"), fmt
    assert "Requested-by" not in fmt
    assert (ex.cfg.state_dir / ci_action.SINCE_FILE).read_text().strip() == sh(ci_ws.root, "rev-parse", "HEAD")
    assert not list((ex.cfg.state_dir / "ci-worktree").glob("*"))                  # the worktree is gone
    assert "worktree" not in git(ci_ws.root, "worktree", "list").replace(str(ci_ws.root), "")


def test_ci_action_requested_by_names_the_admin(ci_ws, mk, gh):
    ex = mk()
    since = change_source(ci_ws)
    out = ci_job(ex, ci_ws, requester=ME, since=since)
    ex.tick()
    finish(ex, out["job"])
    (branch,) = ci_branches(ci_ws.bare)
    msg = sh(ci_ws.bare, "log", "-1", "--format=%an <%ae>|%B", branch)
    assert msg.startswith("Aarthy <aarthy@example.com>|")
    assert msg.rstrip().endswith("Requested-by: Aarthy <aarthy@example.com> (mcp)")


def test_ci_first_run_records_head_and_does_nothing(ci_ws, mk, gh):
    ex = mk()
    out = ci_action.start(ex, ex.cfg, None)
    assert out["status"] == "recorded"
    assert (ex.cfg.state_dir / ci_action.SINCE_FILE).read_text().strip() == sh(ci_ws.root, "rev-parse", "HEAD")
    assert rows(ex) == {}


def test_ci_action_never_checks_out_in_main_clone(ci_ws, mk, gh, tmp_path, monkeypatch):
    hookdir = tmp_path / "hookdir"
    hookdir.mkdir()
    (hookdir / "sitecustomize.py").write_text(HOOK)
    mark = tmp_path / "mark"
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(hookdir), os.environ.get("PYTHONPATH")])))
    monkeypatch.setenv("JOB_TEST_CI_MAIN", str(ci_ws.root))
    monkeypatch.setenv("JOB_TEST_CI_MARK", str(mark))
    monkeypatch.setenv("JOB_TEST_CI_DELAY", "4")
    ex = mk(caps=Caps(server=2, subscription=2, api=4))
    since = change_source(ci_ws)
    out = ci_job(ex, ci_ws, since=since)
    ex.tick()
    end = time.monotonic() + 60
    while not mark.exists() and time.monotonic() < end:     # the ci job is in its model call, in its worktree
        ex.tick()
        time.sleep(0.05)
    assert mark.exists() and status_of(ex, out["job"]) == "running"
    assert Path(mark.read_text()).resolve() != ci_ws.root.resolve()
    (ci_ws.root / "note.md").write_text("a note\n")
    head, ref, porcelain = (sh(ci_ws.root, "rev-parse", "HEAD"), sh(ci_ws.root, "symbolic-ref", "HEAD"),
                            sh(ci_ws.root, "status", "--porcelain"))
    assert ref == "refs/heads/main" and porcelain == "?? note.md"
    other = ex.submit(jobs.JobRequest(tool="commit", doc="beta", requester=ME, backend="claude-cli", estimate_calls=0,
                                      files={}, calls=[["commit", "-m", "A note", "note.md"]]))
    until(ex, lambda: status_of(ex, other["job"]) == "done")                       # another document commits on main...
    assert sh(ci_ws.root, "rev-parse", "HEAD~1") == head and sh(ci_ws.root, "log", "-1", "--format=%s") == "A note"
    assert status_of(ex, out["job"]) == "running"                                  # ...while the ci job still runs
    assert sh(ci_ws.root, "symbolic-ref", "HEAD") == "refs/heads/main"
    assert sh(ci_ws.root, "status", "--porcelain") == ""
    finish(ex, out["job"])
    assert sh(ci_ws.root, "symbolic-ref", "HEAD") == "refs/heads/main"
    assert not sh(ci_ws.root, "branch", "--list", "dockitchen-ci/*")                 # never even created in the main clone
    assert len(ci_branches(ci_ws.bare)) == 1


def test_ci_without_token_pushes_branch_only(ci_ws, mk, gh, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "send_to", lambda rules, event, payload: sent.append((event, payload)) or [])
    ex = mk(notify=({"on": ["ci"], "kind": "slack", "secret": "CI_HOOK"},))
    since = change_source(ci_ws)
    out = ci_job(ex, ci_ws, since=since)
    ex.tick()
    finish(ex, out["job"])
    assert len(ci_branches(ci_ws.bare)) == 1
    assert not gh.exists()                                                          # no pull request was attempted
    end = time.monotonic() + 10
    while not sent and time.monotonic() < end:
        time.sleep(0.05)
    (event, payload), = sent
    assert event == "ci" and "no pull request opened: set DOCKITCHEN_CI_GH_TOKEN" in payload["text"]
    assert ci_branches(ci_ws.bare)[0] in payload["text"]


def test_ci_with_token_opens_the_pull_request(ci_ws, mk, gh, monkeypatch):
    monkeypatch.setenv("DOCKITCHEN_CI_GH_TOKEN", "fake-token-value")
    ex = mk()
    since = change_source(ci_ws)
    out = ci_job(ex, ci_ws, since=since)
    ex.tick()
    finish(ex, out["job"])
    argv = gh.read_text()
    assert argv.startswith("pr create --base main --head dockitchen-ci/")


def test_ci_token_reaches_only_ci_jobs(ci_ws, mk, gh, tmp_path, monkeypatch):
    monkeypatch.setenv("DOCKITCHEN_CI_GH_TOKEN", "fake-token-value")
    dump = tmp_path / "env-dump"
    hookdir = tmp_path / "dumpdir"
    hookdir.mkdir()
    (hookdir / "sitecustomize.py").write_text(
        "import os, sys, json\nd = os.environ.get('JOB_TEST_DUMP')\n"
        "if d and sys.argv[1:3] == ['job', 'run']:\n    open(d + '.' + sys.argv[3], 'w').write(json.dumps(dict(os.environ)))\n")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(hookdir), os.environ.get("PYTHONPATH")])))
    monkeypatch.setenv("JOB_TEST_DUMP", str(dump))
    ex = mk()
    since = change_source(ci_ws)
    ci = ci_job(ex, ci_ws, since=since)["job"]
    draft = ex.submit(jobs.JobRequest(tool="status", doc="beta", requester=ME, backend="claude-cli", estimate_calls=0,
                                      files={}, calls=[["status", "beta"]]))["job"]
    ex.tick()
    finish(ex, ci)
    finish(ex, draft)
    ci_env = json.loads(Path(f"{dump}.{ci}").read_text())
    other_env = json.loads(Path(f"{dump}.{draft}").read_text())
    assert ci_env.get("GH_TOKEN") == "fake-token-value" and "DOCKITCHEN_CI_GH_TOKEN" not in ci_env
    assert "GH_TOKEN" not in other_env and "DOCKITCHEN_CI_GH_TOKEN" not in other_env


def test_ci_daily_schedule_via_housekeeping(ci_ws, mk, gh):
    ex = mk(ci=CiSetting(schedule="daily"))
    change_source(ci_ws)
    ex.cfg.state_dir.mkdir(parents=True, exist_ok=True)
    (ex.cfg.state_dir / ci_action.SINCE_FILE).write_text(sh(ci_ws.root, "rev-parse", "HEAD~1") + "\n")
    state = {"executor": ex}
    assert housekeeping.run_due(ex.engine, ex.cfg, T0, state) is True
    assert len([r for r in rows(ex).values() if r.tool == "ci"]) == 1
    assert housekeeping.run_due(ex.engine, ex.cfg, T0 + dt.timedelta(hours=5), state) is False     # the same UTC day
    assert len([r for r in rows(ex).values() if r.tool == "ci"]) == 1
    (r,) = [r for r in rows(ex).values() if r.tool == "ci"]
    assert r.requester_id is None                                                   # the scheduled run has no requester
    ex.cancel(r.id, ME, is_admin=True)
    (ex.cfg.state_dir / ci_action.SINCE_FILE).write_text(sh(ci_ws.root, "rev-parse", "HEAD~1") + "\n")
    assert housekeeping.run_due(ex.engine, ex.cfg, T0 + dt.timedelta(days=1), state) is True
    assert len([r for r in rows(ex).values() if r.tool == "ci"]) == 2


def test_ci_schedule_off_submits_nothing(ci_ws, mk, gh):
    ex = mk()                                                                       # schedule "off" is the default
    change_source(ci_ws)
    (ex.cfg.state_dir).mkdir(parents=True, exist_ok=True)
    (ex.cfg.state_dir / ci_action.SINCE_FILE).write_text(sh(ci_ws.root, "rev-parse", "HEAD~1") + "\n")
    housekeeping.run_due(ex.engine, ex.cfg, T0, {"executor": ex})
    assert [r for r in rows(ex).values() if r.tool == "ci"] == []


def test_ci_schedule_setting_validates():
    from dockitchen.server import config
    assert config._ci(None) == CiSetting("off")
    assert config._ci({"schedule": "daily"}) == CiSetting("daily")
    with pytest.raises(ValueError, match="ci.schedule"):
        config._ci({"schedule": "hourly"})
    with pytest.raises(ValueError, match="unknown"):
        config._ci({"token": "x"})


def test_ci_second_run_while_one_is_live_is_busy(ci_ws, mk, gh):
    from dockitchen.server.busy import Busy
    ex = mk()
    since = change_source(ci_ws)
    ci_job(ex, ci_ws, since=since)
    with pytest.raises(Busy):
        ci_action.start(ex, ex.cfg, None)


def test_ci_run_admin_only(served_team):
    srv = served_team(google=False)
    user = add(srv, "plain@example.org", role="user")
    c = signed_in_client(srv, user.id)
    r = c.post("/api/admin/ci.run", json={})
    assert r.status_code == 403, r.text
    boss = add(srv, "boss@example.org", role="admin")
    r = signed_in_client(srv, boss.id).post("/api/admin/ci.run", json={})
    assert r.status_code == 200 and r.json()["status"] in ("recorded", "nothing", "queued"), r.text


def test_scheduled_job_cannot_be_cancelled_by_a_non_admin_or_by_nobody(ci_ws, mk, gh):
    from dockitchen.server.busy import NotAllowed
    ex = mk()
    since = change_source(ci_ws)
    job = ci_job(ex, ci_ws, requester=None, since=since)["job"]       # a scheduled job: requester_id is NULL
    with pytest.raises(NotAllowed):
        ex.cancel(job, ME)                                              # a signed-in non-admin
    with pytest.raises(NotAllowed):
        ex.cancel(job, None)                                            # nobody at all
    assert status_of(ex, job) == "queued"
    assert ex.cancel(job, ME, is_admin=True)["status"] == "cancelled"


def test_two_concurrent_starts_make_at_most_one_ci_job(ci_ws, mk, gh):
    import threading
    from dockitchen.server.busy import Busy
    ex = mk()
    since = change_source(ci_ws)
    ex.cfg.state_dir.mkdir(parents=True, exist_ok=True)
    (ex.cfg.state_dir / ci_action.SINCE_FILE).write_text(since + "\n")
    barrier, results = threading.Barrier(2), []

    def go():
        barrier.wait()
        try:
            results.append(ci_action.start(ex, ex.cfg, None)["status"])
        except Busy:
            results.append("busy")
    threads = [threading.Thread(target=go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert sorted(results) == ["busy", "queued"], results
    assert len([r for r in rows(ex).values() if r.tool == "ci"]) == 1


# --- 0.7.2: the 0.7.1 server review's F1 (ci part) and F6 ---

def test_a_ci_start_never_waits_for_the_git_lock_under_the_row_lock(ci_ws, mk, gh, monkeypatch):
    """F1: the sweep's `git worktree prune` waits for the clone's git sync lock (a push may hold it) with the row lock
    let go, and only for a while: submit, cancel and status polls are not held up, and the start still answers."""
    import threading
    from dockitchen import gitsync
    from .test_executor import _git_lock_held_elsewhere, _row_lock_free
    ex = mk()
    ex.cfg.state_dir.mkdir(parents=True, exist_ok=True)
    (ex.cfg.state_dir / ci_action.SINCE_FILE).write_text(sh(ci_ws.root, "rev-parse", "HEAD") + "\n")
    monkeypatch.setattr(ci_action, "GIT_WAIT_S", 1.0)
    release, holder = _git_lock_held_elsewhere(ci_ws.root)
    entered = threading.Event()
    real = gitsync.hold

    def hold(f, wait=None):
        entered.set()
        return real(f, wait)
    monkeypatch.setattr(gitsync, "hold", hold)
    out = {}
    t = threading.Thread(target=lambda: out.update(ci_action.start(ex, ex.cfg, None)), daemon=True)
    t.start()
    try:
        assert _row_lock_free(ex, entered)
        t.join(10)
        assert not t.is_alive(), "the start waited for the git lock without a limit"
    finally:
        release.set()
        holder.join(10)
        t.join(10)
    assert out["status"] == "nothing"


def test_a_ci_start_right_after_a_run_settles_covers_from_where_it_ended(ci_ws, mk, gh, monkeypatch):
    """F6: a start that lands between a done run's settle and its hook (the worktree prune, the announcement) reads
    `ci-since` as that run left it, so it never regenerates the commits the run already covered."""
    import threading
    from .test_executor import _half_done, _slow
    ex = mk()
    since = change_source(ci_ws)
    head = sh(ci_ws.root, "rev-parse", "HEAD")
    ex.cfg.state_dir.mkdir(parents=True, exist_ok=True)
    (ex.cfg.state_dir / ci_action.SINCE_FILE).write_text(since + "\n")
    j = ex.submit(jobs.JobRequest(tool="ci", doc=None, calls=[["status"]], files={ci_action.COVERS: head},
                                  requester=None, backend="fake", estimate_calls=1))["job"]
    _half_done(ex, ci_ws, j, "done", code=0)
    entered, release = _slow(ex, monkeypatch, "_ci_settled")
    settle = threading.Thread(target=ex._settle, daemon=True)
    settle.start()
    try:
        assert entered.wait(30)
        monkeypatch.setattr(ci_action, "_estimate", lambda s: (1, 1))
        out = ci_action.start(ex, ex.cfg, None)
    finally:
        release.set()
        settle.join(30)
    assert out["status"] == "nothing" and out["since"] == head, out


# --- 0.7.2 server/CLI review ---

def test_a_ci_start_never_estimates_under_the_row_lock(ci_ws, mk, gh, monkeypatch):
    """Should-fix 4: when the F6 re-read finds `ci-since` moved, the new estimate (ci.plan and plan_replay: git and
    file reads) runs with the row lock let go, and the run starts from where the settled run ended."""
    ex = mk()
    since = change_source(ci_ws)
    moved = "b" * 40
    ex.cfg.state_dir.mkdir(parents=True, exist_ok=True)
    (ex.cfg.state_dir / ci_action.SINCE_FILE).write_text(since + "\n")
    seen = []

    def estimate(s):
        seen.append((s, ex._lock._is_owned()))
        if len(seen) == 1:          # a run settles while the start estimates: it moves ci-since
            ci_action.record(ex.cfg, moved)
        return 1, 1
    monkeypatch.setattr(ci_action, "_estimate", estimate)
    out = ci_action.start(ex, ex.cfg, None)
    assert seen == [(since, False), (moved, False)]
    assert out["status"] == "queued" and out["since"] == moved, out


def test_a_late_ci_hook_never_writes_its_covers_again(ci_ws, mk, monkeypatch):
    """Should-fix 2: a done run's covers are recorded under the row lock as it settles; its hook, which may run late,
    never writes them again over the newer covers a later run has recorded since (that would regenerate twice)."""
    ex = mk()
    head = sh(ci_ws.root, "rev-parse", "HEAD")
    j = ex.submit(jobs.JobRequest(tool="ci", doc=None, calls=[["status"]], files={ci_action.COVERS: head},
                                  requester=None, backend="fake", estimate_calls=1))["job"]
    newer = "c" * 40
    ci_action.record(ex.cfg, newer)
    ci_action.settled(ex, j, "done")
    assert ci_action.last_covered(ex.cfg) == newer
