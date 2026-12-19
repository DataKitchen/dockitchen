"""Live updates (Step 2.5, Task 11; Design calls 6 and 12): the watcher's scanners turn changes in the workspace folder
into `doc`, `docs`, `templates`, `settings` and `site` events, and the open page follows them without a reload: a step
run from the CLI, a teammate's pull while a job runs (Review Focus 2), a new document. A scan reads no file's
contents. `site/` changes rebuild the site the app serves.

The workspace here is the module's own (json_cases' `alpha` plus the documents a test makes), with a local bare
remote and a teammate's clone, so no other test's documents change."""
from __future__ import annotations

import builtins
import json
import os
import queue
import shutil
import subprocess
import time
from pathlib import Path

import pytest

import json_cases as jc
from dockitchen import jobs, portable
from dockitchen.app import bridge, events
from dockitchen.app.api import live

from .browser import app_server, open_app
from .http import preview_get, running

DRAFT = f"<text>{jc.DRAFT}</text>"
WITHIN = 3000           # ms: the brief's "within 3 s"


def _git(cwd: Path, env: dict, *args: str) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, env={**os.environ, **env}, capture_output=True, text=True,
                       encoding="utf-8")
    assert p.returncode == 0, (args, p.stdout, p.stderr)
    return p.stdout


def cli(env: dict, root: Path, *argv: str) -> dict:
    code, out, err = jc.run_json([*argv, "--json"], {**env, "DOCKITCHEN_WORKSPACE": str(root)}, root)
    assert code in (0, 1), (argv, out, err)
    return json.loads(out)


class LiveWs:
    def __init__(self, f: jc.Fixture, mate: Path):
        self.f, self.root, self.env, self.mate = f, f.root, f.env, mate

    def answers(self, *texts: str) -> None:
        self.f.responses.write_text(json.dumps(list(texts)))


@pytest.fixture(scope="module")
def lws(tmp_path_factory):
    base = tmp_path_factory.mktemp("livews")
    f = jc.build(base)
    remote = base / "remote.git"
    _git(base, f.env, "init", "-q", "--bare", str(remote))
    _git(f.root, f.env, "remote", "add", "origin", str(remote))
    for doc in ("fresh", "pulled"):
        cli(f.env, f.root, "new", doc, "--template", "post", "--input", f"title={doc}")
    step = cli(f.env, f.root, "add", "pulled", "draft", "--body", "Draft it.")["step"]
    f.responses.write_text(json.dumps([DRAFT]))
    cli(f.env, f.root, "run", "pulled", step, "--no-review", "--no-steps")
    f.responses.write_text("[]")
    _git(f.root, f.env, "add", "docs")
    _git(f.root, f.env, "commit", "-q", "-m", "two documents")
    _git(f.root, f.env, "push", "-q", "-u", "origin", "main")
    mate = base / "mate"
    _git(base, f.env, "clone", "-q", str(remote), str(mate))
    return LiveWs(f, mate)


@pytest.fixture
def ws_env(lws, monkeypatch):
    for k, v in lws.env.items():
        monkeypatch.setenv(k, v)
    for k in jc.UNSET:
        monkeypatch.delenv(k, raising=False)
    from dockitchen import workspace
    workspace._load.cache_clear()
    bridge.set_root(lws.root)
    live.layout(refresh=True)
    return lws


@pytest.fixture(scope="module")
def lproc(_chromium, lws):
    p = app_server(lws.root, lws.env)
    yield p
    p.stop()


# ---------- the scanners (no browser) ----------

def test_scanner_reads_no_contents(ws_env, monkeypatch):
    scans = (live.scan_docs, live.scan_runs, live.scan_templates, live.scan_settings, live.scan_site)
    for scan in scans:
        scan()                          # the layout is read once, before the scans that count
    reads: list[str] = []

    def refuse(name):
        def f(self_or_file, *a, **k):
            reads.append(f"{name} {self_or_file}")
            raise AssertionError(f"a scan read a file: {name} {self_or_file}")
        return f
    monkeypatch.setattr(Path, "read_text", refuse("read_text"))
    monkeypatch.setattr(Path, "read_bytes", refuse("read_bytes"))
    monkeypatch.setattr(Path, "open", refuse("Path.open"))
    monkeypatch.setattr(builtins, "open", refuse("open"))
    sigs = [scan() for scan in scans]
    monkeypatch.undo()
    assert reads == []
    docs = sigs[0]
    assert {"alpha", "fresh", "pulled"} <= set(docs)
    assert set(sigs[1]) == set(docs)                               # build/ of each document
    assert sigs[2] and sigs[3][0] is not None and sigs[3][1]      # templates, the workspace file, git HEAD/refs


def test_scanner_events(ws_env):
    before = live.scan_docs()
    (ws_env.root / ".claims").mkdir(exist_ok=True)
    claim = ws_env.root / ".claims" / "fresh.yaml"
    claim.write_text("who: pat\n")
    try:
        after = live.scan_docs()
        assert live.docs_changed(before, after) == [("doc", {"doc": "fresh"})]
        gone = {k: v for k, v in after.items() if k != "alpha"}
        assert live.docs_changed(after, gone) == [("doc", {"doc": "alpha"}), ("docs", {})]
    finally:
        claim.unlink()
    runs = live.scan_runs()
    changed = {**runs, "alpha": runs["alpha"] + (("s999", (), ()),)}
    assert live.runs_changed(runs, changed) == [("doc", {"doc": "alpha"})]
    s = live.scan_settings()
    assert live.settings_changed(s, s) == [("settings", {}), ("docs", {})]


def test_site_rebuilt_on_change(ws_env):
    site = ws_env.root / "site"
    site.mkdir()
    (site / "index.md").write_text("---\ntitle: Home\n---\nThe first words.\n")
    q = events.subscribe()
    try:
        with running(ws_env.root, with_site=True) as app:
            assert "The first words." in preview_get(app, "/preview/").text
            time.sleep(1.5)                     # the watcher's first round is the baseline
            (site / "index.md").write_text("---\ntitle: Home\n---\nThe second words, now longer.\n")
            end, got, text = time.monotonic() + 60, [], ""
            while time.monotonic() < end and not (("site", {}) in got and "The second words" in text):
                try:
                    got.append(q.get(timeout=0.5))
                except queue.Empty:
                    pass
                text = preview_get(app, "/preview/").text
            assert ("site", {}) in got, got
            assert "The second words, now longer." in text
    finally:
        events.unsubscribe(q)
        shutil.rmtree(site)


# ---------- in the browser ----------

def _mark(page) -> None:
    page.evaluate("() => { window.__live = 1; }")


def _no_reload(page) -> None:
    assert page.evaluate("window.__live") == 1
    assert page.evaluate("performance.getEntriesByType('navigation').length") == 1


def _canvas(page):
    page.wait_for_function("() => { const f = document.querySelector('iframe.cv'); const w = f && f.contentWindow;"
                           " return !!(w && w.__DK_HOST__ && (w.document.querySelector('.card') || w.document.documentElement.classList.contains('dk-empty'))); }")
    page.wait_for_function("() => document.querySelector('#c-status') && document.querySelector('#c-status').textContent !== ''")
    return next(f for f in page.frames if f.url.rstrip("/").endswith("/canvas"))


def _status(page) -> str:
    return page.evaluate("document.querySelector('#c-status').textContent")


def _has_card(frame, step: str, timeout: int = WITHIN) -> None:
    """The canvas draws a card for `step` (`<step>-...`, or `pending-<step>` for a step not run yet)."""
    frame.wait_for_function("(s) => [...document.querySelectorAll('.card[data-id]')].some((c) =>"
                            " c.dataset.id.startsWith(s + '-') || c.dataset.id === 'pending-' + s)", arg=step,
                            timeout=timeout)


def test_cli_step_appears_without_reload(page, lproc, lws):
    open_app(page, lproc, "/docs/fresh")
    frame = _canvas(page)
    assert _status(page) == "Brief only"
    _mark(page)
    frame.evaluate("() => { window.__live = 1; }")
    added = cli(lws.env, lws.root, "add", "fresh", "draft", "--body", "Draft it.")
    step = added["step"]
    assert added["url"] == f"{lproc.url}/docs/fresh/steps/{step}"            # the app is running: the link
    assert added["lines"][-2:] == [f"open: {added['url']}", f"step {step}: {added['path']}"]
    _has_card(frame, step)
    lws.answers(DRAFT)
    try:
        cli(lws.env, lws.root, "run", "fresh", step, "--no-review", "--no-steps")
    finally:
        lws.answers()
    page.wait_for_function("() => document.querySelector('#c-status').textContent === 'Draft ready'", timeout=WITHIN)
    _no_reload(page)
    assert frame.evaluate("window.__live") == 1                              # the canvas was not reloaded either


def test_pull_brings_steps_mid_job(page, lproc, lws):
    """Review Focus 2: a job runs on the document the app shows; a teammate's step arrives with `git pull`; the
    canvas shows it and the status still says the job runs, without a reload."""
    d = jobs.ensure_dir(lws.root) / jobs.new_id()
    d.mkdir()
    now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    (d / "job.json").write_text(json.dumps({"id": d.name, "tool": "review", "doc": "pulled", "calls": [["status", "pulled"]],
                                            "status": "running", "pid": None, "started_at": now,
                                            "workspace": str(lws.root), "locked": True, "estimate_calls": 2}))
    (d / "log.txt").write_text("")
    lock = portable.hold_lock(d / jobs.ALIVE)               # alive while this process holds it, as a worker does
    try:
        open_app(page, lproc, "/docs/pulled")
        frame = _canvas(page)
        page.wait_for_function("() => document.querySelector('#c-status').textContent === 'Review running'")
        _mark(page)
        mate = cli(lws.env, lws.mate, "add", "pulled", "revise", "--body", "Shorter.")
        _git(lws.mate, lws.env, "add", "docs")
        _git(lws.mate, lws.env, "commit", "-q", "-m", "a teammate's step")
        _git(lws.mate, lws.env, "push", "-q", "origin", "main")
        _git(lws.root, lws.env, "pull", "-q", "--ff-only", "origin", "main")
        _has_card(frame, mate["step"])
        assert _status(page) == "Review running"
        _no_reload(page)
    finally:
        lock.close()
        shutil.rmtree(d)                # leave no job behind for the next test


def test_new_document_appears_in_table(page, lproc, lws):
    open_app(page, lproc, "/documents")
    page.wait_for_selector('#main tr[data-doc="alpha"]')
    _mark(page)
    cli(lws.env, lws.root, "new", "brand-new", "--template", "post", "--input", "title=Brand new")
    page.wait_for_selector('#main tr[data-doc="brand-new"]', timeout=WITHIN)
    _no_reload(page)


def test_page_redrawn_on_its_events_only(page, lproc):
    """live.js draws a page that did not subscribe itself again on its events (no reload, nothing else shown); a page
    with `live: false` is left alone."""
    open_app(page, lproc, "/instructions")
    _mark(page)
    page.evaluate("() => { window.__first = document.querySelector('#main').firstElementChild; }")
    page.evaluate("() => DK.emit('templates', {})")                     # not an instructions event
    page.wait_for_timeout(500)
    assert page.evaluate("document.querySelector('#main').firstElementChild === window.__first")
    page.evaluate("() => DK.emit('settings', {})")
    page.wait_for_function("() => document.querySelector('#main').firstElementChild !== window.__first"
                           " && !!document.querySelector('#main h1')")
    assert page.evaluate("document.querySelectorAll('.toast, [role=alert]').length") == 0
    _no_reload(page)
    page.evaluate("() => DK.go('/settings')")
    page.wait_for_function("() => document.documentElement.dataset.dkReady === 'settings'")
    page.evaluate("() => { window.__first = document.querySelector('#main').firstElementChild; }")
    page.evaluate("() => DK.emit('settings', {})")
    page.wait_for_timeout(500)
    assert page.evaluate("document.querySelector('#main').firstElementChild === window.__first")


def test_served_site_is_this_workspaces(tmp_path):
    """site.served_out(root): the folder this process previews for that workspace only."""
    from dockitchen.app import site
    a, b = tmp_path / "a", tmp_path / "b"
    for r in (a, b):
        (r / "out").mkdir(parents=True)
        site._built[r.resolve()] = r / "out"
    try:
        site.preview(a / "out")
        assert site.served_out(a) == a / "out"
        assert site.served_out(b) is None                  # built, not previewed
        assert site.served_out(tmp_path / "c") is None
        site.stop(a / "out")
        assert site.served_out(a) is None                  # no longer previewed
    finally:
        site.stop(a / "out")
        for r in (a, b):
            site._built.pop(r.resolve(), None)


def test_theme_only_page_still_redrawn(page, lproc):
    """A page that subscribed only to `theme` (not a data event) is still drawn again on its events."""
    open_app(page, lproc, "/documents")
    page.evaluate("""() => { window.__probe = 0;
      DK.page('probe-live', { match: /^\\/probe-live\\/?$/, tab: 'documents', title: () => 'Probe',
        render(main) { window.__probe++; DK.on('theme', () => {}); main.append(DK.el('p', null, 'probe')); } });
      DK.go('/probe-live'); }""")
    page.wait_for_function("() => window.__probe === 1")
    assert page.evaluate("() => DK.current().subscribed") is False
    _mark(page)
    page.evaluate("() => DK.emit('docs', {})")
    page.wait_for_function("() => window.__probe === 2")
    _no_reload(page)
