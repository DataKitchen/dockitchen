"""The app's bridge (Step 2.5, Design calls 4 and 5): writes are CLI commands in child processes with free text in
files or on stdin; reads run in this process under one lock with fresh caches and write nothing."""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone

import pytest
import yaml

import json_cases as jc
from dockitchen import portable
from dockitchen.app import bridge
from dockitchen.app.routes import ApiError

TRICKY = 'Line one\n"double" \'single\' $(touch x) `touch y` ; rm -rf z\n--yes {step}\nend'


@pytest.fixture
def f(tmp_path, monkeypatch) -> jc.Fixture:
    fx = jc.build(tmp_path)
    for k, v in fx.env.items():
        monkeypatch.setenv(k, v)
    for k in jc.UNSET:
        monkeypatch.delenv(k, raising=False)
    from dockitchen import workspace
    workspace._load.cache_clear()
    bridge.set_root(fx.root)
    return fx


def test_run_cli_free_text_via_stdin(f, monkeypatch):
    seen = []
    real = portable.popen_group

    def spy(argv, **kw):
        seen.append(list(argv))
        return real(argv, **kw)
    monkeypatch.setattr(portable, "popen_group", spy)
    obj = bridge.run_cli(["comment", "add", jc.DOC, "--body-file={file:body.md}", "--target=p1",
                          "--quote=Some words. $(touch q)"], {"body.md": TRICKY})
    assert seen == [portable.dockitchen_cmd(module="dockitchen.mcp_tools", fn="_stdin_main")]  # nothing of the text on a command line
    cid = obj["comment"]["id"]
    listed = bridge.run_cli(["comment", "list", jc.DOC, "--all"])
    body = next(c for c in listed["comments"] if c["id"] == cid)["body"]
    assert body == TRICKY
    for name in ("x", "y", "z", "q"):
        assert not (f.root / name).exists() and not (f.root.parent / name).exists()
    assert not any((f.root / ".dockitchen" / "mcp").glob("*/*"))      # the text's file is gone again


def test_run_cli_errors(f):
    with pytest.raises(ApiError) as e:
        bridge.run_cli(["status", "no-such-doc"])
    assert e.value.status == 400 and e.value.message
    obj = bridge.run_cli(["status", "no-such-doc"], raise_on_error=False)
    assert obj["code"] == 2 and obj["error"]
    with pytest.raises(ApiError) as e:
        bridge.run_cli(["comment", "add", jc.DOC, "--body-file={file:missing.md}"], {"body.md": "x"})
    assert e.value.status == 500
    with pytest.raises(ApiError):
        bridge.run_cli(["status", "{step}"])


def _running_job(f, doc: str) -> str:
    job = "j20261213-101500-abcdef"
    d = f.root / ".dockitchen" / "jobs" / job
    d.mkdir(parents=True)
    (d / "job.json").write_text(json.dumps({
        "id": job, "tool": "draft", "doc": doc, "calls": [["status", doc]], "status": "running",
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}))     # within the start grace
    return job


def test_start_job_conflict_409_names_job(f):
    job = _running_job(f, jc.DOC)
    with pytest.raises(ApiError) as e:
        bridge.start_job("review", jc.DOC, [["status", jc.DOC]])
    assert e.value.status == 409
    assert e.value.json() == {"error": f"job {job} is still running on {jc.DOC}", "job": job}


def test_start_job_runs_and_keeps_text_out_of_calls(f):
    started = bridge.start_job("comment", jc.DOC, [["comment", "add", jc.DOC, "--body-file={file:body.md}"]],
                               {"body.md": TRICKY}, estimate_calls=0)
    assert started["status"] == "running" and started["estimate_calls"] == 0
    d = f.root / ".dockitchen" / "jobs" / started["job"]
    assert TRICKY not in (d / "job.json").read_text()
    from dockitchen import jobs
    import time
    for _ in range(300):
        if jobs.status(started["job"], f.root)["status"] != "running":
            break
        time.sleep(0.1)
    assert jobs.status(started["job"], f.root)["status"] == "done"
    with pytest.raises(ApiError) as e:
        bridge.start_job("draft", jc.DOC, [["add", jc.DOC, "draft", "--body=two\nlines"]])
    assert e.value.status == 500
    with pytest.raises(ApiError) as e:
        bridge.start_job("draft", "-x", [["status", "x"]])
    assert e.value.status == 400


def test_start_job_names_only_files_it_was_given():
    for call in (["comment", "add", jc.DOC, "--body-file={file:missing.md}"], ["comment", "{step}"]):
        with pytest.raises(ApiError) as e:
            bridge.start_job("comment", jc.DOC, [call], {"body.md": "text"})
        assert e.value.status == 400
    with pytest.raises(ApiError) as e:  # {step} in a later call is fine, a missing file there is not
        bridge.start_job("draft", jc.DOC, [["add", jc.DOC], ["run", jc.DOC, "--x={file:nope}"]])
    assert e.value.status == 400


def test_start_job_allows_step_after_the_first_call(f):
    started = bridge.start_job("draft", jc.DOC, [["status", jc.DOC], ["status", jc.DOC, "{step}"]])
    assert started["job"]


def test_check():
    assert bridge.check("doc", "alpha") == "alpha"
    for kind, value in (("doc", "--yes"), ("doc", "a\n"), ("step", "s1; rm"), ("job", "j1"), ("doc", None),
                        ("path", "../x"), ("path", "/etc/passwd"), ("comment", "c1")):
        with pytest.raises(ApiError) as e:
            bridge.check(kind, value)
        assert e.value.status == 400 and e.value.message == f"{kind} is not valid"


def test_reads_clears_caches(f):
    from dockitchen import workspace
    from dockitchen.engine import templates_lib as tl
    with bridge.reads():
        assert workspace.settings().reviewer_labels == {}
        assert "fresh" not in tl.list_templates()
    t = f.root / "org" / "templates" / "fresh"
    t.mkdir()
    (t / "template.yaml").write_text(yaml.safe_dump({"name": "fresh", "label": "Fresh", "version": 1,
                                                     "voice": "writers/house", "brief": "brief.md"}))
    (t / "brief.md").write_text("A brief.\n")
    ws_file = f.root / "dockitchen.workspace.yaml"
    data = yaml.safe_load(ws_file.read_text())
    ws_file.write_text(yaml.safe_dump({**data, "reviewer_labels": {"editor": "ed"}}))
    assert workspace.settings().reviewer_labels == {}         # cached outside reads()
    with bridge.reads():
        assert workspace.settings().reviewer_labels == {"editor": "ed"}
        assert "fresh" in tl.list_templates()


def _snapshot(root):
    return {p.relative_to(root).as_posix(): (p.stat().st_mtime_ns, p.stat().st_size) if p.is_file() else None
            for p in root.rglob("*") if p.relative_to(root).parts[0] not in (".dockitchen", ".git")}


def test_reads_write_nothing(f):
    from dockitchen import flow_canvas
    from dockitchen.app import docstate
    from dockitchen.app.api import core
    from dockitchen.engine import templates_lib as tl
    git = lambda: subprocess.run(["git", "status", "--porcelain"], cwd=f.root, capture_output=True,  # noqa: E731
                                 text=True, env={**os.environ, **f.env}).stdout
    before, status = _snapshot(f.root), git()
    index = (f.root / ".git" / "index").stat().st_mtime_ns
    with bridge.reads():
        flow_canvas.build(jc.DOC)
        docstate.state(jc.DOC)
        tl.list_templates()
        core.git_state(f.root)
    assert _snapshot(f.root) == before
    assert (f.root / ".git" / "index").stat().st_mtime_ns == index     # before this test's own git status
    assert git() == status
