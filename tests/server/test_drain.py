"""`dockitchen serve drain` (Step 2.6 M4, Task 48): empty a server of running jobs before an upgrade.

The running job is a stand-in: `jobs._spawn` is replaced so a claimed job starts no worker; the test holds the job's
`.alive` lock (so the executor sees a live worker) and finishes the job itself by writing job.json `done`."""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

import httpx
import pytest
import yaml
from sqlalchemy import select

from dockitchen import jobs, portable
from dockitchen.identity import Requester
from dockitchen.server import cli as serve_cli
from dockitchen.server import drain
from dockitchen.server.busy import DRAINING_QUEUED
from dockitchen.server.models import Job

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

ME = Requester("owner", "Owner", "owner@example.com", "mcp")


def _config(s: dict, tmp_path: Path) -> Path:
    cfg = s["cfg"]
    path = tmp_path / f"{cfg.instance}.yaml"
    path.write_text(yaml.safe_dump({"instance": cfg.instance, "state_dir": str(cfg.state_dir),
                                    "workspace": str(cfg.workspace), "public_url": cfg.public_url}))
    return path


def _run(capsys, *argv: str) -> tuple[int, str, str]:
    code = serve_cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


class FakeWorkers:
    """Claimed jobs start no process: job.json says `running`, locked, and this test holds `.alive` until `finish`.

    The executor commits a claimed row `running` before it launches the worker, so a job's row can say `running`
    before `_spawn` has run: `finish` waits for the fake worker to have started (never a KeyError, and never a `done`
    that `_spawn`'s own job.json write would overwrite). A second `finish` of the same job does nothing."""

    def __init__(self, monkeypatch):
        self.held: dict[str, object] = {}
        self.finished: set[str] = set()
        monkeypatch.setattr(jobs, "_spawn", self._spawn)

    def _spawn(self, root, d, job, env):
        lock = portable.hold_lock(d / jobs.ALIVE)
        jobs._write(d / "job.json", {**job, "pid": os.getpid(), "locked": True})
        self.held[job["id"]] = lock         # last: once a job is here, its job.json says running

    def finish(self, root: Path, job_id: str) -> None:
        if job_id in self.finished:
            return
        _wait(lambda: job_id in self.held, what=f"the fake worker of {job_id} to start")
        d = Path(root) / jobs.DIR / job_id
        jobs._update(d, status="done", code=0, finished_at=jobs._now())
        self.held.pop(job_id).close()
        self.finished.add(job_id)

    def close(self) -> None:
        for fh in self.held.values():
            fh.close()


@pytest.fixture
def fake_workers(monkeypatch):
    fw = FakeWorkers(monkeypatch)
    yield fw
    fw.close()


def _submit(s: dict) -> str:
    req = jobs.JobRequest(tool="status", doc=None, calls=[["status"]], files={}, requester=ME, backend="fake",
                          estimate_calls=0)
    return s["app"].state.executor.submit(req)["job"]


def _status(s: dict, job: str) -> str:
    with s["app"].state.sessionmaker() as db:
        return db.scalar(select(Job.status).where(Job.id == job))


def _wait(cond, timeout: float = 30, what: str = "condition") -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def _draining(s: dict) -> bool:
    return s["app"].state.executor.draining()


def _version(s: dict) -> dict:
    r = httpx.get(s["url"] + "/api/version", timeout=10)
    assert r.status_code == 200, r.text
    return r.json()


def test_drain_waits_for_running(served, fake_workers, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(drain, "POLL_S", 0.1)
    monkeypatch.setattr(drain, "REPORT_S", 0.5)
    s = served()
    root = s["cfg"].workspace
    config = _config(s, tmp_path)
    a = _submit(s)
    _wait(lambda: _status(s, a) == "running", what="job A running")
    box: dict = {}
    t = threading.Thread(target=lambda: box.setdefault("code", serve_cli.main(
        ["drain", "--config", str(config), "--wait", "30"])))
    t.start()
    try:
        _wait(lambda: _draining(s), what="the drain mark")
        b = _submit(s)                           # accepted, never refused
        time.sleep(1.5)                          # several executor ticks
        assert _status(s, b) == "queued"
        assert t.is_alive()                      # A still runs: drain has not returned
        fake_workers.finish(root, a)
        t.join(timeout=30)
        assert not t.is_alive()
    finally:
        if t.is_alive():
            fake_workers.finish(root, a)
            t.join(timeout=30)
    out, err = capsys.readouterr()
    assert box["code"] == 0, err
    assert _status(s, a) == "done"
    assert a in out and "status" in out                     # the progress lines named the running job and its tool
    assert out.rstrip().splitlines()[-1] == "drained default: 0 running, 1 queued"
    time.sleep(1.0)
    assert _status(s, b) == "queued"                         # still not claimed: the mark stays after the drain
    code, out, err = _run(capsys, "drain", "--config", str(config), "--off")
    assert code == 0, err
    assert "default" in out
    _wait(lambda: _status(s, b) == "running", what="job B claimed after --off")
    fake_workers.finish(root, b)
    _wait(lambda: _status(s, b) == "done", what="job B done")


def test_drain_timeout_exits_1_and_keeps_mark(served, fake_workers, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(drain, "POLL_S", 0.1)
    s = served()
    config = _config(s, tmp_path)
    a = _submit(s)
    _wait(lambda: _status(s, a) == "running", what="job A running")
    code, out, err = _run(capsys, "drain", "--config", str(config), "--wait", "1")
    assert code == 1
    assert a in err and "1 still running" in err and "--off" in err
    assert _draining(s)
    code, out, err = _run(capsys, "drain", "--config", str(config), "--wait", "1", "--json")
    assert code == 1
    import json
    res = json.loads(out)
    assert res["instance"] == "default" and res["drained"] is False and res["queued"] == 0
    assert [j["job"] for j in res["running"]] == [a] and res["running"][0]["tool"] == "status"
    fake_workers.finish(s["cfg"].workspace, a)
    _wait(lambda: _status(s, a) == "done", what="job A done")
    code, out, err = _run(capsys, "drain", "--config", str(config), "--json")
    assert code == 0, err
    assert json.loads(out) == {"instance": "default", "drained": True, "running": [], "queued": 0}


def test_drain_off_resumes_claiming(served, tmp_path, capsys):
    from app.http import get, sign_in_raw, Live
    from server.mcp_helpers import VersionedRaw as Raw, token_for
    s = served()
    (tmp_path / "responses-default.json").write_text('["<text>## Intro\\n\\nA new draft.\\n</text>"]')
    config = _config(s, tmp_path)
    code, out, err = _run(capsys, "drain", "--config", str(config))
    assert code == 0, err
    assert out.strip() == "drained default: 0 running, 0 queued"
    raw = Raw(s["url"], token_for(s))
    try:
        raw.initialize()
        started = raw.tool("draft", doc="brief-only", instruction="One.")["structuredContent"]
        assert started["status"] == "queued"
        job = started["job"]
        time.sleep(1.5)
        st = raw.tool("job_status", job=job)["structuredContent"]
        assert st["status"] == "queued" and st["note"] == DRAINING_QUEUED
        cookies, csrf = sign_in_raw(s["port"])
        page = get(Live(s["port"], cookies, csrf, s["cfg"].workspace, None, s), "/api/jobs").json()["jobs"]
        assert [r["detail"] for r in page if r["job"] == job] == [DRAINING_QUEUED]
        code, out, err = _run(capsys, "drain", "--config", str(config), "--off")
        assert code == 0, err
        assert out.strip() == "drain off default: the server claims jobs again"
        assert not _draining(s)
        st = raw.wait(job)
        assert st["status"] == "done" and "note" not in st
    finally:
        raw.close()


def test_start_clears_stale_drain_mark(request, tmp_path, monkeypatch, caplog):
    import shutil

    from dockitchen import server as server_mod

    from .harness import serving
    ws = request.getfixturevalue("_served_ws")
    root = tmp_path / "ws"
    shutil.copytree(ws.root, root, symlinks=True)
    with serving(tmp_path, root, instance="stale") as info:
        drain.set_mark(info["app"].state.executor.engine)
        assert info["app"].state.executor.draining()
        cfg = info["cfg"]
    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setenv("DOCKITCHEN_SERVER", os.environ.get("DOCKITCHEN_SERVER", "1"))
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(tmp_path / "responses.json"))     # serving() wrote it
    with caplog.at_level(logging.INFO, logger="dockitchen.server"):
        prepared = server_mod.prepare(cfg)
    try:
        assert not prepared.executor.draining()
        assert any("drain mark" in r.getMessage() for r in caplog.records)
    finally:
        prepared.close()


def test_version_reports_draining(served, tmp_path, capsys):
    s = served()
    other = served("other")
    config = _config(s, tmp_path)
    assert _version(s)["draining"] is False
    code, _out, err = _run(capsys, "drain", "--config", str(config))
    assert code == 0, err
    assert _version(s)["draining"] is True
    assert _version(other)["draining"] is False         # the mark is per instance (its own database)
    code, _out, err = _run(capsys, "drain", "--config", str(config), "--off")
    assert code == 0, err
    assert _version(s)["draining"] is False


def test_drain_on_stopped_server_is_noop(tmp_path, capsys):
    from dockitchen.server import pg
    state = tmp_path / "state"
    config = tmp_path / "stopped.yaml"
    config.write_text(yaml.safe_dump({"instance": "stopped", "state_dir": str(state),
                                      "public_url": "https://docs.example.com"}))
    before = dict(pg._servers)
    for extra in ((), ("--off",), ("--json",)):
        code, out, err = _run(capsys, "drain", "--config", str(config), *extra)
        assert code == 0, err
        if extra == ("--json",):
            import json
            assert json.loads(out) == {"instance": "stopped", "drained": True, "running": [], "queued": 0,
                                       "stopped": True}
        else:
            assert "not running" in out and "stopped" in out
    assert not state.exists()                       # nothing made, nothing started
    assert dict(pg._servers) == before
    state.mkdir()                                   # a state dir with no server holding it: the same
    code, out, err = _run(capsys, "drain", "--config", str(config))
    assert code == 0 and "not running" in out
    assert dict(pg._servers) == before


def test_version_answers_when_the_database_does_not(served, monkeypatch):
    """`/api/version` is the documented post-upgrade check: a database that does not answer gives `draining: null`,
    never a 500."""
    from dockitchen import __version__
    from sqlalchemy.exc import OperationalError
    s = served()

    def down():
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(s["app"].state.executor, "draining", down)
    assert _version(s) == {"version": __version__, "instance": "default", "draining": None}


def test_drain_exits_nonzero_when_the_mark_is_cleared(served, fake_workers, tmp_path, capsys, monkeypatch):
    """A server restart (or `--off`) while drain waits clears the mark: drain says so and fails, never "drained"."""
    monkeypatch.setattr(drain, "POLL_S", 0.1)
    s = served()
    config = _config(s, tmp_path)
    a = _submit(s)
    _wait(lambda: _status(s, a) == "running", what="job A running")
    box: dict = {}
    t = threading.Thread(target=lambda: box.setdefault("code", serve_cli.main(
        ["drain", "--config", str(config), "--wait", "30"])))
    t.start()
    try:
        _wait(lambda: _draining(s), what="the drain mark")
        drain.clear_mark(s["app"].state.executor.engine)        # what the next server start does
        t.join(timeout=30)
        assert not t.is_alive()
    finally:
        fake_workers.finish(s["cfg"].workspace, a)
        t.join(timeout=30)
    out, err = capsys.readouterr()
    assert box["code"] == 1
    assert "drain mark was cleared" in err and "drained" not in out


def test_drain_from_another_process(served, fake_workers, tmp_path):
    """The real setup: the server's process holds the embedded Postgres; `serve drain` from another process attaches
    to it, waits, and leaves it running for the server."""
    import subprocess
    import sys
    s = served()
    config = _config(s, tmp_path)
    a = _submit(s)
    _wait(lambda: _status(s, a) == "running", what="job A running")
    proc = subprocess.Popen([sys.executable, "-m", "dockitchen", "serve", "drain", "--config", str(config),
                             "--wait", "60", "--json"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        _wait(lambda: _draining(s), timeout=60, what="the drain mark from the other process")
        b = _submit(s)
        time.sleep(1.0)
        assert proc.poll() is None and _status(s, b) == "queued"
        fake_workers.finish(s["cfg"].workspace, a)
        out, err = proc.communicate(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    import json
    assert proc.returncode == 0, err
    assert json.loads(out) == {"instance": "default", "drained": True, "running": [], "queued": 1}
    from dockitchen.server import pg
    assert (s["cfg"].state_dir / "pgdata").resolve() in pg._servers          # the server still holds its Postgres
    assert _version(s)["draining"] is True                                   # ...and it still answers
    proc = subprocess.run([sys.executable, "-m", "dockitchen", "serve", "drain", "--config", str(config), "--off"],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    _wait(lambda: _status(s, b) == "running", what="job B claimed after --off")
    fake_workers.finish(s["cfg"].workspace, b)
    _wait(lambda: _status(s, b) == "done", what="job B done")


def test_drain_json_mark_cleared_is_stdout_only(served, fake_workers, tmp_path, capsys, monkeypatch):
    """`drain --json` on every path puts one JSON object on stdout and nothing on stderr."""
    import json
    monkeypatch.setattr(drain, "POLL_S", 0.1)
    s = served()
    config = _config(s, tmp_path)
    a = _submit(s)
    _wait(lambda: _status(s, a) == "running", what="job A running")
    box: dict = {}
    t = threading.Thread(target=lambda: box.setdefault("code", serve_cli.main(
        ["drain", "--config", str(config), "--wait", "30", "--json"])))
    t.start()
    try:
        _wait(lambda: _draining(s), what="the drain mark")
        drain.clear_mark(s["app"].state.executor.engine)
        t.join(timeout=30)
    finally:
        fake_workers.finish(s["cfg"].workspace, a)
        t.join(timeout=30)
    out, err = capsys.readouterr()
    assert box["code"] == 1 and err == ""
    obj = json.loads(out)
    assert obj["mark_cleared"] is True and obj["drained"] is False


def test_drain_json_with_a_bad_config_writes_only_json_on_stdout(tmp_path):
    import json
    import subprocess
    import sys
    r = subprocess.run([sys.executable, "-m", "dockitchen", "serve", "drain", "--json", "--config",
                        str(tmp_path / "missing.yaml")], capture_output=True, text=True)
    assert r.returncode == 2 and r.stderr == ""
    assert "error" in json.loads(r.stdout)
