"""`dockitchen check-replay` (0.0.9, Task 6): every recorded step of a document replayed on the `fake` backend with the
outputs it recorded; prompts, documents and input hashes must match. No model key and no `claude` are needed."""
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
import yaml

from engine_helpers import PERSONAS
from fakecli import alive, make_cli

DOC = "acme-profiling"
DRAFT = ("<text># Profile a table in ten minutes\n\n## Intro\n\n"
         "Your partner's CSV arrived at 4pm, and it was broken.\n\n"
         "Point the profiler at the file and read the report.</text>\nChange report: first draft.")
REVIEWS = ["<text>\n1. [high] \"CSV arrived\" never says when it was caught.\n</text>\nOne point.",
           "<text>\n1. [medium] \"broken\" needs the cost to the team.\n</text>",
           "<text>\n1. [low] \"read the report\" could be sharper.\n</text>"]
META = ("## Apply\n\n1. [high] \"CSV arrived\" never says when it was caught.\n\n"
        "## Rejected\n\n2. [low] style only.\n")
APPLY = ("<text># Profile a table in ten minutes\n\n## Intro\n\n"
         "Your partner's CSV arrived at 4pm, and it was broken; the profiler caught it at 4:05.\n\n"
         "Point the profiler at the file and read the report.</text>\nApplied the point.")
PANEL = ["skeptical-data-engineer", "data-leader-buyer", "writing-editor"]


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def recorded(monkeypatch, tmp_path):
    yield from _record(monkeypatch, tmp_path)


@pytest.fixture
def recorded_old(monkeypatch, tmp_path):
    """`recorded` as 0.2.8 made it: its writing steps have no `placeholders:` key, so no image rule in their prompts."""
    from dockitchen.engine import steps
    from dockitchen.engine.prompts import IMAGE_RULE
    monkeypatch.setattr(steps, "PLACEHOLDER_ACTIONS", frozenset(), raising=False)
    for root in _record(monkeypatch, tmp_path):
        for f in (root / "docs" / DOC / "build").glob("*/runs/*/prompt.md"):   # 0.2.8's prompts had no image rule
            f.write_text(f.read_text().replace("\n\n" + IMAGE_RULE, ""))
        _git(root, "commit", "-q", "-am", "as 0.2.8 recorded it", "--allow-empty")
        yield root


def _record(monkeypatch, tmp_path):
    """A git workspace (acme personas) with DOC recorded on the fake backend: a draft, one review round with three
    reviewers, the meta-review and its apply step. All of it is committed. Returns the workspace root."""
    from dockitchen import workspace
    from dockitchen.engine.cli import main
    from dockitchen.engine.steps import list_steps
    (Path(os.environ["HOME"]) / ".gitconfig").write_text(
        "[user]\n\tname = Test Person\n\temail = test@example.com\n[init]\n\tdefaultBranch = main\n")
    root = tmp_path / "ws"
    root.mkdir()
    (root / workspace.FILE).write_text(yaml.safe_dump({"defaults": {
        "voice": "writers/acme-writer",
        "meta_review": {"persona": "judges/meta-reviewer", "model": "claude-opus-5-5"}}}))
    shutil.copytree(PERSONAS, root / "personas")
    (root / "docs").mkdir()
    (root / ".gitignore").write_text(".dockitchen/\ndocs/*/.state/\ndocs/*/current.*\ndocs/*/graph.md\n")
    responses = tmp_path / "responses.json"
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))
    monkeypatch.setenv("DOCKITCHEN_USER", "tester")
    workspace._load.cache_clear()

    def cli(*args, replies=()):
        responses.write_text(json.dumps(list(replies)))
        assert main(list(args)) == 0, args

    cli("new", DOC)
    (root / "docs" / DOC / "recipe" / "seed.md").write_text("Notes: a partner's CSV arrives broken. Profile it.\n")
    cli("add", DOC, "draft", "--body", "Draft it.")
    draft = list_steps(DOC)[-1].id
    cli("run", DOC, draft, "--no-review", replies=[DRAFT])
    cli("add", DOC, "review", "--after", draft, "--reviewers", ",".join(PANEL), "--slug", "review")
    review = [s.id for s in list_steps(DOC) if s.action == "review"][0]
    cli("run", DOC, review, replies=[*REVIEWS, META, APPLY])
    assert [s.action for s in list_steps(DOC)] == ["draft", "review", "apply-review"]
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "record")
    workspace._load.cache_clear()
    yield root
    workspace._load.cache_clear()


def _check(capsys, *args):
    from dockitchen.engine.cli import main
    capsys.readouterr()
    code = main(["check-replay", *args])
    out = capsys.readouterr()
    return code, out.out + out.err


def _review_id(root):
    return next(p.name for p in (root / "docs" / DOC / "build").iterdir()
                if any((r / "reviews").is_dir() for r in (p / "runs").iterdir()))


def test_check_replay_clean_doc_ok(recorded, capsys):
    code, out = _check(capsys)
    assert code == 0, out
    assert f"{DOC}: ok (3 steps, 5 recorded answers)" in out
    assert "1 documents, 0 differ" in out


def test_check_replay_old_document_has_no_prompt_change(recorded_old, capsys):
    """A document recorded before the image rule (no `placeholders:` in its step files) replays with the same prompts
    after the upgrade (2026-12-14)."""
    steps_dir = recorded_old / "docs" / DOC / "recipe" / "steps"
    assert not any("placeholders" in f.read_text() for f in steps_dir.glob("*.md"))
    prompts = list((recorded_old / "docs" / DOC / "build").glob("*/runs/*/prompt.md"))
    assert prompts and not any("placeholder -->" in f.read_text() for f in prompts)
    code, out = _check(capsys, DOC)
    assert code == 0, out
    assert "prompt.md differs" not in out


CODE_DRAFT = DRAFT.replace("Point the profiler", "```bash\none\n\n## two\nthree\n\nfour\n```\n\nPoint the profiler")
CODE_APPLY = ("<text># Profile a table in ten minutes\n\n## Intro\n\nCaught at 4:05.\n\n"
              "```bash\none\n\n## two\nthree\n\nfour\n```\n\nRead the report.</text>\nApplied the point.")


@pytest.mark.parametrize("old", [True, False])
def test_check_replay_a_document_with_a_code_block(monkeypatch, tmp_path, capsys, old):
    """Steps recorded by 0.7.3 (no `whole_code:`) split a code block at its blank lines; their replay still does. A
    new step keeps the block in one piece."""
    import sys

    from dockitchen.engine import steps
    me = sys.modules[__name__]
    monkeypatch.setattr(me, "DRAFT", CODE_DRAFT)
    monkeypatch.setattr(me, "APPLY", CODE_APPLY)
    if old:
        monkeypatch.setattr(steps, "WHOLE_CODE_ACTIONS", frozenset())
    for root in _record(monkeypatch, tmp_path):
        docs = [f.read_text() for f in (root / "docs" / DOC / "build").glob("*/runs/*/document.md")]
        whole = ["```bash\none\n\n## two\nthree\n\nfour\n```" in t for t in docs]
        assert docs and (not any(whole) if old else all(whole))
        code, out = _check(capsys, DOC)
        assert code == 0, out


def test_new_document_records_the_flag_and_the_rule(recorded):
    steps_dir = recorded / "docs" / DOC / "recipe" / "steps"
    flagged = sorted(f.name for f in steps_dir.glob("*.md") if "placeholders: true" in f.read_text())
    assert len(flagged) == 2 and not any("review.md" in n and "apply" not in n for n in flagged), flagged
    assert any("placeholder -->" in f.read_text() for f in (recorded / "docs" / DOC / "build").glob("*/runs/*/prompt.md"))


def test_check_replay_reports_prompt_change(recorded, capsys):
    f = recorded / "personas" / "reviewers" / "writing-editor.md"
    text = f.read_text()
    words = text.split()
    f.write_text(text.replace(words[-1], words[-1] + "x", 1))
    code, out = _check(capsys, DOC)
    assert code == 1, out
    assert f"{_review_id(recorded)} prompt.md differs" in out
    assert f"{DOC}: " in out and "differences" in out
    assert "1 documents, 1 differ" in out


def test_check_replay_ignores_mtimes(recorded, capsys):
    t = time.time() - 86400
    for dirpath, _, files in os.walk(recorded):
        for name in files:
            os.utime(os.path.join(dirpath, name), (t, t))
    code, out = _check(capsys, DOC)
    assert code == 0, out
    assert "ok (" in out


def test_check_replay_never_calls_real_backend(recorded, capsys, monkeypatch, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "claude-was-called"
    make_cli(bin_dir, "claude", f"from pathlib import Path\nPath({str(marker)!r}).touch()\nprint('<text>called</text>')\n")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("WRITER_BACKEND", "claude_cli")
    monkeypatch.delenv("WRITER_FAKE_RESPONSES", raising=False)
    code, out = _check(capsys, DOC)
    assert code == 0, out
    assert "ok (" in out
    assert not marker.exists()


def test_check_replay_out_of_answers_is_a_difference(recorded, capsys, monkeypatch):
    from dockitchen.engine import replaycheck
    monkeypatch.setattr(replaycheck, "TIMEOUT", 120)
    build = recorded / "docs" / DOC / "build" / _review_id(recorded)
    run = build / "runs" / (build / "latest").read_text().strip()
    (run / "reviews" / "writing-editor.md").unlink()
    start = time.monotonic()
    code, out = _check(capsys, DOC)
    assert time.monotonic() - start < 120
    assert code == 1, out
    assert "differences" in out
    assert "ran out of responses" in out


def test_check_replay_brief_only_doc(recorded, capsys, monkeypatch):
    from dockitchen.engine.cli import main
    assert main(["new", "notes-only"]) == 0
    _git(recorded, "add", "-A")
    _git(recorded, "commit", "-q", "-m", "a brief")
    code, out = _check(capsys, "notes-only")
    assert code == 0, out
    assert "notes-only: brief only, nothing to replay" in out


def test_check_replay_leaves_workspace_untouched(recorded, capsys):
    assert _git(recorded, "status", "--porcelain") == ""
    code, out = _check(capsys)
    assert code == 0, out
    assert _git(recorded, "status", "--porcelain") == ""


def test_check_replay_unknown_doc_is_bad_input(recorded, capsys):
    code, out = _check(capsys, "no-such-doc")
    assert code == 2
    assert "no-such-doc" in out


def test_check_replay_json(recorded, capsys):
    code, out = _check(capsys, "--json")
    assert code == 0, out
    data = json.loads(out)
    assert data["differ"] == 0
    assert data["documents"][0] == {"doc": DOC, "status": "ok", "steps": 3, "answers": 5, "problems": []}


def test_recorded_answers_review_format(recorded, monkeypatch):
    """A review step gives one answer per reviewer: its review in <text>, then its notes from notes.md."""
    from dockitchen.engine import replaycheck
    from dockitchen.engine import replay as rp
    from dockitchen.engine.graph import SEED
    from dockitchen.engine.steps import list_steps
    plan = rp.plan_replay(DOC, SEED)
    steps = {s.id: s for s in list_steps(DOC)}
    answers = replaycheck.recorded_answers(recorded / "docs" / DOC, plan.steps, steps)
    assert len(answers) == 5
    assert answers[0].startswith("<text># Profile a table")
    assert answers[1].startswith("<text>\n1. [high]") and answers[1].endswith("One point.")
    assert answers[2] == "<text>\n1. [medium] \"broken\" needs the cost to the team.\n</text>"


def test_trim_runs_by_run_number_for_every_step(tmp_path):
    """Run order is the run number (10 after 9), never names or mtimes; publish and deleted steps are trimmed too."""
    from dockitchen.engine import replaycheck
    build = tmp_path / "doc" / "build"
    for sid, runs, latest in (("s001", ["9-ana-261211000000", "10-ana-261211000001", "11-ana-261211000002"],
                               "10-ana-261211000001"),
                              ("s002", ["001", "002"], "002"),
                              ("s009", ["001"], "001")):
        for r in runs:
            (build / sid / "runs" / r).mkdir(parents=True)
            (build / sid / "runs" / r / "inputs.yaml").write_text("{}\n")
        (build / sid / "latest").write_text(latest)
    (build / "s002" / "runs" / "001" / "inputs.yaml").unlink()     # a run that stopped: kept, never `latest`
    replaycheck.trim_runs(tmp_path / "doc")
    assert sorted(p.name for p in (build / "s001" / "runs").iterdir()) == ["9-ana-261211000000"]
    assert (build / "s001" / "latest").read_text() == "9-ana-261211000000"
    assert [p.name for p in (build / "s002" / "runs").iterdir()] == ["001"]
    assert not (build / "s002" / "latest").exists()
    assert not (build / "s009" / "latest").exists() and not any((build / "s009" / "runs").iterdir())


def _tree(folder):
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def test_check_replay_never_writes_an_outside_state_folder(recorded, capsys, tmp_path):
    """A workspace whose `state:` is an absolute folder outside it: the replay writes neither the Library nor its
    PENDING marker there (nor anything else)."""
    from dockitchen import workspace
    state = tmp_path / "outside-state"
    state.mkdir()
    (state / "flow_canvases.json").write_text(json.dumps({DOC: "https://example.com/canvas"}))
    f = recorded / workspace.FILE
    data = yaml.safe_load(f.read_text())
    data["state"] = str(state)
    f.write_text(yaml.safe_dump(data))
    _git(recorded, "commit", "-q", "-am", "state outside")
    workspace._load.cache_clear()
    before = _tree(state)
    code, out = _check(capsys, DOC)
    assert code == 0, out
    assert _tree(state) == before


def test_check_replay_reports_unused_answers(recorded, capsys, monkeypatch):
    from dockitchen.engine import replaycheck
    real = replaycheck.recorded_answers
    monkeypatch.setattr(replaycheck, "recorded_answers", lambda *a: real(*a) + ["<text>spare</text>"])
    code, out = _check(capsys, DOC)
    assert code == 1, out
    assert "1 recorded answers were not used" in out
    assert "record.sh" not in out


def test_check_replay_hint_only_for_real_differences(recorded, capsys):
    f = recorded / "personas" / "reviewers" / "writing-editor.md"
    f.write_text(f.read_text() + "\nOne more rule.\n")
    code, out = _check(capsys, DOC)
    assert code == 1
    assert "record.sh" in out


def test_image_backend_refused_in_check_replay(monkeypatch):
    """Under check-replay only the `none` image backend runs: any other name is refused (a stop, so a reported
    difference), never a paid call."""
    from dockitchen.backends.images import NoImageBackend, get_image_backend
    monkeypatch.setenv("DOCKITCHEN_CHECK_REPLAY", "1")
    with pytest.raises(NoImageBackend, match="check-replay"):
        get_image_backend("paid-images")
    assert get_image_backend("none") is not None


def test_replay_env_is_fake_only(tmp_path, monkeypatch):
    from dockitchen.engine import replaycheck
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    make_cli(bin_dir, "claude", "")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))
    env = replaycheck._replay_env(tmp_path / "copy", tmp_path / "a.json", "tester")
    assert env["DOCKITCHEN_CHECK_REPLAY"] == "1" and env["WRITER_BACKEND"] == "fake"
    assert "WRITER_DOCS" not in env
    assert shutil.which("claude", path=env["PATH"]) is None


def test_replay_timeout_kills_the_process_group(tmp_path, monkeypatch):
    from dockitchen.engine import replaycheck
    pidfile = tmp_path / "child.pid"
    script = f"import os, subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); open({str(pidfile)!r}, 'w').write(str(p.pid)); time.sleep(60)"
    code, out = replaycheck._run_replay([replaycheck.sys.executable, "-c", script], tmp_path, dict(os.environ), 2)
    assert code is None
    child = int(pidfile.read_text())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if not alive(child):
            break
        time.sleep(0.1)
    else:
        pytest.fail("the replay's child process outlived the timeout")


def test_check_replay_feeds_a_plugin_steps_model_answers_back_in_order(monkeypatch, tmp_path, capsys):
    """I1: a plugin step's `ctx.model` answers are recorded in its run and counted, so check-replay feeds them back in
    order: the plugin gets its own two answers, the revise step after it gets its own."""
    from dockitchen import workspace
    from dockitchen.engine import replay as rp
    from dockitchen.engine.cli import main
    from dockitchen.engine.steps import Step, list_steps, new_step_path, next_step_id, save_step
    (Path(os.environ["HOME"]) / ".gitconfig").write_text(
        "[user]\n\tname = Test Person\n\temail = test@example.com\n[init]\n\tdefaultBranch = main\n")
    root = tmp_path / "ws"
    root.mkdir()
    shutil.copytree(Path(__file__).resolve().parent / "fixtures" / "steps", root / "plugins" / "echo")
    (root / workspace.FILE).write_text(yaml.safe_dump({"defaults": {"voice": "writers/acme-writer"},
                                                      "plugins": {"echo": "plugins/echo/plugin.yaml"}}))
    shutil.copytree(PERSONAS, root / "personas")
    (root / "docs").mkdir()
    (root / ".gitignore").write_text(".dockitchen/\ndocs/*/.state/\ndocs/*/current.*\ndocs/*/graph.md\n__pycache__/\n")
    responses = tmp_path / "responses.json"
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))
    monkeypatch.setenv("DOCKITCHEN_USER", "tester")
    workspace._load.cache_clear()

    def cli(*args, replies=()):
        responses.write_text(json.dumps(list(replies)))
        assert main(list(args)) == 0, args

    cli("new", DOC)
    (root / "docs" / DOC / "recipe" / "seed.md").write_text("Notes: a partner's CSV arrives broken.\n")
    cli("add", DOC, "draft", "--body", "Draft it.")
    draft = list_steps(DOC)[-1].id
    cli("run", DOC, draft, "--no-review", replies=[DRAFT])
    pid = next_step_id(DOC)
    save_step(Step(id=pid, after=draft, action="plugin", plugin="echo", extra={"params": {"mode": "twice"}},
                   path=new_step_path(DOC, pid, "echo")))
    cli("run", DOC, pid, replies=["alpha", "beta"])
    cli("add", DOC, "revise", "--after", pid, "--body", "Tighten it.")
    rev = list_steps(DOC)[-1].id
    cli("run", DOC, rev, replies=[APPLY])
    plugin_step = next(s for s in list_steps(DOC) if s.id == pid)
    assert rp.model_calls(plugin_step) == 2
    assert rp.plan_replay(DOC, "seed").model_calls == 4
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "record")
    workspace._load.cache_clear()
    try:
        code, out = _check(capsys, DOC)
    finally:
        workspace._load.cache_clear()
    assert code == 0, out
    assert f"{DOC}: ok (3 steps, 4 recorded answers)" in out


def test_replay_env_drops_a_windows_claude_wrapper(tmp_path, monkeypatch):
    """On Windows `claude` is usually `claude.cmd` (or .exe): its folder leaves PATH too."""
    from dockitchen import portable
    from dockitchen.engine import replaycheck
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude.cmd").write_text("@echo off\n")
    monkeypatch.setattr(portable, "WINDOWS", True)
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    env = replaycheck._replay_env(tmp_path / "copy", tmp_path / "a.json", "tester")
    assert str(bin_dir) not in env["PATH"].split(os.pathsep)


def _workspace(monkeypatch, tmp_path, plugin_dir=None):
    """An empty git-less workspace (acme personas) with DOC created and a seed; returns (root, cli)."""
    from dockitchen import workspace
    from dockitchen.engine.cli import main
    (Path(os.environ["HOME"]) / ".gitconfig").write_text(
        "[user]\n\tname = Test Person\n\temail = test@example.com\n[init]\n\tdefaultBranch = main\n")
    root = tmp_path / "ws"
    root.mkdir()
    cfg = {"defaults": {"voice": "writers/acme-writer"}}
    if plugin_dir is not None:
        shutil.copytree(plugin_dir, root / "plugins" / "costly")
        cfg["plugins"] = {"costly": "plugins/costly/plugin.yaml"}
    (root / workspace.FILE).write_text(yaml.safe_dump(cfg))
    shutil.copytree(PERSONAS, root / "personas")
    (root / "docs").mkdir()
    (root / ".gitignore").write_text(".dockitchen/\ndocs/*/.state/\ndocs/*/current.*\ndocs/*/graph.md\n__pycache__/\n")
    responses = tmp_path / "responses.json"
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))
    monkeypatch.setenv("DOCKITCHEN_USER", "tester")
    workspace._load.cache_clear()

    def cli(*args, replies=()):
        responses.write_text(json.dumps(list(replies)))
        assert main(list(args)) == 0, args

    cli("new", DOC)
    (root / "docs" / DOC / "recipe" / "seed.md").write_text("Notes: a partner's CSV arrives broken.\n")
    return root, cli


def _commit(root):
    from dockitchen import workspace
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "record")
    workspace._load.cache_clear()


def test_fresh_rerun_of_a_non_reproducible_plugin_step_replays(monkeypatch, tmp_path, capsys):
    """A non-reproducible plugin step is never re-run by check-replay: its latest run, even one made by `run --fresh`
    with another answer, is kept and used; its answer is not queued, so the revise step after it gets its own."""
    from dockitchen.engine.steps import Step, list_steps, new_step_path, next_step_id, save_step
    root, cli = _workspace(monkeypatch, tmp_path, Path(__file__).resolve().parent / "fixtures" / "steps_unrep")
    marker = tmp_path / "marker.txt"
    cli("add", DOC, "draft", "--body", "Draft it.")
    draft = list_steps(DOC)[-1].id
    cli("run", DOC, draft, "--no-review", replies=[DRAFT])
    pid = next_step_id(DOC)
    save_step(Step(id=pid, after=draft, action="plugin", plugin="costly", extra={"params": {"marker": str(marker)}},
                   path=new_step_path(DOC, pid, "costly")))
    cli("run", DOC, pid, replies=["first answer"])
    cli("run", DOC, pid, "--fresh", replies=["second answer"])
    cli("add", DOC, "revise", "--after", pid, "--body", "Tighten it.")
    rev = list_steps(DOC)[-1].id
    cli("run", DOC, rev, replies=[APPLY])
    assert marker.read_text() == "ran\nran\n"
    _commit(root)
    try:
        code, out = _check(capsys, DOC)
    finally:
        from dockitchen import workspace
        workspace._load.cache_clear()
    assert code == 0, out
    assert "were not used" not in out
    assert f"{DOC}: ok (3 steps, 2 recorded answers)" in out
    assert marker.read_text() == "ran\nran\n"


def test_non_reproducible_python_step_is_not_rerun(monkeypatch, tmp_path, capsys):
    """An `--unreproducible` python step runs its code once, when recorded; check-replay leaves its marker alone."""
    from dockitchen import workspace
    root, cli = _workspace(monkeypatch, tmp_path)
    marker = tmp_path / "marker.txt"
    (root / "docs" / DOC / "recipe" / "mark.py").write_text(
        "def run(doc, target, body, ctx):\n"
        f"    open({str(marker)!r}, 'a').write('ran\\n')\n"
        "    return doc\n")
    from dockitchen.engine.steps import list_steps
    cli("add", DOC, "draft", "--body", "Draft it.")
    draft = list_steps(DOC)[-1].id
    cli("run", DOC, draft, "--no-review", replies=[DRAFT])
    cli("add", DOC, "python", "--after", draft, "--run", "mark.py", "--unreproducible")
    cli("run", DOC, list_steps(DOC)[-1].id)
    assert marker.read_text() == "ran\n"
    _commit(root)
    try:
        code, out = _check(capsys, DOC)
    finally:
        workspace._load.cache_clear()
    assert code == 0, out
    assert marker.read_text() == "ran\n"


def test_reproducible_steps_still_rerun(recorded, capsys):
    """An ordinary draft is replayed: it consumes its recorded answer, and the check still counts the answers."""
    code, out = _check(capsys, DOC)
    assert code == 0, out
    assert "recorded answers" in out and "were not used" not in out


def test_is_reproducible_follows_step_and_manifest(monkeypatch, tmp_path):
    from dockitchen import workspace
    from dockitchen.engine import runner
    from dockitchen.engine.steps import Step
    root, _ = _workspace(monkeypatch, tmp_path, Path(__file__).resolve().parent / "fixtures" / "steps_unrep")
    try:
        assert runner.is_reproducible(Step(id="s1", after="s0", action="draft", reproducible=False))
        assert not runner.is_reproducible(Step(id="s1", after="s0", action="python", run="x.py", reproducible=False))
        assert runner.is_reproducible(Step(id="s1", after="s0", action="python", run="x.py"))
        assert not runner.is_reproducible(Step(id="s1", after="s0", action="plugin", plugin="costly"))
    finally:
        workspace._load.cache_clear()


def _plugin_doc(monkeypatch, tmp_path):
    """DOC with draft -> non-reproducible plugin step -> revise, recorded and committed; returns (root, cli, pid)."""
    from dockitchen.engine.steps import Step, list_steps, new_step_path, next_step_id, save_step
    root, cli = _workspace(monkeypatch, tmp_path, Path(__file__).resolve().parent / "fixtures" / "steps_unrep")
    cli("add", DOC, "draft", "--body", "Draft it.")
    draft = list_steps(DOC)[-1].id
    cli("run", DOC, draft, "--no-review", replies=[DRAFT])
    pid = next_step_id(DOC)
    save_step(Step(id=pid, after=draft, action="plugin", plugin="costly",
                   extra={"params": {"marker": str(tmp_path / "marker.txt")}}, path=new_step_path(DOC, pid, "costly")))
    cli("run", DOC, pid, replies=["A new closing paragraph."])
    cli("add", DOC, "revise", "--after", pid, "--body", "Tighten it.")
    cli("run", DOC, list_steps(DOC)[-1].id, replies=[APPLY])
    return root, cli, pid


def _files(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def test_check_replay_puts_a_kept_step_folder_back_byte_for_byte(monkeypatch, tmp_path, capsys):
    """The kept step's whole folder comes back in the copy: every recorded file (an extra file too) with the same
    bytes, no run nested in another, and the replayed step's document has the recorded ids."""
    from dockitchen import workspace
    from dockitchen.engine import replaycheck
    from dockitchen.engine.document import Document
    root, cli, pid = _plugin_doc(monkeypatch, tmp_path)
    step_dir = root / "docs" / DOC / "build" / pid
    (step_dir / "notes.txt").write_text("kept with the step\n")
    _commit(root)
    recorded = _files(step_dir)
    latest = (step_dir / "latest").read_text().strip()
    recorded_ids = Document.parse((step_dir / "runs" / latest / "document.md").read_text()).ids()
    seen = {}
    real_compare = replaycheck._compare

    def spy(rec, rep, roots):
        copy_dir = Path(roots[0]) / "docs" / DOC / "build" / pid
        seen["files"] = _files(copy_dir)
        seen["runs"] = sorted(p.name for p in (copy_dir / "runs").iterdir())
        seen["ids"] = Document.parse(rep[pid]["document.md"]).ids()
        return real_compare(rec, rep, roots)

    monkeypatch.setattr(replaycheck, "_compare", spy)
    try:
        code, out = _check(capsys, DOC)
    finally:
        workspace._load.cache_clear()
    assert code == 0, out
    for rel, data in recorded.items():
        if rel != "latest":
            assert seen["files"].get(rel) == data, rel
    assert seen["ids"] == recorded_ids
    assert all(not (n in rel.split("/")[2:]) for rel in seen["files"] for n in seen["runs"] if rel.startswith("runs/"))
    assert len(seen["runs"]) == len([p for p in (step_dir / "runs").iterdir()]) + 1     # the recorded runs + the reuse


def test_check_replay_env_vars_alone_never_touch_a_real_document(monkeypatch, tmp_path):
    """DOCKITCHEN_CHECK_REPLAY=1 and DOCKITCHEN_CHECK_REPLAY_KEPT leaking into an ordinary run move nothing: the
    workspace is not a check-replay copy."""
    root, cli, pid = _plugin_doc(monkeypatch, tmp_path)
    stash = tmp_path / "kept"
    fake = stash / pid / "runs" / "99-intruder-261212000000"
    fake.mkdir(parents=True)
    (fake / "document.md").write_text("# not this document\n")
    (stash / pid / "latest").write_text(fake.name)
    before = _files(stash)
    monkeypatch.setenv("DOCKITCHEN_CHECK_REPLAY", "1")
    monkeypatch.setenv("DOCKITCHEN_CHECK_REPLAY_KEPT", str(stash))
    cli("run", DOC, pid, replies=["Another answer."])
    step_dir = root / "docs" / DOC / "build" / pid
    assert not (step_dir / "runs" / fake.name).exists()
    assert (step_dir / "latest").read_text().strip() != fake.name
    assert _files(stash) == before
