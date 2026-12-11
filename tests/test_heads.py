"""Step 2.1, Task 8: the shared `main` in heads.yaml, and each person's `current` in `.state/<user>.yaml`.

Two people work on one document here by switching `$DOCKITCHEN_USER` (chris, gil). Every document is in tmp. The
loops' side of "on main" (improve pins `main`, a loop run off main moves only its person) is in
writer/tests/test_cli_improve.py and test_loops.py, which have the fake reviewers."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from dockitchen import cli as dk
from dockitchen.engine import branches, heads, migrate
from dockitchen.engine.cli import main
from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import get_current, list_steps, set_current
from dockitchen.workspace import FILE

D = "demo"
TEXT = "<text># Title {n}\n\n## Intro\n\nVersion {n} of the text.</text>"


@pytest.fixture
def cli(monkeypatch, tmp_path, capsys):
    """call(*args, user=, responses=): the engine CLI as `user`, with the fake backend answering `responses`."""
    docs = tmp_path / "docs"
    (docs / "personas" / "writers" / "house").mkdir(parents=True)
    (docs / "personas" / "writers" / "house" / "SKILL.md").write_text("house voice\n")
    monkeypatch.setenv("WRITER_DOCS", str(docs))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    responses = tmp_path / "responses.json"

    def call(*args, user="chris", responses_list=None):
        monkeypatch.setenv("DOCKITCHEN_USER", user)
        responses.write_text(json.dumps(responses_list or []))
        monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))
        capsys.readouterr()
        code = main([str(a) for a in args])
        out = capsys.readouterr()
        return code, out.out + out.err
    return call


def as_user(monkeypatch, user):
    monkeypatch.setenv("DOCKITCHEN_USER", user)


def add_and_run(cli, action, n, user="chris", **kw):
    """`add` a step (it becomes current) and run it; returns its id."""
    extra = [f"--{k.replace('_', '-')}={v}" for k, v in kw.items()]
    code, out = cli("add", D, action, "--persona", "writers/house", "--body", f"Write {n}.", *extra, user=user)
    assert code == 0, out
    sid = list_steps(D)[-1].id
    code, out = cli("run", D, sid, "--no-review", "--no-meta", user=user, responses_list=[TEXT.format(n=n)])
    assert code == 0, out
    return sid


@pytest.fixture
def two(cli):
    """`new demo`, then s1 (draft) and s2 (revise) run by chris, both on main."""
    assert cli("new", D)[0] == 0
    s1 = add_and_run(cli, "draft", 1)
    s2 = add_and_run(cli, "revise", 2)
    return s1, s2


def current_md() -> str:
    return doc_paths(D).current_md.read_text()


# -- main and current ---------------------------------------------------------------------------------------------

def test_new_starts_main_at_seed(cli):
    assert cli("new", D)[0] == 0
    assert heads.read(D) == {"main": "seed", "heads": {}}
    assert "current" not in yaml.safe_load(doc_paths(D).state_file.read_text())


def test_two_runs_on_main_move_main_twice(cli, monkeypatch):
    assert cli("new", D)[0] == 0
    s1 = add_and_run(cli, "draft", 1)
    assert heads.read(D)["main"] == s1
    s2 = add_and_run(cli, "revise", 2, user="gil")        # gil has no state of his own: he is on main
    assert heads.read(D)["main"] == s2
    for user in ("chris", "gil"):
        as_user(monkeypatch, user)
        assert get_current(D) == s2 and heads.on_main(D)
        assert "current" not in heads.user_state(D)       # on main, nobody holds a pointer of their own


def test_checkout_moves_only_user(cli, two, monkeypatch):
    s1, s2 = two
    code, out = cli("checkout", D, s1, user="chris")
    assert code == 0 and f"current: {s1}" in out
    assert heads.read(D)["main"] == s2                     # main did not move
    as_user(monkeypatch, "chris")
    assert get_current(D) == s1 and heads.user_state(D)["current"] == s1
    assert "Version 1" in current_md()                     # chris's current.md shows his checkout
    as_user(monkeypatch, "gil")
    assert get_current(D) == s2                            # gil still sees main
    # gil works on main: main moves, chris stays on his checkout
    s3 = add_and_run(cli, "revise", 3, user="gil")
    assert heads.read(D)["main"] == s3
    as_user(monkeypatch, "chris")
    assert get_current(D) == s1
    # chris runs a step after his checkout: only his own current moves
    s4 = add_and_run(cli, "revise", 4, user="chris", after=s1)
    assert get_current(D) == s4 and heads.read(D)["main"] == s3
    # chris checks out main's step: he is on main again and follows it
    assert cli("checkout", D, s3, user="chris")[0] == 0
    assert "current" not in heads.user_state(D) and heads.on_main(D)
    s5 = add_and_run(cli, "revise", 5, user="gil")
    as_user(monkeypatch, "chris")
    assert get_current(D) == s5


def test_no_user_state_means_main(cli, two, monkeypatch):
    s1, s2 = two
    as_user(monkeypatch, "nobody")
    assert not heads.user_path(D).exists()
    assert get_current(D) == heads.main(D) == s2
    set_current(D, s1)                                     # on main: main moves, and nothing is kept for nobody
    assert heads.read(D)["main"] == s1 and not heads.user_path(D).exists()


def test_a_pruned_checkout_falls_back_to_main(cli, two, monkeypatch):
    s1, s2 = two
    s3 = add_and_run(cli, "revise", 3, user="gil", after=s1)       # a side step; gil is on main, so main moves to it
    assert cli("checkout", D, s2, user="chris")[0] == 0
    assert cli("checkout", D, s1, user="gil")[0] == 0               # main stays s3; gil checks out s1
    code, out = cli("prune", D, s3, "--yes", user="gil")
    assert code == 0, out
    assert heads.read(D)["main"] == s1                     # the shared version was cut: it moved up, for everyone
    as_user(monkeypatch, "chris")
    assert get_current(D) == s2                            # chris's own checkout is untouched


def test_off_main_prune_of_main_moves_main_to_the_cut_parent(cli, two, monkeypatch):
    """Fix round 1: chris (off main, on a side step) prunes the branch holding main. main moves to the cut step's
    parent, not to chris's checkout; chris stays where he is."""
    s1, s2 = two
    assert cli("checkout", D, s1, user="chris")[0] == 0
    s3 = add_and_run(cli, "revise", 3, user="chris", after=s1)      # chris's side step; main stays s2
    s4 = add_and_run(cli, "revise", 4, user="gil")                  # gil on main: main moves to s4
    assert heads.read(D)["main"] == s4
    code, out = cli("prune", D, s4, "--yes", user="chris")
    assert code == 0, out
    assert heads.read(D)["main"] == s2                     # the parent of the cut step, not chris's s3
    as_user(monkeypatch, "chris")
    assert get_current(D) == s3
    as_user(monkeypatch, "gil")
    assert get_current(D) == s2


def test_off_main_prune_of_own_branch_moves_only_the_user(cli, two, monkeypatch):
    s1, s2 = two
    assert cli("checkout", D, s1, user="chris")[0] == 0
    s3 = add_and_run(cli, "revise", 3, user="chris", after=s1)
    s4 = add_and_run(cli, "revise", 4, user="chris", after=s3)
    assert get_current(D) == s4 and heads.read(D)["main"] == s2
    code, out = cli("prune", D, s3, "--yes", user="chris")
    assert code == 0, out
    assert heads.read(D)["main"] == s2                     # main untouched
    as_user(monkeypatch, "chris")
    assert get_current(D) == s1 and heads.user_state(D)["current"] == s1     # only chris fell back, to the parent
    as_user(monkeypatch, "gil")
    assert get_current(D) == s2


def test_pick_moves_main(cli, two, monkeypatch):
    s1, s2 = two
    s3 = add_and_run(cli, "revise", 3, after=s1)
    heads.set_heads(D, {"long": {"step": s2, "label": "Long", "trail": [s2]},
                        "short": {"step": s3, "label": "Short", "trail": [s3]}})
    assert cli("checkout", D, s1, user="chris")[0] == 0     # chris looks at something else first
    code, out = cli("checkout", D, "long", user="chris")    # a version name: a pick
    assert code == 0 and "picked: Long" in out
    data = heads.read(D)
    assert data["main"] == s2
    assert data["heads"]["long"]["picked"] is True and data["heads"]["short"]["picked"] is False
    as_user(monkeypatch, "chris")
    assert heads.on_main(D) and "current" not in heads.user_state(D)     # the pick puts chris back on main
    as_user(monkeypatch, "gil")
    assert get_current(D) == s2                            # and everyone else sees it


def test_writing_heads_keeps_main(cli, two):
    s1, s2 = two
    branches._write_heads(D, {"v": {"step": s1, "label": "V", "trail": [s1]}})
    assert heads.read(D)["main"] == s2


def test_current_md_sha_is_per_user(cli, two, monkeypatch):
    s1, s2 = two
    assert cli("checkout", D, s1, user="gil")[0] == 0
    for user in ("chris", "gil"):
        as_user(monkeypatch, user)
        assert heads.user_state(D).get("current_md_sha")
    assert "current_md_sha" not in yaml.safe_load(doc_paths(D).state_file.read_text())


# -- readers: the canvas, the Library card and view show main -------------------------------------------------

def test_canvas_reads_main(cli, two, monkeypatch):
    """Review Focus 5: chris checks out a side version; a canvas built as chris (the laptop) and one built as the
    server's user are the same, and both show `main`."""
    from dockitchen import flow_canvas
    s1, s2 = two
    assert cli("checkout", D, s1, user="chris")[0] == 0
    as_user(monkeypatch, "chris")
    mine = flow_canvas.build(D)
    as_user(monkeypatch, "server")
    theirs = flow_canvas.build(D)
    assert json.dumps(mine) == json.dumps(theirs)
    assert mine["current"] == s2
    path, cfg = flow_canvas.steps_in_order(doc_paths(D).root)
    assert [st["id"] for st in path] == [s1, s2]
    latest = next(n for n in mine["nodes"] if n.get("latest"))
    assert "Version 2" in latest["tabs"][0]["text"]


def test_library_versions_read_heads_yaml(cli, two):
    from dockitchen import library
    s1, s2 = two
    heads.set_heads(D, {"a": {"step": s2, "label": "Alpha"}, "b": {"step": s1, "label": "Beta"}})
    assert library.versions_of(doc_paths(D).root)["heads"] == ["Alpha", "Beta"]


def test_view_marks_main_and_a_checkout(cli, two, monkeypatch, capsys):
    s1, s2 = two
    as_user(monkeypatch, "chris")
    capsys.readouterr()
    assert dk.main(["view", D, "--ascii"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [ln for ln in lines if "* " in ln] == [ln for ln in lines if s2 in ln and "* current" in ln]
    assert cli("checkout", D, s1, user="chris")[0] == 0
    as_user(monkeypatch, "chris")
    assert dk.main(["view", D, "--ascii"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any(s2 in ln and "* main" in ln for ln in lines)
    assert any(s1 in ln and "* current (yours)" in ln for ln in lines)


# -- legacy state files and migrate -------------------------------------------------------------------------------

LEGACY = {"default_model": "m", "current": "s002", "last_step_id": 2, "current_md_sha": "abc123",
          "heads": {"v1": {"step": "s002", "label": "One"}}}


def legacy_doc(root: Path, name: str = "old", state: dict = None) -> Path:
    d = root / name
    (d / "recipe" / "steps").mkdir(parents=True)
    (d / "recipe" / "seed.md").write_text("# Seed\n")
    for sid, after in (("s001", "seed"), ("s002", "s001"), ("s003", "s002")):
        (d / "recipe" / "steps" / f"{sid}-revise.md").write_text(
            f"---\nid: {sid}\nafter: {after}\naction: revise\npersona: writers/house\n---\nRevise.\n")
    (d / "writer.yaml").write_text(yaml.safe_dump(LEGACY if state is None else state, sort_keys=False))
    return d


def test_reads_fall_back_to_the_state_file(tmp_path, monkeypatch):
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))
    legacy_doc(tmp_path)
    assert heads.read("old") == {"main": "s002", "heads": LEGACY["heads"]}
    assert heads.main("old") == "s002" and get_current("old") == "s002"
    legacy_doc(tmp_path, "bare", {"default_model": "m"})
    assert heads.main("bare") == "s003"                    # no current anywhere: the latest step
    assert heads.main(tmp_path / "bare") == "s003"         # a folder works as well as a name


def test_first_heads_write_moves_the_old_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))
    monkeypatch.setenv("DOCKITCHEN_USER", "chris")
    legacy_doc(tmp_path)
    set_current("old", "s003")
    assert heads.read("old") == {"main": "s003", "heads": LEGACY["heads"]}
    state = yaml.safe_load(doc_paths("old").state_file.read_text())
    assert "current" not in state and "heads" not in state and state["default_model"] == "m"


def sh(cwd, *a):
    return subprocess.run(a, cwd=str(cwd), capture_output=True, text=True, check=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    home = Path(os.environ["HOME"])
    (home / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                     "[init]\n\tdefaultBranch = main\n")
    monkeypatch.delenv("GIT_DIR", raising=False)
    monkeypatch.setenv("DOCKITCHEN_USER", "chris")
    r = tmp_path / "repo"
    docs = r / "docs"
    docs.mkdir(parents=True)
    (r / FILE).write_text(yaml.safe_dump({"git": {"sync": "manual"}}))
    legacy_doc(docs)
    legacy_doc(docs, "plain", {"default_model": "m", "current": "s001"})
    sh(r, "git", "init", "-q", "-b", "main")
    sh(r, "git", "add", "-A")
    sh(r, "git", "commit", "-qm", "old format")
    monkeypatch.setenv("WRITER_DOCS", str(docs))
    return docs


def test_migrate_split(repo, capsys):
    head = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
    assert dk.main(["migrate"]) == 0
    out = capsys.readouterr().out
    assert "old: to_state_yaml, add_lock, split_heads_and_user_state" in out
    d = repo / "old"
    assert yaml.safe_load((d / "heads.yaml").read_text()) == {"main": "s002", "heads": LEGACY["heads"]}
    assert yaml.safe_load((d / "state.yaml").read_text()) == {"default_model": "m"}     # last_step_id dropped
    assert heads.user_state(d, "chris") == {"current_md_sha": "abc123"}
    assert yaml.safe_load((repo / "plain" / "heads.yaml").read_text()) == {"main": "s001"}
    assert not (repo / "plain" / ".state").exists()          # nothing to move: no state file of its own
    files = sh(repo, "git", "show", "--name-only", "--format=", "HEAD").stdout.split()
    assert "docs/old/heads.yaml" in files and "docs/old/state.yaml" in files
    assert not [f for f in files if "/.state/" in f]          # a person's state is never committed
    assert sh(repo, "git", "rev-list", "--count", f"{head}..HEAD").stdout.strip() == "1"
    assert get_current("old") == "s002"


def test_split_idempotent(repo, capsys):
    assert dk.main(["migrate"]) == 0
    before = {p: p.read_bytes() for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts}
    head = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
    capsys.readouterr()
    assert dk.main(["migrate"]) == 0
    assert "0 documents changed" in capsys.readouterr().out
    assert {p: p.read_bytes() for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts} == before
    assert sh(repo, "git", "rev-parse", "HEAD").stdout.strip() == head
    assert migrate.split_heads_and_user_state("old") is False


def test_split_keeps_a_heads_yaml_already_written(repo):
    """A 0.0.6 command that ran before migrate wrote heads.yaml: it wins, and the state file only loses the old keys."""
    (repo / "old" / "heads.yaml").write_text("main: s003\n")
    assert migrate.split_heads_and_user_state("old") is True
    assert heads.read("old")["main"] == "s003"
    assert set(yaml.safe_load(doc_paths("old").state_file.read_text())) == {"default_model"}


def test_split_dry_run_writes_nothing(repo, capsys):
    before = {p: p.read_bytes() for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts}
    assert dk.main(["migrate", "--dry-run"]) == 0
    assert "split_heads_and_user_state" in capsys.readouterr().out
    assert {p: p.read_bytes() for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts} == before
