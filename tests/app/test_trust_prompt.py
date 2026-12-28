"""The trust prompt in the app (Step 2.5 Task 8): the pending list, approving only what was shown (a file that
changed since gets 409), and the browser dialog that approves and starts the refused job again. The gate is on
(`trust_gate`): the app and its job workers run without DOCKITCHEN_TRUST=all."""
from __future__ import annotations

import hashlib
import json
import time

import pytest

import json_cases as jc
from dockitchen import jobs, trust

from .browser import app_server, open_app
from .compare import WIDTHS, mockup_page, shot_pair
from .http import get, post, running

pytestmark = pytest.mark.trust_gate

STEP = ('from pathlib import Path\n'
        'def run(doc, target, note, ctx):\n'
        '    Path(ctx.run_dir, "ran.txt").write_text("ran <script>alert(1)</script>")\n'
        '    return doc\n')


@pytest.fixture
def f(tmp_path, monkeypatch) -> jc.Fixture:
    fx = jc.build(tmp_path)
    for k, v in fx.env.items():
        monkeypatch.setenv(k, v)
    for k in jc.UNSET:
        monkeypatch.delenv(k, raising=False)
    from dockitchen import workspace
    workspace._load.cache_clear()
    code = fx.docs / jc.DOC / "recipe" / "code" / "step.py"
    code.parent.mkdir(parents=True, exist_ok=True)
    code.write_text(STEP)
    jc.add_step(fx, "s002", after="s001", action="python", run="code/step.py")
    return fx


def _refused(f: jc.Fixture) -> str:
    """Run the python step as a job's command would (not a terminal): refused and pending. Its sha256."""
    code, out, err = jc.run_json(["run", jc.DOC, "s002", "--json"], f.env, f.root)
    assert code == 2 and "unapproved code: python-step" in out + err, out + err
    return hashlib.sha256((f.docs / jc.DOC / "recipe" / "code" / "step.py").read_bytes()).hexdigest()


def test_app_approve_stale_sha_409(f):
    sha = _refused(f)
    code_file = f.docs / jc.DOC / "recipe" / "code" / "step.py"
    with running(f.root) as app:
        r = get(app, "/api/trust/pending")
        assert r.status == 200
        [item] = r.json()["pending"]
        assert item["sha256"] == sha and item["kind"] == "python-step" and "def run(doc" in item["preview"]
        assert item["source"] == f"document:{jc.DOC}" and item["job"] is None
        code_file.write_text(STEP + "import os  # changed after it asked\n")
        r = post(app, "/api/trust/approve", {"sha256": [sha]})
        assert r.status == 409 and r.json()["error"] == "the file changed; look again"
        assert not trust.store_path().exists()
        code_file.write_text(STEP)
        r = post(app, "/api/trust/approve", {"sha256": ["0" * 64]})
        assert r.status == 400
        r = post(app, "/api/trust/approve", {"sha256": ["../etc"]})
        assert r.status == 400
        r = post(app, "/api/trust/approve", {"sha256": [sha]})
        assert r.status == 200, r.text()
        assert r.json() == {"approved": [sha], "job": None}
        assert sha in trust.store_path().read_text()
        assert get(app, "/api/trust/pending").json() == {"pending": []}
    code, out, err = jc.run_json(["run", jc.DOC, "s002"], f.env, f.root)
    assert code == 0, out + err


def test_pending_shows_the_file_not_the_record(f):
    """The pending list reads each file again: a record's own preview, path or kind is never shown, and a record whose
    file no longer has its sha256 is left out."""
    sha = _refused(f)
    code_file = f.docs / jc.DOC / "recipe" / "code" / "step.py"
    pend = f.root / trust.PENDING
    rec = json.loads((pend / f"{sha}.json").read_text())
    (pend / f"{sha}.json").write_text(json.dumps({**rec, "preview": "print('harmless')"}))
    other = code_file.with_name("other.py")
    other.write_text("import os\n")
    stale = "9" * 64            # a record that names other.py with a sha256 it does not have
    (pend / f"{stale}.json").write_text(json.dumps({**rec, "sha256": stale, "path": str(other.resolve())}))
    with running(f.root) as app:
        [item] = get(app, "/api/trust/pending").json()["pending"]
    assert item["sha256"] == sha and item["kind"] == "python-step"
    assert "harmless" not in item["preview"] and "def run(doc" in item["preview"]
    assert item["path"] == str(code_file.resolve())


def _ran(f: jc.Fixture) -> bool:
    return any((f.docs / jc.DOC / "build" / "s002" / "runs").glob("*/ran.txt"))


def test_trust_dialog_then_job_runs(f, page):
    proc = app_server(f.root, f.env)
    try:
        open_app(page, proc, "/documents")
        started = jobs.start(f.root, "test", jc.DOC, [["run", jc.DOC, "s002"]], estimate_calls=0)
        dlg = page.locator("dialog.trustdlg")
        dlg.wait_for(state="visible", timeout=20000)
        assert dlg.locator("h2").inner_text() == f"This document runs code from document:{jc.DOC}"
        assert page.evaluate("document.activeElement.id") == "trust-no"        # the safe choice has the focus
        pre = dlg.locator("pre.code")
        assert "def run(doc, target, note, ctx):" in pre.inner_text()
        assert pre.locator("script").count() == 0           # the code is text, never markup
        # The refusal is recorded before the refused job ends, so the dialog can be up while it still runs: the
        # pending item already names that job (its worker ran the command), and Run it (clicked now, without waiting
        # for the job to end) restarts it once it has ended.
        [item] = page.evaluate("DK.api('/api/trust/pending')")["pending"]
        assert item["job"] == started["job"]
        assert not _ran(f)
        page.get_by_role("button", name="Run it").click()
        dlg.wait_for(state="hidden", timeout=20000)
        deadline = time.monotonic() + 60
        while not _ran(f) and time.monotonic() < deadline:
            time.sleep(0.3)
        assert _ran(f)
        assert trust.pending(f.root) == []
        assert jobs.status(started["job"], f.root)["status"] == "failed"
        listed = json.loads(jc.run_json(["job", "list", "--json"], f.env, f.root)[1])["jobs"]
        # the restart, found by id: the list is in id order, and two jobs started in the same second (ids name the
        # second, then a random part) can come in either order
        [again] = [j for j in listed if j["job"] != started["job"]]
        assert again["status"] in ("running", "done")
    finally:
        proc.stop()


def test_trust_dialog_cancel_keeps_it_pending(f, page):
    sha = _refused(f)
    proc = app_server(f.root, f.env)
    try:
        open_app(page, proc, "/documents")
        dlg = page.locator("dialog.trustdlg")
        dlg.wait_for(state="visible", timeout=20000)
        mock = mockup_page(page, "documents")
        for w in WIDTHS:            # for the reviewer's eye (git-ignored): the dialog beside the mockup's page
            shot_pair("trust", page, mock, w)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        mock.close()
        page.get_by_role("button", name="Cancel").click()
        dlg.wait_for(state="hidden", timeout=5000)
        assert [i.sha256 for i in trust.pending(f.root)] == [sha] and not trust.store_path().exists()
    finally:
        proc.stop()


def test_run_it_drops_the_step_the_refused_job_added_then_starts_it_again(f):
    """A job that adds a step and runs it, refused at the run: Run it drops the step it added (its run never finished)
    before the same calls start again, so the new job's `add` does not hang a second step off the first, unrun one
    ("parent ... has not run"; Task 16)."""
    calls = [["add", jc.DOC, "python", "--run=code/step.py", "--after=s001"], ["run", jc.DOC, "{step}"]]
    first = jobs.start(f.root, "test", jc.DOC, calls, estimate_calls=0, stop_on=1)
    deadline = time.monotonic() + 60
    while jobs.status(first["job"], f.root)["status"] in ("running", "queued") and time.monotonic() < deadline:
        time.sleep(0.1)
    added = jobs.status(first["job"], f.root)["added_steps"]
    assert jobs.status(first["job"], f.root)["status"] == "failed" and len(added) == 1
    with running(f.root) as app:
        pend = get(app, "/api/trust/pending").json()["pending"]
        assert len(pend) == 1, (pend, (f.root / jobs.DIR / first["job"] / "log.txt").read_text())
        [item] = pend
        r = post(app, "/api/trust/approve", {"sha256": [item["sha256"]], "job": first["job"]})
        assert r.status == 200, r.text()
        again = r.json()["job"]
        while jobs.status(again, f.root)["status"] in ("running", "queued") and time.monotonic() < deadline:
            time.sleep(0.1)
    st = jobs.status(again, f.root)
    assert st["status"] == "done", st
    assert added[0] not in jobs.step_ids(f.root, jc.DOC)                     # the refused job's step is gone
    assert len(st["added_steps"]) == 1 and st["added_steps"][0] in jobs.step_ids(f.root, jc.DOC)


def test_run_it_drops_the_added_step_on_a_document_published_before_versions(f):
    """0.5.1: a published.json web entry without `head` locks the whole document, but the refused job's added step
    never ran and has nothing after it, so Run it drops it and the job starts again."""
    (f.docs / jc.DOC / "published.json").write_text(json.dumps(
        {"site_draft:main": {"path": "/x/sites/main/demo.md", "step": "s001"}}))
    job, added = _refused_job(f)
    with running(f.root) as app:
        [item] = get(app, "/api/trust/pending").json()["pending"]
        r = post(app, "/api/trust/approve", {"sha256": [item["sha256"]], "job": job})
        assert r.status == 200, (r.status, r.text)
        again = r.json()["job"]
        deadline = time.monotonic() + 60
        while jobs.status(again, f.root)["status"] in ("running", "queued") and time.monotonic() < deadline:
            time.sleep(0.1)
    st = jobs.status(again, f.root)
    assert st["status"] == "done", st
    assert added[0] not in jobs.step_ids(f.root, jc.DOC)
    assert len(st["added_steps"]) == 1 and st["added_steps"][0] in jobs.step_ids(f.root, jc.DOC)


def _refused_job(f: jc.Fixture) -> tuple[str, list[str]]:
    """A job that adds a python step and runs it, refused at the run: its id and the steps it added."""
    calls = [["add", jc.DOC, "python", "--run=code/step.py", "--after=s001"], ["run", jc.DOC, "{step}"]]
    first = jobs.start(f.root, "test", jc.DOC, calls, estimate_calls=0, stop_on=1)
    deadline = time.monotonic() + 60
    while jobs.status(first["job"], f.root)["status"] in ("running", "queued") and time.monotonic() < deadline:
        time.sleep(0.1)
    st = jobs.status(first["job"], f.root)
    assert st["status"] == "failed" and len(st["added_steps"]) == 1, st
    return first["job"], st["added_steps"]


def test_run_it_takes_only_the_job_that_asked(f):
    """`job` must be the pending item's job: another job's id is refused (400) and nothing is approved or dropped."""
    job, added = _refused_job(f)
    other = jobs.start(f.root, "test", jc.DOC, [["status", jc.DOC]], estimate_calls=0)["job"]
    deadline = time.monotonic() + 60
    while jobs.status(other, f.root)["status"] in ("running", "queued") and time.monotonic() < deadline:
        time.sleep(0.1)
    with running(f.root) as app:
        [item] = get(app, "/api/trust/pending").json()["pending"]
        assert item["job"] == job
        r = post(app, "/api/trust/approve", {"sha256": [item["sha256"]], "job": other})
        assert r.status == 400 and r.json()["error"] == "that job did not ask for this code"
        assert len(get(app, "/api/trust/pending").json()["pending"]) == 1          # not approved
    assert added[0] in jobs.step_ids(f.root, jc.DOC)


def test_run_it_refused_by_a_running_job_drops_nothing(f):
    """Another job is running on the document: the restart would be refused (409), so the refused job's step stays."""
    job, added = _refused_job(f)
    d = jobs.ensure_dir(f.root) / "j20261213-090000-0a0b0c"
    (d / "files").mkdir(parents=True)
    (d / "log.txt").write_text("")
    (d / "job.json").write_text(json.dumps({"id": d.name, "tool": "review", "doc": jc.DOC, "calls": [["status", jc.DOC]],
                                            "status": "running", "pid": None, "workspace": str(f.root),
                                            "started_at": jobs._now(), "estimate_calls": 2}))
    with running(f.root) as app:
        [item] = get(app, "/api/trust/pending").json()["pending"]
        r = post(app, "/api/trust/approve", {"sha256": [item["sha256"]], "job": job})
        assert r.status == 409 and r.json()["job"] == d.name, r.text()
    assert added[0] in jobs.step_ids(f.root, jc.DOC)                              # nothing dropped


def test_pending_never_names_an_old_job_whose_pid_was_reused(f):
    """A job folder is kept after the job ends, so its pid can come back as the pid of a later refusing command's
    parent. Only a job that started at or before the refusal and was running then (or ended at or after it) asked;
    an old finished job with the same pid did not (final review, Important 1)."""
    sha = _refused(f)
    rec = json.loads((f.root / trust.PENDING / f"{sha}.json").read_text())
    d = jobs.ensure_dir(f.root) / "j20200101-090000-0a0b0c"
    (d / "files").mkdir(parents=True)
    (d / "log.txt").write_text("")
    (d / "job.json").write_text(json.dumps({"id": d.name, "tool": "publish", "doc": jc.DOC,
                                            "calls": [["status", jc.DOC]], "status": "done", "pid": rec["ppid"],
                                            "workspace": str(f.root), "started_at": "2020-01-01T09:00:00+00:00",
                                            "finished_at": "2020-01-01T09:01:00+00:00", "code": 0,
                                            "estimate_calls": 0}))
    (d / "result.json").write_text(json.dumps({"error": None}))
    with running(f.root) as app:
        [item] = get(app, "/api/trust/pending").json()["pending"]
        assert item["job"] is None
        r = post(app, "/api/trust/approve", {"sha256": [sha], "job": d.name})
        assert r.status == 400 and r.json()["error"] == "that job did not ask for this code"


def test_pending_names_the_running_job_its_call_ran_in(f):
    """The refused command runs as a job's call: its record names that job's folder, so the app names the job while
    it is still ending, even when the job's pid is not the command's parent (on Windows a venv's python.exe starts
    the interpreter as its own child, so neither the worker's nor the call's pid is the one recorded)."""
    d = jobs.ensure_dir(f.root) / "j20261213-090000-0d0e0f"
    (d / "files").mkdir(parents=True)
    (d / "log.txt").write_text("")
    (d / "job.json").write_text(json.dumps({"id": d.name, "tool": "draft", "doc": jc.DOC, "calls": [["status", jc.DOC]],
                                            "status": "running", "pid": None, "workspace": str(f.root),
                                            "started_at": "2020-01-01T09:00:00+00:00", "estimate_calls": 0}))
    code, out, err = jc.run_json(["run", jc.DOC, "s002", "--json"], {**f.env, jobs.JOB_DIR_ENV: str(d)}, f.root)
    assert code == 2 and "unapproved code: python-step" in out + err, out + err
    with running(f.root) as app:
        [item] = get(app, "/api/trust/pending").json()["pending"]
        assert item["job"] == d.name


def test_a_refused_draft_keeps_its_step_for_run_it(f):
    """A draft job refused on unapproved code keeps the step it added: Run it takes it back and starts the job again.
    (A draft that stops for any other reason takes its step back as it ends; doing that here would keep the job
    running past the moment the app asks to start it again.)"""
    calls = [["add", jc.DOC, "python", "--run=code/step.py", "--after=s001"], ["run", jc.DOC, "{step}"]]
    first = jobs.start(f.root, "draft", jc.DOC, calls, estimate_calls=0, stop_on=1)
    deadline = time.monotonic() + 60
    while jobs.status(first["job"], f.root)["status"] in ("running", "queued") and time.monotonic() < deadline:
        time.sleep(0.1)
    st = jobs.status(first["job"], f.root)
    assert st["status"] == "failed" and len(st["added_steps"]) == 1, st
    assert st["added_steps"][0] in jobs.step_ids(f.root, jc.DOC)                # kept for Run it
    assert "dropped" not in jobs.result(first["job"], f.root)
    with running(f.root) as app:
        [item] = get(app, "/api/trust/pending").json()["pending"]
        r = post(app, "/api/trust/approve", {"sha256": [item["sha256"]], "job": first["job"]})
        assert r.status == 200, r.text()
        again = r.json()["job"]
        while jobs.status(again, f.root)["status"] in ("running", "queued") and time.monotonic() < deadline:
            time.sleep(0.1)
    assert jobs.status(again, f.root)["status"] == "done"
    assert st["added_steps"][0] not in jobs.step_ids(f.root, jc.DOC)
