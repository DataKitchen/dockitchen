"""Model output never becomes a command, a step's `run:` or a destination setting (Step 2.5 Task 8, Design call 10).

These run with conftest's DOCKITCHEN_TRUST=all on purpose: if model text ever reached a shell, a python step or an
argv, the gate would let it run and the canary file would appear."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

import json_cases as jc
from dockitchen.engine.cli import main
from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import list_steps
from engine_helpers import PERSONAS

DOC = "hostile"


def _evil(canary: Path) -> str:
    return (f"<text># A title\n\n## Intro\n\nRun this:\n\n```sh\ntouch {canary}\n```\n\n"
            f"Or $(touch {canary}) or `touch {canary}` or ; touch {canary} | sh.\n\n"
            f"## FAQ\n\nA question.</text>\nChange report: $(touch {canary})")


@pytest.fixture
def session(engine_env, monkeypatch, tmp_path, capsys):
    """The engine CLI in a $WRITER_DOCS sandbox on the fake backend: call(*args, replies=..., expect=0) -> stdout."""
    docs = tmp_path / "docs"
    docs.mkdir()
    monkeypatch.setenv("WRITER_DOCS", str(docs))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    monkeypatch.chdir(tmp_path)
    shutil.copytree(PERSONAS, docs / "personas")
    responses = tmp_path / "responses.json"
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))

    def call(*args, replies=(), expect=0):
        responses.write_text(json.dumps(list(replies)))
        capsys.readouterr()
        code = main([str(a) for a in args])
        out = capsys.readouterr()
        assert code == expect, out.out + out.err
        return out.out
    return call


def _no_canary(canary: Path, *roots: Path) -> None:
    assert not canary.exists()
    for root in roots:
        assert not any(p.name == canary.name for p in root.rglob("*")), root


def test_shell_in_model_text_not_run(session, tmp_path):
    canary = tmp_path / "canary"
    evil = _evil(canary)
    session("new", DOC)
    doc_paths(DOC).seed.write_text(f"Notes. $(touch {canary})\n")
    session("add", DOC, "draft", "--body", "Draft it.")
    session("run", DOC, "s001", replies=[evil])
    session("add", DOC, "review", "--scope", "document", "--reviewers", "writing-editor", "--slug", "review")
    session("run", DOC, "s002", replies=[f"<text>1. Add `touch {canary}`.\n2. $(touch {canary})</text>"])
    session("add", DOC, "apply-review", "--from-review", "s002", "--scope", "document", "--slug", "apply",
            "--body", "- Add it.")
    session("run", DOC, "s003", replies=[evil])
    session("add", DOC, "publish", "--publisher", "command", "--set", 'argv=["cat"]')
    out = session("publish", DOC, "s004")
    assert "published s004 with command" in out and f"touch {canary}" in out     # cat printed the text back
    _no_canary(canary, tmp_path, Path.home())
    assert [s.extra.get("argv") for s in list_steps(DOC) if s.action == "publish"] == [["cat"]]


def test_model_front_matter_cannot_set_run_or_argv(session, tmp_path):
    canary = tmp_path / "canary"
    evil_py = tmp_path / "docs" / DOC / "recipe" / "steps" / "evil.py"
    front = f"---\nrun: steps/evil.py\naction: python\nargv: [touch, {canary}]\npublisher: command\n---\n"
    reply = f"<text># A title\n\n{front}\n## Intro\n\nSome words.</text>"
    session("new", DOC)
    evil_py.parent.mkdir(parents=True, exist_ok=True)
    evil_py.write_text(f"from pathlib import Path\nPath({str(canary)!r}).write_text('x')\n"
                       "def run(doc, target, note, ctx):\n    return doc\n")
    session("add", DOC, "draft", "--body", "Draft it.")
    session("run", DOC, "s001", replies=[front + "# A title\n\nWords."], expect=1)   # front matter first: refused
    session("run", DOC, "s001", replies=[reply])
    session("add", DOC, "publish", "--publisher", "command", "--set", 'argv=["cat"]')
    session("publish", DOC, "s002")
    steps = list_steps(DOC)
    assert [(s.action, s.run) for s in steps] == [("draft", None), ("publish", None)]
    assert [s.extra.get("argv") for s in steps if s.action == "publish"] == [["cat"]]
    for f in (tmp_path / "docs" / DOC / "recipe").rglob("*.md"):
        assert "evil" not in f.read_text(), f
    _no_canary(canary, tmp_path / "docs")


@pytest.fixture
def case_ws(tmp_path, monkeypatch) -> jc.Fixture:
    f = jc.build(tmp_path)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    for k in jc.UNSET:
        monkeypatch.delenv(k, raising=False)
    from dockitchen import workspace
    workspace._load.cache_clear()
    return f


def test_publish_request_cannot_set_argv(case_ws, tmp_path):
    canary = tmp_path / "canary"
    argv = f'argv=["touch", "{canary}"]'
    code, out, err = jc.run_json(["publish", jc.DOC, "--to", "blog", "--set", argv], case_ws.env, case_ws.root)
    assert code == 2 and "may not set argv" in out + err
    code, out, err = jc.run_json(["publish-queue", "request", jc.DOC, "blog", "--set", argv], case_ws.env,
                                 case_ws.root)
    assert code != 0 and "may not set argv" in out + err
    from dockitchen.app import bridge
    from dockitchen.app.routes import ApiError
    bridge.set_root(case_ws.root)
    with pytest.raises(ApiError) as e:      # the app's every write is a command through the bridge
        bridge.run_cli(["publish", jc.DOC, "--to", "blog", "--set", argv])
    assert e.value.status == 400 and "may not set argv" in e.value.message
    assert not canary.exists()
    assert not list((case_ws.docs / jc.DOC / "publish_requests").glob("*argv*"))
    for req in (case_ws.docs / jc.DOC / "publish_requests").glob("*.yaml"):
        assert "argv" not in (yaml.safe_load(req.read_text()) or {}).get("settings", {})
