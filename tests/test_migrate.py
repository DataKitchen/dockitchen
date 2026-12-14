"""Step 2.1, Task 6: `dockitchen migrate`, `state.yaml` (was `writer.yaml`) and `recipe/lock.yaml`.

Every document here is a fixture in tmp; every remote is a bare repo in tmp. The real `writing/` tree is never
touched (Task 10 rehearses that, Task 16 runs it)."""
from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from dockitchen import __version__, cli
from dockitchen.engine import config, lockfile, migrate, steps
from dockitchen.engine.config import doc_paths
from dockitchen.workspace import FILE

OLD_STATE = "default_model: m\ncurrent: s002\n"      # a hand-written writer.yaml: its bytes must survive the rename


def sh(cwd, *a, check=True):
    return subprocess.run(a, cwd=str(cwd), capture_output=True, text=True, check=check)


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    home = Path(os.environ["HOME"])
    (home / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                     "[init]\n\tdefaultBranch = main\n")
    monkeypatch.delenv("DOCKITCHEN_REQUESTED_BY", raising=False)
    monkeypatch.delenv("GIT_DIR", raising=False)


def run(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def content(root: Path) -> None:
    """Personas and a destination the fixture documents use."""
    (root / "personas" / "writers" / "house").mkdir(parents=True)
    (root / "personas" / "writers" / "house" / "SKILL.md").write_text("house voice\n")
    (root / "personas" / "reviewers").mkdir(parents=True)
    (root / "personas" / "reviewers" / "editor.md").write_text("an editor\n")
    (root / "personas" / "reviewers" / "skeptic.md").write_text("a skeptic\n")
    (root / "destinations").mkdir()
    (root / "destinations" / "blog.yaml").write_bytes(b"name: blog\nkind: blog\n")


def step_file(doc_root: Path, text: str, name: str) -> None:
    (doc_root / "recipe" / "steps" / name).write_text(text)


def make_doc(root: Path, name: str, state: str | None = "writer", template: bool = True) -> Path:
    """A document as 0.0.5 left it: seed, two steps (s001 draft by writers/house, s002 review by editor), a run, a
    template snapshot adopted after `seed`, and `recipe/locks.yaml` (the must-keep facts)."""
    d = root / name
    (d / "recipe" / "steps").mkdir(parents=True)
    (d / "recipe" / "code").mkdir()
    (d / "recipe" / "seed.md").write_text("# Seed\n")
    step_file(d, "---\nid: s001\nafter: seed\naction: draft\npersona: writers/house\n---\nDraft it.\n", "s001-draft.md")
    step_file(d, "---\nid: s002\nafter: s001\naction: review\nreviewers:\n- editor\n---\n", "s002-review.md")
    (d / "recipe" / "locks.yaml").write_text("facts:\n- claim: 42 tests\n")
    run_dir = d / "build" / "s001" / "runs" / "001"
    run_dir.mkdir(parents=True)
    (run_dir / "document.md").write_text("# Draft\n")
    if template:
        t = d / "recipe" / "template"
        (t / "files" / "parts").mkdir(parents=True)
        (t / "files" / "parts" / "brief.md").write_text("brief\n")
        (t / "source.yaml").write_text(yaml.safe_dump({"template": "blog", "version": 4, "adopted_after": "seed",
                                                       "legacy": False}))
        (t / "template.yaml").write_text(yaml.safe_dump({"name": "blog", "version": 4, "voice": "writers/house",
                                                         "review": {"panel": ["skeptic"]}}))
        (t / "destinations.yaml").write_text(yaml.safe_dump([{"name": "blog"}]))
    if state == "writer":
        (d / "writer.yaml").write_text(OLD_STATE)
    elif state == "state":
        (d / "state.yaml").write_text(OLD_STATE)
    elif state == "both":
        (d / "writer.yaml").write_text(OLD_STATE)
        (d / "state.yaml").write_text("current: s001\n")
    return d


@pytest.fixture
def docs(tmp_path, monkeypatch):
    """A git repo with a workspace file (sync manual) whose `docs/` holds two old-format documents."""
    repo = tmp_path / "repo"
    root = repo / "docs"
    root.mkdir(parents=True)
    (repo / FILE).write_text(yaml.safe_dump({"git": {"sync": "manual"}}))
    content(root)
    make_doc(root, "alpha")
    make_doc(root, "beta", template=False)
    sh(repo, "git", "init", "-q", "-b", "main")
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-qm", "old format")
    monkeypatch.setenv("WRITER_DOCS", str(root))
    return root


def tree_bytes(root: Path, parts=("recipe", "build")) -> dict:
    """{path: sha256} of every file under each document's recipe/ and build/ (lock.yaml left out)."""
    out = {}
    for d in sorted(p for p in root.iterdir() if (p / "recipe").is_dir()):
        for part in parts:
            for f in sorted((d / part).rglob("*")):
                if f.is_file() and f.name != "lock.yaml":
                    out[str(f.relative_to(root))] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


# -- migrate ----------------------------------------------------------------------------------------------------------

def test_migrate_renames_and_locks(docs, capsys):
    before = tree_bytes(docs)
    head = sh(docs, "git", "rev-parse", "HEAD").stdout.strip()
    code, out, err = run(capsys, "migrate")
    assert code == 0, out + err
    assert "2 documents changed" in out
    for name in ("alpha", "beta"):
        d = docs / name
        assert not (d / "writer.yaml").exists()
        assert (d / "state.yaml").read_text() == "default_model: m\n"     # renamed; `current` split out (Task 8)
        assert (d / "heads.yaml").read_text() == "main: s002\n"
        lock = yaml.safe_load((d / "recipe" / "lock.yaml").read_text())
        assert lock["lock"] == 1 and lock["saved_with"] == f"dockitchen {__version__}"
    assert tree_bytes(docs) == before                               # recipe/ and build/ untouched but for lock.yaml
    assert (docs / "alpha" / "recipe" / "locks.yaml").read_text() == "facts:\n- claim: 42 tests\n"
    # one commit, the fixed message, exactly the migration's files (writer.yaml -> state.yaml, minus the keys
    # heads.yaml took: Task 8)
    assert sh(docs, "git", "rev-list", "--count", f"{head}..HEAD").stdout.strip() == "1"
    assert sh(docs, "git", "log", "-1", "--format=%s").stdout.strip() == migrate.MESSAGE
    changed = sh(docs, "git", "show", "--name-status", "--no-renames", "--format=", "HEAD").stdout.split("\n")
    rows = sorted(tuple(r.split("\t")) for r in changed if r)
    assert rows == sorted([(op, f"docs/{d}/{f}") for d in ("alpha", "beta")
                           for op, f in (("A", "recipe/lock.yaml"), ("A", "heads.yaml"), ("A", "state.yaml"),
                                         ("D", "writer.yaml"))])
    assert sh(docs, "git", "status", "--porcelain").stdout == ""


def test_idempotent(docs, capsys):
    assert run(capsys, "migrate")[0] == 0
    head = sh(docs, "git", "rev-parse", "HEAD").stdout.strip()
    before = tree_bytes(docs, parts=("recipe", "build")) | {
        str(p): p.read_bytes() for p in docs.glob("*/recipe/lock.yaml")} | {
        str(p): p.read_bytes() for p in docs.glob("*/state.yaml")}
    code, out, _ = run(capsys, "migrate")
    assert code == 0
    assert "0 documents changed" in out
    assert sh(docs, "git", "rev-parse", "HEAD").stdout.strip() == head      # no second commit
    after = tree_bytes(docs, parts=("recipe", "build")) | {
        str(p): p.read_bytes() for p in docs.glob("*/recipe/lock.yaml")} | {
        str(p): p.read_bytes() for p in docs.glob("*/state.yaml")}
    assert after == before


def test_both_files_refused_others_continue(docs, capsys):
    make_doc(docs, "gamma", state="both")
    code, out, _ = run(capsys, "migrate", "--no-commit")
    assert code == 2                                                 # a document needs the user's hand
    assert "gamma" in out and "writer.yaml" in out and "state.yaml" in out
    assert "2 documents changed" in out
    assert (docs / "gamma" / "writer.yaml").read_text() == OLD_STATE      # left exactly as it was
    assert (docs / "gamma" / "state.yaml").read_text() == "current: s001\n"
    assert not (docs / "gamma" / "recipe" / "lock.yaml").exists()
    assert (docs / "alpha" / "state.yaml").exists() and (docs / "beta" / "state.yaml").exists()


def test_doc_with_no_state_file_gets_an_empty_state_yaml(docs, capsys):
    make_doc(docs, "delta", state=None)
    assert run(capsys, "migrate", "delta", "--no-commit")[0] == 0
    assert (docs / "delta" / "state.yaml").read_text() == ""
    assert run(capsys, "status", "delta")[0] == 0                    # _require_doc now finds it


def test_named_docs_only(docs, capsys):
    code, out, _ = run(capsys, "migrate", "beta")
    assert code == 0 and "1 documents changed" in out
    assert (docs / "alpha" / "writer.yaml").exists() and (docs / "beta" / "state.yaml").exists()


def test_unknown_doc_is_one_line_exit_2(docs, capsys):
    code, out, err = run(capsys, "migrate", "nope")
    assert code == 2 and "nope" in out and "Traceback" not in out + err
    assert (docs / "alpha" / "writer.yaml").exists()


def test_dry_run_changes_nothing(docs, capsys):
    before = {str(p): p.read_bytes() for p in docs.rglob("*") if p.is_file() and ".git" not in p.parts}
    head = sh(docs, "git", "rev-parse", "HEAD").stdout.strip()
    code, out, _ = run(capsys, "migrate", "--dry-run")
    assert code == 0
    assert "alpha: to_state_yaml, add_lock" in out and "beta: to_state_yaml, add_lock" in out
    assert "2 documents would change" in out
    after = {str(p): p.read_bytes() for p in docs.rglob("*") if p.is_file() and ".git" not in p.parts}
    assert after == before
    assert sh(docs, "git", "rev-parse", "HEAD").stdout.strip() == head


def test_message_option_carries_a_trailer(docs, capsys):
    msg = migrate.MESSAGE + "\n\nClaude-Session: https://example.invalid/s"
    assert run(capsys, "migrate", "--message", msg)[0] == 0
    assert sh(docs, "git", "log", "-1", "--format=%B").stdout.strip() == msg


def test_no_commit_leaves_the_commit_to_the_caller(docs, capsys):
    head = sh(docs, "git", "rev-parse", "HEAD").stdout.strip()
    assert run(capsys, "migrate", "--no-commit")[0] == 0
    assert sh(docs, "git", "rev-parse", "HEAD").stdout.strip() == head
    assert (docs / "alpha" / "state.yaml").exists()


def test_migrate_never_pushes(tmp_path, monkeypatch, capsys):
    """sync: auto with an upstream: migrate commits, and the remote is unchanged."""
    bare = tmp_path / "remote.git"
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(bare))
    work = tmp_path / "work"
    root = work / "docs"
    root.mkdir(parents=True)
    (work / FILE).write_text(yaml.safe_dump({"git": {"sync": "auto"}}))
    content(root)
    make_doc(root, "alpha")
    sh(work, "git", "init", "-q", "-b", "main")
    sh(work, "git", "add", "-A")
    sh(work, "git", "commit", "-qm", "old format")
    sh(work, "git", "remote", "add", "origin", str(bare))
    sh(work, "git", "push", "-q", "-u", "origin", "main")
    remote_head = sh(bare, "git", "rev-parse", "main").stdout.strip()
    monkeypatch.setenv("WRITER_DOCS", str(root))
    code, out, err = run(capsys, "migrate")
    assert code == 0, out + err
    assert sh(work, "git", "log", "-1", "--format=%s").stdout.strip() == migrate.MESSAGE
    assert sh(bare, "git", "rev-parse", "main").stdout.strip() == remote_head
    assert sh(work, "git", "rev-list", "--count", "@{u}..HEAD").stdout.strip() == "1"


def test_steps_in_order():
    assert [s.__name__ for s in migrate.STEPS[:2]] == ["to_state_yaml", "add_lock"]


# -- reading and writing the state file -------------------------------------------------------------------------------

def test_reads_fall_back_to_writer_yaml(docs, capsys):
    p = doc_paths("alpha")
    assert p.state_file == docs / "alpha" / "writer.yaml"
    assert steps.get_current("alpha") == "s002"                      # read from writer.yaml
    assert config.is_doc(docs / "alpha")
    assert not config.is_doc(docs / "personas")
    steps.set_current("alpha", "s001")                               # the first write moves it to state.yaml
    assert not (docs / "alpha" / "writer.yaml").exists()
    state = yaml.safe_load((docs / "alpha" / "state.yaml").read_text())
    assert state == {"default_model": "m"}                           # Task 8: `current` moved to heads.yaml
    assert yaml.safe_load((docs / "alpha" / "heads.yaml").read_text()) == {"main": "s001"}
    assert doc_paths("alpha").state_file == docs / "alpha" / "state.yaml"


def test_state_file_for(tmp_path):
    assert config.state_file_for(tmp_path) == tmp_path / "state.yaml"          # neither: the new name
    (tmp_path / "writer.yaml").write_text("")
    assert config.state_file_for(tmp_path) == tmp_path / "writer.yaml"
    (tmp_path / "state.yaml").write_text("")
    assert config.state_file_for(tmp_path) == tmp_path / "state.yaml"          # both: state.yaml wins


def test_saving_a_step_writes_no_state_file(docs):
    """Step 2.1: `last_step_id` is no longer written (time ids never repeat), so saving a step leaves the state file
    alone: an unmigrated document keeps its writer.yaml byte for byte."""
    from dockitchen.engine.steps import Step, new_step_path, save_step
    before = (docs / "alpha" / "writer.yaml").read_text()
    save_step(Step(id="s007", after="s002", action="revise", body="x", path=new_step_path("alpha", "s007", "x")))
    assert (docs / "alpha" / "writer.yaml").read_text() == before
    assert not (docs / "alpha" / "state.yaml").exists()


def test_write_keeps_writer_yaml_when_both_exist(docs):
    make_doc(docs, "gamma", state="both")
    steps.set_current("gamma", "s002")
    assert (docs / "gamma" / "writer.yaml").read_text() == OLD_STATE    # never thrown away silently
    assert "current" not in (yaml.safe_load((docs / "gamma" / "state.yaml").read_text()) or {})
    assert steps.get_current("gamma") == "s002"                         # Task 8: in heads.yaml


def test_template_list_sees_migrated_docs(docs, capsys):
    from dockitchen.engine import template_cli
    make_doc(docs, "delta", state="state")
    assert template_cli._docs() == ["alpha", "beta", "delta"]
    run(capsys, "migrate", "--no-commit")
    assert template_cli._docs() == ["alpha", "beta", "delta"]


def test_library_and_canvas_read_state_yaml(docs, capsys):
    """A state.yaml that still holds `current` and `heads` (no heads.yaml: Task 8's fallback) is read."""
    from dockitchen import flow_canvas, library
    run(capsys, "migrate", "--no-commit")
    (docs / "alpha" / "heads.yaml").unlink()
    s = docs / "alpha" / "state.yaml"
    s.write_text(yaml.safe_dump({"current": "s002", "heads": {"main": {"step": "s002", "label": "Main"}}}))
    assert library.versions_of(docs / "alpha")["heads"] == ["Main"]
    path, cfg = flow_canvas.steps_in_order(docs / "alpha")
    assert cfg["heads"]["main"]["label"] == "Main" and path            # current s002 read from state.yaml


# -- lock.yaml --------------------------------------------------------------------------------------------------------

def test_lock_contents(docs):
    lock = lockfile.build("alpha")
    t = lock["template"]
    assert (t["name"], t["version"], t["snapshot"]) == ("blog", 4, "recipe/template")
    assert lock["destinations"] == {"blog": hashlib.sha256(b"name: blog\nkind: blog\n").hexdigest()[:12]}
    assert lock["saved_with"] == f"dockitchen {__version__}"
    assert "template" not in lockfile.build("beta")                  # no snapshot, no template entry


def test_lock_seed_adoption_keeps_every_persona(docs):
    """I1: a template adopted after `seed` covers every step, old ids included. The lock names the personas of all
    steps and of the template (voice, panel), each with its load_persona hash."""
    from dockitchen.engine.personas import load_persona
    lock = lockfile.build("alpha")
    refs = ["reviewers/editor", "reviewers/skeptic", "writers/house"]
    assert sorted(lock["personas"]) == refs
    assert lock["personas"] == {r: load_persona(r).hash for r in refs}
    assert list(lock["personas"]) == refs                            # sorted, so the file never reorders


def test_lock_hash_stable(docs):
    a = lockfile.build("alpha")
    p = lockfile.write("alpha")
    first = p.read_bytes()
    assert lockfile.build("alpha") == a
    assert lockfile.write("alpha").read_bytes() == first             # same inputs, same bytes
    (docs / "alpha" / "recipe" / "template" / "files" / "parts" / "brief.md").write_text("brief, changed\n")
    assert lockfile.build("alpha")["template"]["hash"] != a["template"]["hash"]


def test_lock_does_not_touch_locks_yaml(docs):
    locks = docs / "alpha" / "recipe" / "locks.yaml"
    before = locks.read_bytes()
    lockfile.write("alpha")
    assert locks.read_bytes() == before
    locks.unlink()
    lockfile.write("alpha")
    assert not locks.exists()                                        # never created either


def test_lock_does_not_change_the_stale_set(docs):
    from dockitchen.engine import cli as engine_cli
    from dockitchen.engine.graph import Graph
    from dockitchen.engine.runner import step_inputs
    g = Graph.from_steps(steps.list_steps("alpha"))
    before = ({i: step_inputs("alpha", i) for i in g.order()}, engine_cli._stale("alpha", g))
    lockfile.write("alpha")
    assert ({i: step_inputs("alpha", i) for i in g.order()}, engine_cli._stale("alpha", g)) == before


def test_new_writes_lock(tmp_path, monkeypatch, capsys):
    root = tmp_path / "docs"
    root.mkdir()
    content(root)
    t = root / "templates" / "blog"
    t.mkdir(parents=True)
    (t.parent / "schema.json").write_text('{"type": "object"}')        # the package ships no schema; accept any
    (t / "template.yaml").write_text(yaml.safe_dump({"name": "blog", "label": "Blog", "version": 3,
                                                     "description": "a blog post", "voice": "writers/house",
                                                     "review": {"panel": ["editor"]}}))
    monkeypatch.setenv("WRITER_DOCS", str(root))
    monkeypatch.setenv("WRITER_REQUIRE_TEMPLATE", "1")
    code, out, err = run(capsys, "new", "fresh", "--template", "blog")
    assert code == 0, out + err
    assert (root / "fresh" / "state.yaml").is_file() and not (root / "fresh" / "writer.yaml").exists()
    lock = yaml.safe_load((root / "fresh" / "recipe" / "lock.yaml").read_text())
    assert lock["template"]["name"] == "blog" and lock["template"]["version"] == 3
    assert set(lock["personas"]) == {"reviewers/editor", "writers/house"}
    code, out, err = run(capsys, "again", "fresh", "second")
    assert code == 0, out + err
    assert (root / "second" / "recipe" / "lock.yaml").is_file()


def test_upgrade_rewrites_lock(tmp_path, monkeypatch, capsys):
    root = tmp_path / "docs"
    root.mkdir()
    content(root)
    t = root / "templates" / "blog"
    t.mkdir(parents=True)
    (t.parent / "schema.json").write_text('{"type": "object"}')
    spec = {"name": "blog", "label": "Blog", "version": 3, "description": "a blog post", "voice": "writers/house"}
    (t / "template.yaml").write_text(yaml.safe_dump(spec))
    monkeypatch.setenv("WRITER_DOCS", str(root))
    assert run(capsys, "new", "fresh", "--template", "blog")[0] == 0
    (t / "template.yaml").write_text(yaml.safe_dump({**spec, "version": 4, "review": {"panel": ["skeptic"]}}))
    code, out, err = run(capsys, "template", "upgrade", "fresh", "--yes")
    assert code == 0, out + err
    lock = yaml.safe_load((root / "fresh" / "recipe" / "lock.yaml").read_text())
    assert lock["template"]["version"] == 4 and "reviewers/skeptic" in lock["personas"]


def test_status_never_fails_on_the_image_maker_lookup(docs, capsys):
    """status names the image maker (2026-12-14); a lookup that cannot run (here: no workspace file found from the
    document) reads as no maker, never as a failed status."""
    import json
    make_doc(docs, "delta", state=None)
    assert run(capsys, "migrate", "delta", "--no-commit")[0] == 0
    code, out, err = run(capsys, "status", "delta", "--json")
    assert code == 0, err
    assert json.loads(out)["image_maker"] is None
