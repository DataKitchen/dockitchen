"""Step 2.6 M1, Task 21: web and MCP jobs share the executor; status and cancel read the jobs table.

Every test runs a real `served` instance (uvicorn in a thread, embedded Postgres, the fake backend)."""
from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select, update

from app.http import Live, post, sign_in_raw
from dockitchen import jobs, portable
from dockitchen.app import bridge
from dockitchen.server import web
from dockitchen.server.busy import Busy
from dockitchen.server.models import Job
from server.mcp_helpers import VersionedRaw as Raw, token_for

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

DRAFT = "## Intro\n\nA new draft.\n\n## FAQ\n\nQ and A.\n"
DOC = "brief-only"


def signed_in(s) -> Live:
    cookies, csrf = sign_in_raw(s["port"])
    return Live(s["port"], cookies, csrf, s["cfg"].workspace, None, s)


def answers(tmp_path, instance="default", n=6):
    (tmp_path / f"responses-{instance}.json").write_text(json.dumps([f"<text>{DRAFT}</text>"] * n))


def hold(s) -> None:
    """Queued rows stay queued: the executor's thread is stopped (a pause does not hold the fake backend, whose kind is
    `none`), so nothing is claimed until a test calls `tick`."""
    s["app"].state.executor.stop(drain=False)


def rows(s) -> dict[str, Job]:
    with s["app"].state.sessionmaker() as db:
        return {j.id: j for j in db.scalars(select(Job))}


def wait_row(s, job, status, timeout=60):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if rows(s)[job].status == status:
            return
        time.sleep(0.1)
    raise AssertionError(f"{job} is {rows(s)[job].status}, not {status}")


def test_app_start_creates_row_via_app(served, tmp_path):
    s = served()
    answers(tmp_path)
    app = signed_in(s)
    r = post(app, f"/api/docs/{DOC}/draft")
    assert r.status == 200, r.text
    (row,) = rows(s).values()
    assert (row.id, row.tool, row.doc, row.via, row.requester_id) == (r.json()["job"], "draft", DOC, "app", "owner")
    assert row.status in ("queued", "running", "done")
    wait_row(s, row.id, "done")


def test_app_busy_409_carries_busy_result(served):
    s = served()
    hold(s)
    app = signed_in(s)
    first = post(app, f"/api/docs/{DOC}/draft")
    assert first.status == 200, first.text
    r = post(app, f"/api/docs/{DOC}/draft")
    body = r.json()
    assert r.status == 409, r.text
    assert body["busy"] is True and body["by"] == "Owner" and body["via"] == "in the web app"
    assert body["job"] == first.json()["job"] and body["action"] == "First draft"
    assert body["error"].startswith("Busy: Owner (in the web app) is running First draft")
    assert "next" in body and len(rows(s)) == 1


def test_executor_busy_race_is_409(served):
    """A request that gets past the live pre-check and meets the executor's own Busy (the race) is a 409 too."""
    s = served()
    app = signed_in(s)
    result = {"busy": True, "by": "Pat", "via": "via Claude Code", "action": "Review", "job": "j20261218-000000-abcdef",
              "started_at": None, "line": "Busy: Pat (via Claude Code) is running Review", "next": "later"}
    ex = s["app"].state.executor

    def racing(req):
        raise Busy(result)
    ex.submit = racing
    s["app"].state.web.executor = ex        # the Web holds the executor itself, so its submit is what runs
    r = post(app, f"/api/docs/{DOC}/draft")
    assert r.status == 409, r.text
    assert r.json() == {"error": result["line"], **{k: v for k, v in result.items() if k != "line"}}


def test_job_status_reads_row_and_progress(served, tmp_path):
    s = served()
    answers(tmp_path)
    raw = Raw(s["url"], token_for(s))
    try:
        raw.initialize()
        started = raw.tool("draft", doc=DOC, instruction="One.")["structuredContent"]
        st = raw.wait(started["job"])
        assert st["status"] == "done" and "percent" in st and "left_s" in st and "progress" in st
        assert st["job"] == started["job"]
        # the table is the authority: a row the executor settled differently from job.json shows the row
        with s["app"].state.sessionmaker() as db:
            db.execute(update(Job).where(Job.id == started["job"]).values(status="lost", error="worker went away"))
            db.commit()
        st = raw.tool("job_status", job=started["job"])["structuredContent"]
        assert st["status"] == "lost" and st["error"] == "worker went away"
        assert "done_calls" in st and "job_code" in st
        res = raw.tool("job_result", job=started["job"])             # as the CLI: no result will come, so an error
        assert res["isError"] is True and res["structuredContent"]["status"] == "lost"
        assert "has no result" in res["structuredContent"]["error"]
        gone = raw.tool("job_status", job="j20200101-000000-abcdef")
        assert gone["isError"] is True
    finally:
        raw.close()


def test_job_status_of_a_queued_job_is_queued_with_its_position(served):
    s = served()
    hold(s)
    raw = Raw(s["url"], token_for(s))
    try:
        raw.initialize()
        started = raw.tool("draft", doc=DOC, instruction="One.")["structuredContent"]
        st = raw.tool("job_status", job=started["job"])["structuredContent"]
        assert st["status"] == "queued" and st["position"] == 1
    finally:
        raw.close()


def test_cancel_from_app_and_mcp(served):
    s = served()
    hold(s)
    app = signed_in(s)
    raw = Raw(s["url"], token_for(s))
    try:
        raw.initialize()
        first = post(app, f"/api/docs/{DOC}/draft").json()["job"]
        r = post(app, f"/api/jobs/{first}/cancel")
        assert r.status == 200, r.text
        assert r.json()["status"] == "cancelled"
        assert rows(s)[first].status == "cancelled"
        assert jobs.status(first, s["cfg"].workspace)["status"] == "cancelled"
        again = post(app, f"/api/jobs/{first}/cancel")
        assert again.status == 400 and again.json()["error"] == f"job {first} has finished"
        # the document is free: a new job on it queues, and MCP can cancel that one
        second = raw.tool("draft", doc=DOC, instruction="One.")["structuredContent"]
        assert second["status"] == "queued", second
        c = raw.tool("job_cancel", job=second["job"])
        assert c["isError"] is False and c["structuredContent"]["status"] == "cancelled", c
        assert rows(s)[second["job"]].status == "cancelled"
        st = raw.tool("job_status", job=second["job"])["structuredContent"]
        assert st["status"] == "cancelled"
        err = raw.tool("job_cancel", job=second["job"])
        assert err["isError"] is True and "has finished" in err["structuredContent"]["error"]
    finally:
        raw.close()


def test_cancelling_a_queued_job_never_runs_it_and_frees_the_document(served, tmp_path):
    answers(tmp_path)
    s = served()
    ex = s["app"].state.executor
    hold(s)
    app = signed_in(s)
    job = post(app, f"/api/docs/{DOC}/draft").json()["job"]
    assert post(app, f"/api/jobs/{job}/cancel").status == 200
    ex.tick()                          # claim whatever is queued

    time.sleep(0.5)
    assert rows(s)[job].status == "cancelled" and rows(s)[job].started is None
    from dockitchen.app import docstate
    assert docstate.as_json(docstate.state(DOC))["key"] != "running"
    again = post(app, f"/api/docs/{DOC}/draft")
    assert again.status == 200, again.text


def test_lost_job_reported_to_requester_on_their_next_call(served):
    s = served()
    hold(s)
    raw = Raw(s["url"], token_for(s))
    try:
        raw.initialize()
        started = raw.tool("draft", doc=DOC, instruction="One.")["structuredContent"]
        job = started["job"]
        with s["app"].state.sessionmaker() as db:       # what reconcile leaves after a SIGKILL that made a commit
            db.execute(update(Job).where(Job.id == job).values(
                status="lost", finished=datetime.now(timezone.utc), made_commit=True, reported=False,
                error="the job's worker was lost after it committed; its commit stays"))
            db.commit()
        out = raw.tool("claims")["structuredContent"]
        assert [(x["job"], x["status"], x["doc"]) for x in out["lost_jobs"]] == [(job, "lost", DOC)]
        assert "commit stays" in out["lost_jobs"][0]["error"]
        assert "lost_jobs" not in raw.tool("claims")["structuredContent"]       # said once
        assert rows(s)[job].reported is True
    finally:
        raw.close()


# ---- who may cancel

def _user(s, email, name):
    from dockitchen.server import accounts
    with s["app"].state.sessionmaker() as db:
        acct = accounts.create(db, email, name, "password", "user", password="another horse battery",
                               approved_by="owner")
        return acct.id, acct.user_id


def _signed_in_as(s, email) -> Live:
    cookies, csrf = sign_in_raw(s["port"], email, "another horse battery")
    return Live(s["port"], cookies, csrf, s["cfg"].workspace, None, s)


def test_cancel_only_by_the_requester_or_an_admin(served):
    s = served()
    hold(s)
    a_id, a_key = _user(s, "ann@example.com", "Ann")
    b_id, _ = _user(s, "bob@example.com", "Bob")
    ann, bob, owner = _signed_in_as(s, "ann@example.com"), _signed_in_as(s, "bob@example.com"), signed_in(s)
    raw_a, raw_b, raw_o = (Raw(s["url"], token_for(s, i)) for i in (a_id, b_id, None))
    try:
        for r in (raw_a, raw_b, raw_o):
            r.initialize()
        job = post(ann, f"/api/docs/{DOC}/draft").json()["job"]
        assert rows(s)[job].requester_id == a_key
        r = post(bob, f"/api/jobs/{job}/cancel")                                   # B on the web
        assert r.status == 403 and "requester or an admin" in r.json()["error"], r.text
        m = raw_b.tool("job_cancel", job=job)                                      # B over MCP
        assert m["isError"] is True and "requester or an admin" in m["structuredContent"]["error"]
        assert m["structuredContent"]["instance"] == "default" and rows(s)[job].status == "queued"
        assert post(ann, f"/api/jobs/{job}/cancel").status == 200                  # the requester
        second = raw_a.tool("draft", doc=DOC, instruction="One.")["structuredContent"]["job"]
        assert raw_o.tool("job_cancel", job=second)["structuredContent"]["status"] == "cancelled"    # an admin
        third = post(ann, f"/api/docs/{DOC}/draft").json()["job"]
        assert post(owner, f"/api/jobs/{third}/cancel").status == 200
    finally:
        for r in (raw_a, raw_b, raw_o):
            r.close()


def test_only_an_admin_cancels_a_job_the_cli_started(served):
    s = served()
    hold(s)
    _user(s, "bob@example.com", "Bob")
    b_id = _user(s, "cy@example.com", "Cy")[0]
    bob, owner = _signed_in_as(s, "bob@example.com"), signed_in(s)
    from dockitchen.identity import Requester
    cli = jobs.enqueue(s["cfg"].workspace, jobs.JobRequest(
        tool="draft", doc=DOC, calls=[["status", DOC]], files={},
        requester=Requester("cli", "Cli", "cli@example.com", "app"), backend="fake", estimate_calls=1, stop_on=1))
    assert cli not in rows(s)                                  # no row: it did not come through the executor
    raw = Raw(s["url"], token_for(s, b_id))
    try:
        raw.initialize()
        assert post(bob, f"/api/jobs/{cli}/cancel").status == 403
        m = raw.tool("job_cancel", job=cli)
        assert m["isError"] is True and "admin" in m["structuredContent"]["error"]
        assert jobs.status(cli, s["cfg"].workspace)["status"] == "queued"
        assert post(owner, f"/api/jobs/{cli}/cancel").status != 403        # an admin may (the command then answers)
    finally:
        raw.close()


def test_queued_cancel_races_a_live_executor_claim(served, tmp_path):
    """The executor thread is running: a job is either cancelled before it is claimed or stopped after, never both run to
    the end and cancelled, and the document is free either way."""
    answers(tmp_path)
    s = served()
    app = signed_in(s)
    ws = s["cfg"].workspace
    for _ in range(4):
        job = post(app, f"/api/docs/{DOC}/draft").json()["job"]
        r = post(app, f"/api/jobs/{job}/cancel")
        assert r.status in (200, 400), r.text
        time.sleep(2.5)                                       # past a tick: whatever was going to run has run
        row = rows(s)[job]
        assert row.status in ("cancelled", "done"), row.status
        assert jobs.status(job, ws)["status"] == row.status        # the table and job.json agree
        assert (r.status == 200) == (row.status == "cancelled") or row.status == "cancelled"
        assert jobs._live_on(ws / jobs.DIR, DOC) is None


# ---- the web app uses its own app's executor (coordinator review of Task 16's fix)

def test_job_after_stop_is_503_not_a_bare_start(served, monkeypatch):
    s = served()
    app = signed_in(s)
    started = []
    monkeypatch.setattr(jobs, "start", lambda *a, **k: started.append(a) or {"job": "x"})
    s["app"].state.web.stopping.set()
    web.stop(s["app"])
    r = post(app, f"/api/docs/{DOC}/draft")
    assert r.status == 503 and "shutting down" in r.json()["error"], r.text
    assert started == [] and rows(s) == {}


def test_two_apps_keep_their_own_executors(served, tmp_path):
    a, b = served("one"), served("two")
    answers(tmp_path, "two")
    app_a, app_b = signed_in(a), signed_in(b)
    s_a = a["app"].state.web
    assert s_a.executor is a["app"].state.executor and b["app"].state.web.executor is b["app"].state.executor
    s_a.stopping.set()
    web.stop(a["app"])
    assert post(app_a, f"/api/docs/{DOC}/draft").status == 503
    r = post(app_b, f"/api/docs/{DOC}/draft")
    assert r.status == 200, r.text
    assert list(rows(b)) == [r.json()["job"]] and rows(a) == {}


def test_the_old_app_without_a_server_still_starts_jobs(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(jobs, "start", lambda *a, **k: calls.append(a) or {"job": "j1", "status": "running"})
    monkeypatch.setattr(jobs, "_live_on", lambda *a: None)
    bridge.set_root(tmp_path)
    assert bridge.current_server.get() is None
    out = bridge.start_job("draft", None, [["status"]])
    assert out["job"] == "j1" and len(calls) == 1


# ---- C30

def auto_sync_copy(built, base: Path) -> Path:
    """A copy of the app workspace that commits and pushes what a job makes (git.sync auto, a local bare remote)."""
    import shutil
    root = base / "ws-auto"
    shutil.copytree(built.root, root, symlinks=True)
    remote = base / "remote.git"

    def git(*a, cwd=root):
        subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)
    git("init", "-q", "--bare", str(remote), cwd=base)
    file = root / "dockitchen.workspace.yaml"
    text = file.read_text()
    file.write_text(text.rstrip("\n") + "\ngit:\n  sync: auto\n" if "\ngit:" not in text else text)
    git("add", "-A")
    git("-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "auto sync")
    git("remote", "add", "origin", str(remote))
    git("push", "-q", "-u", "origin", "HEAD")
    return root


def _all_text(root: Path) -> str:
    out = []
    for dirpath, dirs, files in os.walk(root):
        if ".git" in dirs:
            dirs.remove(".git")
        for f in files:
            try:
                out.append((Path(dirpath) / f).read_text(errors="ignore"))
            except OSError:
                pass
    return "\n".join(out)


def _git_logs(root: Path) -> str:
    out = []
    for dirpath, dirs, _ in os.walk(root):
        if ".git" in dirs:
            dirs.remove(".git")
        if (Path(dirpath) / ".git").exists():       # the workspace and each document's own clone
            p = subprocess.run(["git", "log", "--all", "-p", "--format=%B%n%an%n%ae"], cwd=dirpath,
                               capture_output=True, text=True)
            out.append(p.stdout)
    return "\n".join(out)


def _found(secrets, haystack: str) -> list[str]:
    return [t for t in secrets if t in haystack]


def test_tokens_never_in_job_files_or_git_log(served, tmp_path, monkeypatch, caplog, request):
    import logging
    caplog.set_level(logging.DEBUG)
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(
        "import os, sys, json\nd = os.environ.get('JOB_TEST_DUMP')\n"
        "if d and sys.argv[1:3] == ['job', 'run']:\n"
        "    open(d + '.' + sys.argv[3], 'w').write(json.dumps(dict(os.environ)))\n")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(hook), os.environ.get("PYTHONPATH")])))
    dumps = tmp_path / "dumps"
    dumps.mkdir()
    monkeypatch.setenv("JOB_TEST_DUMP", str(dumps / "env"))
    refresh = []
    real_post = httpx.Client.post

    def spy(self, url, *a, **k):
        r = real_post(self, url, *a, **k)
        if str(url).endswith("/oauth/token") and r.status_code == 200 and "refresh_token" in r.json():
            refresh.append(r.json()["refresh_token"])
        return r
    monkeypatch.setattr(httpx.Client, "post", spy)

    ws = auto_sync_copy(request.getfixturevalue("_served_ws"), tmp_path)
    responses = tmp_path / "responses.json"
    responses.write_text(json.dumps([f"<text>{DRAFT}</text>"] * 6))
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))
    s = served(workspace=ws)
    oauth = token_for(s)
    pat = s["pat"]()
    assert pat.startswith("dkp_") and len(refresh) == 1
    secrets = [oauth, refresh[0], pat]
    started = []
    for token, doc in ((oauth, "brief-only"), (pat, "draft-ready")):
        raw = Raw(s["url"], token)
        try:
            raw.initialize()
            tool = raw.tool("draft", doc=doc, instruction="One.") if doc == "brief-only" else \
                raw.tool("review", doc=doc)
            assert tool["isError"] is False, tool
            assert raw.wait(tool["structuredContent"]["job"])["status"] == "done"
            started.append(tool["structuredContent"]["job"])
        finally:
            raw.close()
    ws = s["cfg"].workspace
    logs = _git_logs(ws)
    assert "Requested-by" in logs                       # the jobs did commit: the search below has something to search
    texts = {"job files and steps": _all_text(ws), "git log": logs, "server log": caplog.text,
             "worker env": "\n".join(p.read_text() for p in dumps.iterdir())}
    assert len(list(dumps.iterdir())) == 2, "both workers dumped their environment"
    assert any((ws / jobs.DIR / j / "job.json").is_file() for j in started)
    for name, text in texts.items():
        assert _found(secrets, text) == [], f"a token is in the {name}"
    # the search can fail: plant a token in a scratch job.json
    scratch = ws / jobs.DIR / "j20200101-000000-000000"
    scratch.mkdir(parents=True)
    (scratch / "job.json").write_text(json.dumps({"note": oauth}))
    assert _found(secrets, _all_text(ws)) == [oauth]


# ---- busy before stale, on the executor's own answer

def _cli_job(s):
    from dockitchen.identity import Requester
    return jobs.enqueue(s["cfg"].workspace, jobs.JobRequest(
        tool="draft", doc="draft-ready", calls=[["status", "draft-ready"]], files={},
        requester=Requester("cli", "Cli", "cli@example.com", "app"), backend="fake", estimate_calls=1, stop_on=1))


def test_a_cli_started_job_does_not_excuse_a_stale_version(served):
    s = served()
    hold(s)
    raw = Raw(s["url"], token_for(s))
    try:
        raw.initialize()
        cli = _cli_job(s)
        assert cli not in rows(s)                      # job.json only: the executor has no row to call the document busy
        r = raw.tool("run_step", doc="draft-ready", step="s001", version="seed")      # not the document's current step
        assert r["isError"] is True and "changed since your last read" in r["structuredContent"]["error"], r
        assert rows(s) == {}                           # nothing was queued on the stale version
    finally:
        raw.close()


def test_a_job_that_finishes_between_the_checks_still_gets_the_stale_refusal(served, monkeypatch):
    s = served()
    hold(s)
    raw = Raw(s["url"], token_for(s))
    try:
        raw.initialize()
        raw.tool("draft", doc="draft-ready", instruction="One.")             # a live row: the document looks busy
        monkeypatch.setattr(type(s["app"].state.executor), "busy_answer", lambda self, doc: None)   # it finished since
        r = raw.tool("run_step", doc="draft-ready", step="s001", version="seed")
        assert r["isError"] is True and "changed since your last read" in r["structuredContent"]["error"], r
        assert len(rows(s)) == 1
    finally:
        raw.close()


# ---- one trust store: the worker reads the file the server's Run it wrote (Task 25)

WORKER_SEES = """
import sys
from dockitchen import trust
item = trust.item_for_file("python-step", sys.argv[1], "workspace")
print(trust.store_path())
print(trust.approved(item))
"""


def test_a_worker_reads_the_trust_store_run_it_writes(served, tmp_path, monkeypatch):
    """The server runs with a user config of its own (DOCKITCHEN_USER_CONFIG) and a worker is handed the server's
    models file in that variable: yet the approval the app's Run it writes is the one a job's worker reads, because on a
    server (DOCKITCHEN_SERVER) `trust.store_path()` never follows DOCKITCHEN_USER_CONFIG, and the worker gets the
    server's XDG_CONFIG_HOME."""
    import sys

    from dockitchen import trust
    custom = tmp_path / "custom" / "config.yaml"
    custom.parent.mkdir()
    custom.write_text("")
    monkeypatch.setenv("DOCKITCHEN_USER_CONFIG", str(custom))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))     # not ~/.config: the worker must follow it too
    s = served()
    root = s["cfg"].workspace
    step = root / "steps" / "hello.py"
    step.parent.mkdir(exist_ok=True)
    step.write_text("print('hello')\n")
    item = trust.item_for_file("python-step", step, "workspace")
    assert not trust.approved(item)
    trust._write_pending([item])                     # what a refused job leaves for the app's Run it
    r = post(signed_in(s), "/api/trust/approve", {"sha256": [item.sha256]})
    assert r.status == 200, r.text
    assert os.environ["DOCKITCHEN_SERVER"] and trust.store_path().parent != custom.parent
    env = s["app"].state.executor._worker_env("fake", None)
    assert env["DOCKITCHEN_SERVER"] and Path(env["DOCKITCHEN_USER_CONFIG"]) != custom
    p = subprocess.run([sys.executable, "-c", WORKER_SEES, str(step)], env=env, capture_output=True, text=True,
                       timeout=60)
    assert p.returncode == 0, p.stderr
    path, seen = p.stdout.splitlines()
    assert Path(path) == trust.store_path()          # one file: Run it (the server) and the worker
    assert seen == "True"
    assert trust.store_path().is_file() and item.sha256 in trust.store_path().read_text()
