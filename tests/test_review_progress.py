"""A review job's progress (0.6.0 fix): with the template's `review.meta.auto` on, `review` runs the reviewers, then
the meta-reviewer, then applies its picks as a new version. The estimate counts all three (counted as `draft`'s
automatic review is, templates_lib.call_count), every one of those model calls writes its `call done` line, and the
job's status names the phase it is in. Once the estimate has run out, or while the apply runs (its time follows the
document's length, not the reviewers'), there is no seconds-left figure, and `percent` stays under 95 until done."""
from __future__ import annotations

import json
import time

import pytest
import yaml

import json_cases
from dockitchen import jobs, mcp_tools, portable
from dockitchen.engine import progress

DRAFT = f"<text>{json_cases.DRAFT}</text>"
REVIEW = "<text>1. [high] Cut the intro.</text>"
META = "## Apply\n1. Cut the intro.\n## Rejected\n"
_held: list = []


@pytest.fixture
def ws(tmp_path, monkeypatch):
    f = json_cases.build(tmp_path)
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("WRITER_AUTO_REVIEW", "1")      # json_cases turns it off; a review job runs with it on
    monkeypatch.delenv(progress.ENV, raising=False)
    monkeypatch.chdir(f.root)
    from dockitchen import workspace
    workspace._load.cache_clear()
    judges = f.root / "org" / "personas" / "judges"
    judges.mkdir(exist_ok=True)
    (judges / "meta-reviewer.md").write_text("a meta-reviewer\n")
    (f.root / "org" / "personas" / "reviewers" / "buyer.md").write_text("a buyer\n")
    yield f
    while _held:
        _held.pop().close()


def wait(job_id: str, root, timeout: float = 120) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        st = jobs.status(job_id, root)
        if st["status"] not in jobs.LIVE:
            return st
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} still running: {jobs.status(job_id, root)}")


def _set_state(f, **kv) -> None:
    from dockitchen.engine.config import state_file_for
    sf = state_file_for(f.docs / "alpha")
    state = (yaml.safe_load(sf.read_text()) or {}) if sf.is_file() else {}
    sf.write_text(yaml.safe_dump({**state, **kv}))


# --- the estimate ---

def test_mcp_review_estimate_counts_the_meta_review_and_its_apply(ws):
    assert jobs.estimate_calls("review", {"doc": "alpha"}, ws.root) == 3             # editor, meta-review, apply
    assert jobs.estimate_calls("review", {"doc": "alpha", "reviewers": ["editor", "buyer"]}, ws.root) == 4


def test_review_estimate_agrees_with_the_draft_count(ws):
    """The review round inside `draft`'s count is the same number the review job starts with."""
    with_round = jobs.draft_calls("alpha", ws.root)
    _set_state(ws, auto_review=False)
    without = jobs.draft_calls("alpha", ws.root)
    _set_state(ws, auto_review=True)
    assert with_round - without == jobs.review_calls("alpha", ws.root) == 3


def test_review_estimate_without_auto_apply(ws):
    """The document's `auto_meta: false` wins over the template: the MCP review runs only the reviewers; the web
    app's review then runs the meta-reviewer on its own (no apply)."""
    _set_state(ws, auto_meta=False)
    assert jobs.estimate_calls("review", {"doc": "alpha"}, ws.root) == 1
    assert jobs.review_calls("alpha", ws.root, meta_without_auto=True) == 2
    assert jobs.draft_calls("alpha", ws.root) == 2      # draft, editor (no template steps here): no meta-review either


def test_mcp_review_job_answers_the_estimate(ws):
    seen = {}

    def submit(req):
        seen["estimate"] = req.estimate_calls
        return {"job": "20261222-000000-abcd", "status": "queued", "doc": req.doc, "position": 1}

    out = mcp_tools.call("review", {"doc": "alpha"}, ws.root, requester=object(), submit=submit)["structuredContent"]
    assert seen["estimate"] == 3 and out["estimate_calls"] == 3, out


# --- the calls the job makes ---

def test_review_job_counts_every_call_it_makes(ws):
    """The bug: one reviewer, estimate 1, done_calls 2 at the end (the meta-reviewer's call wrote no line). Now the
    reviewer, the meta-review and the apply each write one, and the estimate is 3."""
    ws.responses.write_text(json.dumps([REVIEW, META, DRAFT]))
    calls = mcp_tools.TOOLS["review"].calls({"doc": "alpha"})
    started = jobs.start(ws.root, "review", "alpha", calls,
                         estimate_calls=jobs.estimate_calls("review", {"doc": "alpha"}, ws.root))
    st = wait(started["job"], ws.root)
    assert st["status"] == "done", (st, (ws.root / jobs.DIR / started["job"] / "log.txt").read_text())
    assert st["estimate_calls"] == 3 and st["done_calls"] == 3, st
    log = (ws.root / jobs.DIR / started["job"] / "log.txt").read_text()
    phases = [ln[len(progress.PHASE):] for ln in log.splitlines() if ln.startswith(progress.PHASE)]
    assert phases == ["review Reviewing (1 of 1)", "meta Choosing points", "apply Applying 1 point"], log


# --- the status ---

def hand_job(root, log: str, estimate: int | None) -> str:
    job_id = jobs.new_id()
    d = jobs.ensure_dir(root) / job_id
    d.mkdir()
    from datetime import datetime, timezone
    (d / "job.json").write_text(json.dumps({
        "id": job_id, "tool": "review", "doc": "alpha", "calls": [["status", "alpha"]], "status": "running",
        "pid": None, "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "workspace": str(root), "locked": True, "estimate_calls": estimate}))
    (d / "log.txt").write_text(log)
    _held.append(portable.hold_lock(d / jobs.ALIVE))
    return job_id


def done(*secs: float) -> str:
    return "".join(f"{progress.PREFIX}{s}\n" for s in secs)


def phase(kind: str, text: str) -> str:
    return f"{progress.PHASE}{kind} {text}\n"


def test_status_names_the_phase(ws):
    log = phase("review", "Reviewing (1 of 3)") + done(20) + phase("review", "Reviewing (2 of 3)")
    st = jobs.status(hand_job(ws.root, log, 5), ws.root)
    assert st["phase"] == "Reviewing (2 of 3)" and st["left_s"] is not None and st["percent"] == 20, st
    st = jobs.status(hand_job(ws.root, "", 5), ws.root)
    assert st["phase"] is None


def test_no_countdown_while_the_apply_runs(ws):
    log = phase("review", "Reviewing (1 of 1)") + done(80) + phase("meta", "Choosing points") + done(20)
    log += phase("apply", "Applying 4 points")
    st = jobs.status(hand_job(ws.root, log, 3), ws.root)
    assert st["phase"] == "Applying 4 points" and st["left_s"] is None and st["percent"] == 66, st


def test_no_countdown_once_the_estimate_has_run_out(ws):
    """The 0.5.4 report: estimate 1, one call done, the job still running: it said 95% and 1 s left for 4 minutes."""
    st = jobs.status(hand_job(ws.root, done(80.5), 1), ws.root)
    assert st["left_s"] is None and st["percent"] < 95, st
    st = jobs.status(hand_job(ws.root, done(3, 3, 3, 3, 3), 4), ws.root)
    assert st["left_s"] is None and st["percent"] < 95, st


def test_percent_stays_under_95_while_calls_are_outstanding(ws):
    st = jobs.status(hand_job(ws.root, done(*[3] * 19), 20), ws.root)
    assert st["percent"] < 95 and st["left_s"] is not None, st


def test_jobs_panel_line_names_the_phase(ws):
    from dockitchen.app.api import jobs as api_jobs
    st = jobs.status(hand_job(ws.root, done(80) + phase("meta", "Choosing points"), 3), ws.root)
    assert api_jobs.detail(st, ws.root) == "Choosing points · 1 of 3 model calls done"
