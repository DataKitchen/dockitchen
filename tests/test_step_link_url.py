"""Step 2.5, Task 11: while `dockitchen app` runs on the workspace, a step-making command prints one line
`open: <app>/docs/<doc>/steps/<id>` just before its step line (which stays last) and `--json` carries `url`. With no
app running (no app.json, or one naming a process that is gone) the output is the same, byte for byte, as before."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest

from dockitchen.cli import main

SCHEMAS = Path(__file__).resolve().parents[1] / "src" / "dockitchen" / "schemas" / "json"
PORT = 4321


@pytest.fixture
def ws(template_ws, monkeypatch):
    from dockitchen.engine import ids

    def step_id(doc, user=None, now=None):
        nums = [k[1] for k in map(ids.order_key, ids._taken(doc)) if k[0] == 0]
        return f"s{max(nums, default=0) + 1:03d}"
    monkeypatch.setattr(ids, "new_step_id", step_id)
    return template_ws


def app_json(root: Path, pid: int) -> Path:
    d = Path(root) / ".dockitchen" / "app"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "app.json"
    f.write_text(json.dumps({"pid": pid, "port": PORT, "site_port": None, "started_at": "2026-12-13T00:00:00+00:00",
                             "version": "0"}))
    return f


def call(capsys, ws, *args, responses=None):
    ws["responses"].write_text(json.dumps(responses or []))
    capsys.readouterr()
    code = main([str(a) for a in args])
    out = capsys.readouterr()
    return code, out.out, out.err


def new_demo(capsys, ws, *extra):
    return call(capsys, ws, "new", "demo", "--template", "post", "--input", "title=A title", *extra)


def gone_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_open_line_only_when_app_running(capsys, ws):
    """No app.json, or a stale one: the output of `new` and `add` (plain and --json) is the same byte for byte."""
    runs = {}
    for case in ("none", "stale"):
        shutil.rmtree(ws["root"] / "docs" / "demo", ignore_errors=True)
        if case == "stale":
            app_json(ws["root"], gone_pid())
        a = new_demo(capsys, ws)
        b = call(capsys, ws, "add", "demo", "draft", "--body", "Draft it.")
        c = call(capsys, ws, "add", "demo", "revise", "--body", "Shorter.", "--json")
        runs[case] = (a, b, c)
    assert runs["none"] == runs["stale"]
    for code, out, _ in runs["none"][:2]:
        assert code == 0 and "open:" not in out
    assert "url" not in json.loads(runs["none"][2][1])


def test_open_line_before_step_line(capsys, ws):
    app_json(ws["root"], os.getpid())
    code, out, err = new_demo(capsys, ws)
    assert code == 0, out + err
    lines = out.rstrip("\n").splitlines()
    assert lines[-1] == "step seed: docs/demo/recipe"
    assert lines[-2] == f"open: http://127.0.0.1:{PORT}/docs/demo/steps/seed"
    assert sum(ln.startswith("open: ") for ln in lines) == 1
    code, out, _ = call(capsys, ws, "add", "demo", "draft", "--body", "Draft it.")
    lines = out.rstrip("\n").splitlines()
    assert code == 0
    assert lines[-2:] == [f"open: http://127.0.0.1:{PORT}/docs/demo/steps/s001", "step s001: docs/demo/build/s001"]


def test_url_in_json(capsys, ws):
    app_json(ws["root"], os.getpid())
    assert new_demo(capsys, ws)[0] == 0
    code, out, _ = call(capsys, ws, "add", "demo", "draft", "--body", "Draft it.", "--json")
    data = json.loads(out)
    assert code == 0
    assert data["url"] == f"http://127.0.0.1:{PORT}/docs/demo/steps/s001"
    assert data["step"] == "s001" and data["path"] == "docs/demo/build/s001"
    assert data["lines"][-2:] == [f"open: {data['url']}", "step s001: docs/demo/build/s001"]
    jsonschema.validate(data, json.loads((SCHEMAS / "add.json").read_text()))


def test_no_open_line_for_a_deleted_document(capsys, ws):
    app_json(ws["root"], os.getpid())
    assert new_demo(capsys, ws)[0] == 0
    code, out, _ = call(capsys, ws, "delete", "demo", "--yes", "--json")
    data = json.loads(out)
    assert code == 0 and data["deleted"] is True and "url" not in data
    assert not any(ln.startswith("open: ") for ln in data["lines"])


def test_every_step_making_schema_allows_url():
    from dockitchen.engine.stepcmd import STEP_MAKING
    for name in STEP_MAKING:
        s = json.loads((SCHEMAS / f"{name}.json").read_text())
        branches = [s] + s.get("oneOf", [])
        props = [b["properties"] for b in branches if "path" in b.get("properties", {})]
        assert props, name
        for p in props:
            assert p["url"]["type"] == "string", name
        for b in branches:
            assert "url" not in b.get("required", []), name
