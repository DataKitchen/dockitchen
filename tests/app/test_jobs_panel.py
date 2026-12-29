"""The Jobs panel (Step 2.5, Task 7; Design calls 13 and 16j): `GET /api/jobs`, `POST /api/jobs/{job}/cancel`, the
`jobs` watcher, and in the browser the panel's rows and copy (the mockup's renderJobs), the Jobs button's counts, the
document bar's progress and Cancel, and screenshot pairs with the mockup. A job's worker outlives the app that was
running when it started and shows in the next one (Review Focus 5); a job whose worker is gone shows as stopped.

The workspace here is the app's own (json_cases' `alpha`), not the shared `app_ws`, so jobs never change another
test's documents. Running jobs are either written by hand (this process holds their `.alive` lock, as a worker does)
or real jobs whose model call blocks until the test cancels them."""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import json_cases as jc
from dockitchen import jobs, portable
from dockitchen.app import bridge
from dockitchen.app.api import jobs as api

from .browser import app_server, open_app
from .compare import box, mockup_page, set_viewport, shot_pair, styles
from .http import get, post, running

PROGRESS = "dockitchen-progress: call done "
BLOCK = """import os, sys, time
if os.environ.get("JOBS_PANEL_BLOCK"):     # the app process hands its jobs the hook's variables too (Task 8 scrub)
    from dockitchen.backends import env as backend_env
    _real = backend_env.tuning
    backend_env.tuning = lambda environ=os.environ: {**_real(environ), **{
        k: v for k, v in os.environ.items() if k in ("PYTHONPATH",) or k.startswith("JOBS_PANEL_")}}
if os.environ.get("JOBS_PANEL_BLOCK") and sys.argv[1:3] == ["--json", "run"]:     # a job's run call only
    from dockitchen.backends import fake
    real = fake.FakeBackend.complete
    def complete(self, system, user, model, read_dirs=None):
        open(os.environ["JOBS_PANEL_BLOCK"], "a").write(str(os.getpid()) + "\\n")
        release = os.environ.get("JOBS_PANEL_RELEASE")
        while not (release and os.path.exists(release)):
            time.sleep(0.05)
        return real(self, system, user, model, read_dirs)
    fake.FakeBackend.complete = complete
"""
_held: list = []


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def hand_job(root: Path, status: str = "running", tool: str = "review", doc: str | None = "alpha",
             log: str = "", estimate: int | None = 4, finished: datetime | None = None, **extra) -> str:
    """A job written by hand; a running one is alive while this process holds its lock (`release()` lets go)."""
    job_id = jobs.new_id()
    while (Path(root) / jobs.DIR / job_id).exists():
        job_id = jobs.new_id()
    d = jobs.ensure_dir(root) / job_id
    d.mkdir()
    now = datetime.now(timezone.utc)
    job = {"id": job_id, "tool": tool, "doc": doc, "calls": [["status", "alpha"]], "status": status, "pid": None,
           "started_at": _iso(now - timedelta(seconds=20)), "workspace": str(root), "locked": True,
           "estimate_calls": estimate, **extra}
    if status != "running":
        job["finished_at"] = _iso(finished or now)
        job["code"] = 0 if status == "done" else (2 if status == "failed" else None)
    (d / "job.json").write_text(json.dumps(job))
    (d / "log.txt").write_text(log)
    if status == "running":
        _held.append(portable.hold_lock(d / jobs.ALIVE))
    return job_id


def release() -> None:
    while _held:
        _held.pop().close()


def lines(*secs: float) -> str:
    return "".join(f"{PROGRESS}{s}\n" for s in secs)


def steps(f) -> list[str]:
    return jobs.step_ids(f.root, "alpha")


# ---------- fixtures ----------

@pytest.fixture(scope="module")
def jws(tmp_path_factory):
    return jc.build(tmp_path_factory.mktemp("jobsws"))


@pytest.fixture(autouse=True)
def _clean(jws):
    """Each test starts with no jobs; no lock is left held."""
    release()
    shutil.rmtree(jws.root / jobs.DIR, ignore_errors=True)
    yield
    release()


@pytest.fixture
def env(jws, monkeypatch):
    for k, v in jws.env.items():
        monkeypatch.setenv(k, v)
    for k in jc.UNSET:
        monkeypatch.delenv(k, raising=False)
    from dockitchen import workspace
    workspace._load.cache_clear()
    bridge.set_root(jws.root)
    return jws


@pytest.fixture
def blocking(tmp_path, monkeypatch):
    """Jobs started from this process block in their run call's model call until `blocking.release()`."""
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(BLOCK)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(hook), os.environ.get("PYTHONPATH")])))
    marks = tmp_path / "blocked"
    monkeypatch.setenv("JOBS_PANEL_BLOCK", str(marks))
    monkeypatch.setenv("JOBS_PANEL_RELEASE", str(tmp_path / "release"))

    class B:
        file = marks

        @staticmethod
        def release():
            (tmp_path / "release").write_text("go")

        @staticmethod
        def count() -> int:
            return len(marks.read_text().split()) if marks.is_file() else 0
    yield B
    B.release()


def blocked_job(f, blocking, tool: str = "rebuild") -> str:
    """add + run on alpha, started from this process, waiting inside the run's model call: its id."""
    n = blocking.count()
    started = jobs.start(f.root, tool, "alpha", [["add", "alpha", "revise", "--body", "Shorter."],
                                                 ["run", "alpha", "{step}", "--no-review", "--no-steps"]],
                         estimate_calls=2)
    end = time.monotonic() + 60
    while blocking.count() == n and time.monotonic() < end:
        time.sleep(0.05)
    assert blocking.count() > n, jobs.status(started["job"], f.root)
    return started["job"]


@pytest.fixture(scope="module")
def jproc(_chromium, jws):
    p = app_server(jws.root, jws.env)
    yield p
    p.stop()


@pytest.fixture
def app(page, jproc):
    return open_app(page, jproc, "/documents")


def open_panel(page):
    page.click("#jobsbtn")
    page.wait_for_selector("#jobs:not([hidden])")


def reload(page, jproc, path: str = "/documents"):
    open_app(page, jproc, path)
    page.wait_for_function("() => window.DK && DK.jobs")


# ---------- the API, the watcher and the app's lifetime (no browser) ----------

def test_api_lists_running_first_then_recent_finished(env):
    root = env.root
    old = hand_job(root, "done", finished=datetime.now(timezone.utc) - timedelta(hours=25))
    done = hand_job(root, "done", tool="draft", finished=datetime.now(timezone.utc) - timedelta(minutes=5))
    cancelled = hand_job(root, "cancelled", added_steps=["s9"], dropped=["s9"])
    first = hand_job(root, log=lines(10, 10), estimate=4)
    with running(root) as app:
        r = get(app, "/api/jobs")
    assert r.status == 200
    rows = r.json()["jobs"]
    assert [j["job"] for j in rows] == [first, cancelled, done]          # the 25-hour-old one is left out
    assert old not in [j["job"] for j in rows]
    run = rows[0]
    assert run["status"] == "running" and run["percent"] == 50 and run["label"] == "Review"
    assert run["title"] == "A title" and run["detail"] == "2 of 4 model calls done" and "progress" not in run
    assert rows[1]["detail"] == "Stopped. Nothing was saved."
    assert rows[2]["label"] == "First draft" and rows[2]["detail"] == "First draft written. Open the document to read it."


def test_api_keeps_only_20_finished(env):
    for n in range(api.FINISHED_SHOWN + 3):
        hand_job(env.root, "done", finished=datetime.now(timezone.utc) - timedelta(minutes=n))
    assert len(api.listing(env.root)) == api.FINISHED_SHOWN


def test_cancel_route_runs_the_command(env, blocking):
    before = steps(env)
    job = blocked_job(env, blocking)
    with running(env.root) as app:
        r = post(app, f"/api/jobs/{job}/cancel")
        assert r.status == 200, r.text
        assert r.json()["status"] == "cancelled" and len(r.json()["dropped"]) == 1
        again = post(app, f"/api/jobs/{job}/cancel")
        assert again.status == 400 and again.json()["error"] == f"job {job} has finished"
        assert post(app, "/api/jobs/not-a-job/cancel").status == 400
    assert steps(env) == before


def test_watcher_sends_jobs_on_change(env):
    a = api.scan()
    job = hand_job(env.root)
    b = api.scan()
    assert a != b and api.on_change(a, b) == [("jobs", {})]
    (env.root / jobs.DIR / job / "log.txt").write_text(lines(3))
    assert api.scan() != b


def test_lost_job_shown_as_stopped(env):
    job = hand_job(env.root)
    release()                           # the worker is gone (killed, the machine restarted)
    row = next(j for j in api.listing(env.root) if j["job"] == job)
    assert row["status"] == "lost" and row["detail"] == api.LOST and row["left_s"] is None


START = """import sys
from pathlib import Path
from dockitchen import jobs
print(jobs.start(Path(sys.argv[1]), "rebuild", "alpha", [["add", "alpha", "revise", "--body", "Shorter."],
      ["run", "alpha", "{step}", "--no-review", "--no-steps"]], estimate_calls=1)["job"])
"""


def test_job_outlives_app_and_shows_in_next(env, blocking, tmp_path):
    """Review Focus 5: an app is running when a job starts; the app is killed; the job's worker goes on, shows as
    running in the next app, and finishes there."""
    if portable.WINDOWS:
        pytest.skip("POSIX signals")
    env.responses.write_text(json.dumps([f"<text>{jc.DRAFT}</text>"]))     # read before the call blocks
    first = app_server(env.root, env.env)
    try:
        p = subprocess.run([sys.executable, "-c", START, str(env.root)], cwd=env.root, capture_output=True,
                           text=True, check=True, env=os.environ.copy())
        job = p.stdout.strip()
        end = time.monotonic() + 60
        while blocking.count() == 0 and time.monotonic() < end:
            time.sleep(0.05)
        first.proc.send_signal(signal.SIGKILL)
        first.proc.wait()
    finally:
        first.stop()
    second = app_server(env.root, env.env)
    try:
        def listed():
            return {j["job"]: j for j in get(second, "/api/jobs").json()["jobs"]}
        assert listed()[job]["status"] == "running"
        blocking.release()
        end = time.monotonic() + 60
        while listed()[job]["status"] == "running" and time.monotonic() < end:
            time.sleep(0.1)
        assert listed()[job]["status"] == "done", jobs.result(job, env.root)
    finally:
        second.stop()


def test_ctrl_c_leaves_the_apps_job_running_and_next_app_shows_its_result(env, blocking):
    """docs/how-to/use-the-app.md: "Press Ctrl-C to stop the app. A job that is running is not stopped: it runs in its
    own process and goes on. Its result shows in Jobs the next time you start the app." The app starts the job (its
    worker is the app's child); Ctrl-C in the terminal signals the app's whole process group; the app exits 0, the
    worker goes on and finishes with no app running; the next app lists the job as done."""
    if portable.WINDOWS:
        pytest.skip("POSIX process groups")
    env.responses.write_text(json.dumps([f"<text>{jc.DRAFT}</text>"]))
    first = app_server(env.root, env.env, new_session=True)
    try:
        r = post(first, "/api/docs/alpha/draft")
        assert r.status == 200, r.text
        job = r.json()["job"]
        end = time.monotonic() + 60
        while blocking.count() == 0 and time.monotonic() < end:
            time.sleep(0.05)
        assert blocking.count() == 1, jobs.status(job, env.root)
        os.killpg(first.proc.pid, signal.SIGINT)                 # what Ctrl-C in the app's terminal does
        assert first.proc.wait(timeout=30) == 0
    finally:
        first.stop()
    assert jobs.status(job, env.root)["status"] == "running"     # the worker did not get the Ctrl-C
    blocking.release()
    end = time.monotonic() + 60
    while jobs.status(job, env.root)["status"] == "running" and time.monotonic() < end:
        time.sleep(0.1)
    second = app_server(env.root, env.env)
    try:
        rows = {j["job"]: j for j in get(second, "/api/jobs").json()["jobs"]}
        assert rows[job]["status"] == "done", jobs.result(job, env.root)
        assert rows[job]["label"] == "First draft"
    finally:
        second.stop()


# ---------- the browser ----------

def row(page, job: str):
    return page.locator(f'#joblist .job[data-job="{job}"]')


def test_empty_panel(app):
    open_panel(app)
    assert app.inner_text("#joblist .empty b") == "No jobs"
    assert app.inner_text("#joblist .empty span") == "Drafts, reviews and publishes you start show here with their progress."
    assert app.inner_text("#jobcount") == "· none running"
    assert app.get_attribute("#jobsbtn", "aria-label") == "Jobs, none running"


def test_panel_rows_and_copy(page, jproc, jws):
    run = hand_job(jws.root, log=lines(30, 30), estimate=4)
    done_at = datetime.now(timezone.utc) - timedelta(minutes=3)
    done = hand_job(jws.root, "done", tool="draft", finished=done_at)
    cancelled = hand_job(jws.root, "cancelled", tool="publish", added_steps=["s1"], dropped=["s1"])
    lost = hand_job(jws.root, tool="apply_points")
    _held.pop().close()                 # its worker is gone
    reload(page, jproc)
    page.wait_for_function("() => document.querySelector('#jobcount').textContent === '· 1 running'")
    assert page.get_attribute("#jobsbtn", "aria-label") == "Jobs, 1 running"
    open_panel(page)
    order = page.eval_on_selector_all("#joblist .job", "(rs) => rs.map((r) => r.dataset.job)")
    assert order[0] == run and set(order) == {run, done, cancelled, lost}
    r = row(page, run)
    assert r.locator(".l1 b").inner_text() == "Review" and r.locator(".l1 .jt").inner_text() == "A title"
    assert re.fullmatch(r"about \d+ (min|s) left", r.locator(".l1 .r").inner_text())
    bar = r.locator(".pbar")
    assert bar.get_attribute("role") == "progressbar" and bar.get_attribute("aria-valuenow") == "50"
    assert bar.get_attribute("aria-valuemin") == "0" and bar.get_attribute("aria-valuemax") == "100"
    assert re.fullmatch(r"50%, about \d+ (min|s) left", bar.get_attribute("aria-valuetext"))
    assert bar.get_attribute("aria-label") == "Review: A title"
    assert r.locator(".l3 span").inner_text() == "2 of 4 model calls done"
    assert r.locator(".l3 button").inner_text() == "Cancel"
    hhmm = done_at.astimezone().strftime("%H:%M")
    d = row(page, done)
    assert d.locator(".l1 .r").inner_text() == f"Done at {hhmm}"
    assert d.locator(".l3 span").inner_text() == "First draft written. Open the document to read it."
    assert d.locator(".l3 a").inner_text() == "Open" and d.locator(".l3 a").get_attribute("href") == "/docs/alpha"
    assert d.locator(".pbar").count() == 0
    c = row(page, cancelled)
    assert c.locator(".l1 .r").inner_text() == "Cancelled"
    assert c.locator(".l3 span").inner_text() == "Stopped. Nothing was saved."
    lo = row(page, lost)
    assert lo.locator(".l1 .r").inner_text() == "Stopped" and lo.locator(".l1 b").inner_text() == "Apply your picks"
    page.click(f'#joblist .job[data-job="{done}"] .l3 a')       # Open goes to the document and closes the panel
    page.wait_for_function("() => location.pathname === '/docs/alpha'")
    assert page.is_hidden("#jobs")


def test_hostile_title_is_text(page, jproc, jws, tmp_path):
    doc = jws.docs / "evil"
    (doc / "recipe" / "steps").mkdir(parents=True)
    (doc / "recipe" / "seed.md").write_text("# <img src=x onerror=\"window.__pwned=1\">" + "x" * 300 + "\n")
    try:
        hand_job(jws.root, doc="evil")
        reload(page, jproc)
        set_viewport(page, 390)
        open_panel(page)
        t = page.locator("#joblist .job .jt").first.inner_text()
        assert t.startswith("<img src=x onerror=") and not page.evaluate("() => window.__pwned")
        assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
        assert page.evaluate("() => { const p = document.querySelector('#jobs').getBoundingClientRect();"
                             " return p.left >= 0 && p.right <= window.innerWidth; }")
    finally:
        shutil.rmtree(doc)


def test_cancel_from_panel_and_docbar(page, jproc, jws, blocking, monkeypatch):
    for k, v in jws.env.items():
        monkeypatch.setenv(k, v)
    before = steps(jws)
    job = blocked_job(jws, blocking)
    reload(page, jproc)
    open_panel(page)
    r = row(page, job)
    posts: list = []
    page.on("request", lambda q: posts.append(q.url) if q.method == "POST" and q.url.endswith("/cancel") else None)
    # B3: Cancel asks first. Keep running (the focus), Escape and a click outside send nothing; Cancel job sends it
    r.locator(".l3 button").click()
    page.wait_for_selector("#jb-cf[role=alertdialog]")
    assert page.inner_text("#jb-cf h2") == "Cancel this job?"
    title = page.evaluate("(j) => { const x = DK.jobs.list().find((r) => r.job === j); return x.label + ': ' + (x.title || x.doc); }", job)
    assert page.inner_text("#jb-cf .jb-cf-what") == title
    assert page.evaluate("() => document.activeElement.id") == "jb-cf-keep"
    page.click("#jb-cf-keep")
    assert page.locator("#jb-cf").count() == 0 and page.is_visible("#jobs")
    r.locator(".l3 button").click()
    page.keyboard.press("Escape")
    assert page.locator("#jb-cf").count() == 0 and page.is_visible("#jobs")
    r.locator(".l3 button").click()
    page.mouse.click(5, 5)                                         # outside the box, on the scrim
    assert page.locator("#jb-cf").count() == 0
    page.wait_for_timeout(300)
    assert posts == [] and jobs.status(job, jws.root)["status"] in ("running", "queued")
    if page.is_hidden("#jobs"):
        open_panel(page)
    r.locator(".l3 button").click()
    page.click("#jb-cf-go")
    page.wait_for_function("(j) => { const r = document.querySelector(`#joblist .job[data-job=\"${j}\"]`);"
                           " return r && r.querySelector('.l3 span').textContent === 'Stopped. Nothing was saved.'; }",
                           arg=job, timeout=30000)
    assert r.locator(".l1 .r").inner_text() == "Cancelled"
    assert r.locator(".l3 span").inner_text() == "Stopped. Nothing was saved."
    assert page.inner_text("#jobcount") == "· none running"
    assert steps(jws) == before and jobs.status(job, jws.root)["status"] == "cancelled"
    page.keyboard.press("Escape")

    job2 = blocked_job(jws, blocking, tool="review")
    reload(page, jproc, "/docs/alpha")
    page.wait_for_selector("#c-jprog:not([hidden])")
    assert re.fullmatch(r"\d+% · Revising · about \d+ (min|s) left", page.inner_text("#c-jprog"))
    assert page.get_attribute("#c-jcancel", "aria-label") == "Cancel review"
    assert page.is_visible("#c-jcancel")
    page.click("#c-jcancel")
    page.click("#jb-cf-go")                                        # the doc bar's Cancel asks the same way
    page.wait_for_selector("#c-jprog", state="hidden", timeout=30000)
    assert page.is_hidden("#c-jcancel")
    end = time.monotonic() + 30
    while "dropped" not in jobs.status(job2, jws.root) and time.monotonic() < end:     # the bar hides at "cancelled"
        time.sleep(0.05)
    assert jobs.status(job2, jws.root)["status"] == "cancelled" and steps(jws) == before


def test_phase_shows_and_the_countdown_goes_while_points_are_applied(page, jproc, jws):
    """0.6.0: a review job names its phase in the panel and the document bar; while the meta-reviewer's picks are
    applied (or once the estimate has run out) there is no "about N left", only the phase."""
    ph = "dockitchen-progress: phase "
    reviewing = hand_job(jws.root, log=f"{ph}review Reviewing (1 of 3)\n" + lines(30) + f"{ph}review Reviewing (2 of 3)\n",
                         estimate=5)
    reload(page, jproc)
    open_panel(page)
    r = row(page, reviewing)
    assert r.locator(".l3 span").inner_text() == "Reviewing (2 of 3) · 1 of 5 model calls done"
    assert re.fullmatch(r"20%, Reviewing \(2 of 3\) · about \d+ (min|s) left", r.locator(".pbar").get_attribute("aria-valuetext"))
    release()
    shutil.rmtree(jws.root / jobs.DIR, ignore_errors=True)
    applying = hand_job(jws.root, log=lines(80, 20) + f"{ph}apply Applying 4 points\n", estimate=3)
    reload(page, jproc, "/docs/alpha")
    page.wait_for_selector("#c-jprog:not([hidden])")
    assert page.inner_text("#c-jprog") == "66% · Applying 4 points"
    open_panel(page)
    r = row(page, applying)
    assert r.locator(".l1 .r").inner_text() == "Running"
    assert r.locator(".l3 span").inner_text() == "Applying 4 points · 2 of 3 model calls done"
    assert r.locator(".pbar").get_attribute("aria-valuetext") == "66%, Applying 4 points"
    page.keyboard.press("Escape")


def test_counts_update_on_events(app, jws):
    assert app.inner_text("#jobcount") == "· none running"
    job = hand_job(jws.root)
    app.wait_for_function("() => document.querySelector('#jobcount').textContent === '· 1 running'", timeout=15000)
    assert app.inner_text("#jobcount-s") == "1"
    d = jws.root / jobs.DIR / job
    data = json.loads((d / "job.json").read_text())
    (d / "job.json").write_text(json.dumps({**data, "status": "done", "code": 0, "finished_at": _iso(datetime.now())}))
    release()
    app.wait_for_function("() => document.querySelector('#jobcount').textContent === '· none running'", timeout=15000)
    assert app.inner_text("#jobcount-s") == ""


def test_a_job_that_starts_before_the_event_stream_connects_still_counts(page, jproc, jws):
    """The page is drawn (and has fetched /api/jobs) before /api/events is open: a `jobs` event published in between
    reaches no one. When the stream opens the page fetches the jobs again, so a job that started then still shows."""
    page.context.add_init_script("""(() => {
      const Real = window.EventSource;
      window.__dkStreamOpen = false;
      window.EventSource = function (url, opts) {          // a slow first connection: the stream opens 2.5 s late
        const self = this, real = { readyState: 0 };
        let src = null, handlers = [];
        setTimeout(() => {
          src = new Real(url, opts);
          handlers.forEach(([t, fn]) => src.addEventListener(t, fn));
          src.onopen = (e) => { window.__dkStreamOpen = true; if (self.onopen) self.onopen(e); };
          src.onerror = (e) => { if (self.onerror) self.onerror(e); };
        }, 2500);
        this.addEventListener = (t, fn) => { handlers.push([t, fn]); if (src) src.addEventListener(t, fn); };
        this.close = () => { if (src) src.close(); };
      };
    })()""")
    open_app(page, jproc, "/documents")
    page.wait_for_function("() => window.DK && DK.jobs")
    assert page.inner_text("#jobcount") == "· none running"
    hand_job(jws.root)
    time.sleep(2.0)                  # the watcher (every 1 s) has published its event to no one
    assert not page.evaluate("window.__dkStreamOpen")
    page.wait_for_function("() => document.querySelector('#jobcount').textContent === '· 1 running'", timeout=15000)


@pytest.mark.parametrize("width", [1440, 760, 390])
def test_like_mockup_shots(page, jproc, jws, width):
    hand_job(jws.root, log=lines(20, 20, 20, 20, 20), estimate=9)
    hand_job(jws.root, "done", tool="draft", finished=datetime.now(timezone.utc) - timedelta(minutes=8))
    hand_job(jws.root, "cancelled", tool="publish", dropped=[])
    reload(page, jproc)
    page.wait_for_function("() => document.querySelector('#jobcount').textContent === '· 1 running'")
    set_viewport(page, width)
    page.wait_for_function("(w) => window.innerWidth === w", arg=width)
    mock = mockup_page(page, "documents", width)
    for p in (page, mock):
        p.click("#jobsbtn")
        p.wait_for_selector("#jobs:not([hidden])")
    for sel, props in (("#jobs", ["position", "width", "border-radius", "box-shadow", "background-color", "overflow-y"]),
                       ("#jobs header", ["font-size", "font-weight", "padding-top", "padding-left", "border-bottom-width"]),
                       ("#joblist .job", ["padding-top", "padding-left", "display", "row-gap"]),
                       ("#joblist .job:last-child", ["border-bottom-width"]),
                       ("#joblist .job .l1 .r", ["font-size", "color", "white-space"]),
                       ("#joblist .job .pbar", ["height", "border-radius", "background-color"]),
                       ("#joblist .job .pbar > i", ["background-color"]),
                       ("#joblist .job .l3", ["font-size", "color"]),
                       ("#joblist .job .l3 .btn", ["height", "border-radius", "font-size"])):
        assert styles(page, sel, props) == styles(mock, sel, props), sel
    a, m = box(page, "#jobs"), box(mock, "#jobs")
    assert abs(a[0] - m[0]) <= 2 and abs(a[1] - m[1]) <= 2 and abs(a[2] - m[2]) <= 2, (a, m)     # anchored alike
    jb = box(page, "#jobsbtn")
    assert abs((a[0] + a[2]) - (jb[0] + jb[2])) <= 2 or width < 480       # right edges lined up (kept on screen)
    if width <= 760:
        assert page.is_visible("#jobcount-s") and page.inner_text("#jobcount-s") == "1"
    assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
    a_shot, m_shot = shot_pair("jobs-panel", page, mock, width)
    assert a_shot.stat().st_size > 1000 and m_shot.stat().st_size > 1000


def test_cancelled_copy_says_what_was_kept(env):
    def detail(**extra):
        job = hand_job(env.root, "cancelled", tool="rebuild", **extra)
        return next(j for j in api.listing(env.root) if j["job"] == job)["detail"]
    assert detail(added_steps=["s2"], dropped=["s2"]) == "Stopped. Nothing was saved."
    assert detail(ran_steps=["s001"], dropped=[]) == "Stopped. Kept what finished: s001."
    assert detail(added_steps=["s2", "s3"], ran_steps=["s2"], dropped=["s3"]) == "Stopped. Kept what finished: s2."
    assert detail() == "Stopping. Removing the steps it had not finished."


def test_a_queued_job_shows_as_running_in_the_panel(page, jproc, jws):
    """The server has accepted it and not started it: the count, the row and the document's bar all treat it as live."""
    from dockitchen.identity import Requester
    req = jobs.JobRequest(tool="review", doc="alpha", calls=[["status", "alpha"]], files={},
                          requester=Requester("pat", "Pat", "pat@example.com", "app", "acct"), backend="fake",
                          estimate_calls=4, stop_on=1)
    job = jobs.enqueue(jws.root, req)
    page.clock.install()        # the panel's one-second countdown runs when the test says (page.clock.run_for)
    reload(page, jproc)
    page.wait_for_function("() => document.querySelector('#jobcount').textContent === '· 1 running'")
    open_panel(page)
    r = row(page, job)
    assert r.get_attribute("data-status") == "queued" and r.locator(".l1 .r").inner_text() == "Queued"
    page.clock.run_for(2500)    # 0.7.2 (a CI flake): the countdown's ticks once said "Running" for a queued job
    assert r.get_attribute("data-status") == "queued" and r.locator(".l1 .r").inner_text() == "Queued"
    assert r.locator(".l3 span").inner_text() == "Waiting to start"
    open_app(page, jproc, "/docs/alpha")
    page.wait_for_function("() => window.DK && DK.jobs && DK.jobs.running && !!DK.jobs.running('alpha')")
