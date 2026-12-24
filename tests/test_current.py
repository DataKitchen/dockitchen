"""Step 2.1, Task 9: current.md, current.html, current.files.json and graph.md are a person's working copy, rebuilt
when missing (engine/current.py) and taken out of git by `migrate` (untrack_generated). What every machine shows
(the Library card, its word count, the publish description, the template proposal, the Google Doc export) reads
`main` (heads.main_text), never a person's current.md (Review Focus 5)."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from dockitchen import cli as dk
from dockitchen.engine import current, heads, migrate
from dockitchen.engine.cli import main
from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import list_steps
from dockitchen.workspace import FILE

D = "demo"
TEXTS = {1: "<text># First title\n\n## Intro\n\nVersion one is short.</text>",
         2: "<text># Second title\n\n## Intro\n\nVersion two of the text has quite a few more words in it.</text>",
         3: "<text># Third title\n\n## Intro\n\nVersion three.</text>"}
GENERATED = ("current.md", "current.html", "current.files.json", "graph.md")


@pytest.fixture
def ws(monkeypatch, tmp_path):
    """A workspace (docs/ and .dockitchen/) with WRITER_DOCS on its docs, the fake backend, and DOCKITCHEN_USER."""
    root = tmp_path / "ws"
    docs = root / "docs"
    (docs / "personas" / "writers" / "house").mkdir(parents=True)
    (docs / "personas" / "writers" / "house" / "SKILL.md").write_text("house voice\n")
    (root / FILE).write_text("")
    (root / ".dockitchen").mkdir()
    (root / ".dockitchen" / "flow_canvases.json").write_text("{}")
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
    monkeypatch.setenv("WRITER_DOCS", str(docs))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    monkeypatch.setenv("DOCKITCHEN_USER", "chris")
    return root


def call(monkeypatch, tmp_path, capsys, *args, user="chris", responses=None):
    monkeypatch.setenv("DOCKITCHEN_USER", user)
    f = tmp_path / "responses.json"
    f.write_text(json.dumps(responses or []))
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(f))
    capsys.readouterr()
    code = main([str(a) for a in args])
    out = capsys.readouterr()
    return code, out.out + out.err


@pytest.fixture
def two(ws, monkeypatch, tmp_path, capsys):
    """`new demo`, then s1 (draft) and s2 (revise) run by chris on main; returns (run, s1, s2)."""
    def run(*args, user="chris", responses=None):
        return call(monkeypatch, tmp_path, capsys, *args, user=user, responses=responses)

    assert run("new", D)[0] == 0
    made = []
    for n, action in ((1, "draft"), (2, "revise")):
        assert run("add", D, action, "--persona", "writers/house", "--body", f"Write {n}.")[0] == 0
        sid = list_steps(D)[-1].id
        code, out = run("run", D, sid, "--no-review", "--no-meta", responses=[TEXTS[n]])
        assert code == 0, out
        made.append(sid)
    monkeypatch.setenv("DOCKITCHEN_USER", "chris")
    return run, made[0], made[1]


def files(doc: str = D) -> dict:
    root = doc_paths(doc).root
    return {f: (root / f).read_bytes() for f in GENERATED if (root / f).exists()}


def delete_generated(doc: str = D) -> None:
    for f in GENERATED:
        (doc_paths(doc).root / f).unlink(missing_ok=True)


# -- main_text ----------------------------------------------------------------------------------------------------

def test_main_text_equals_current_md(two, monkeypatch):
    """On main, main_text is current.md byte for byte: after runs, after an added step that has not run (its nearest
    ancestor with a run is shown), and for a document still at its seed."""
    run, s1, s2 = two
    assert heads.main(D) == s2
    assert heads.main_text(D) == doc_paths(D).current_md.read_text()
    assert "Second title" in heads.main_text(D)
    assert run("add", D, "revise", "--persona", "writers/house", "--body", "Write 3.")[0] == 0
    s3 = list_steps(D)[-1].id
    assert heads.main(D) == s3 and heads.shown_step(D, s3) == s2          # main's step has no run
    assert heads.main_text(D) == doc_paths(D).current_md.read_text()
    assert heads.main_text(doc_paths(D).root) == heads.main_text(D)        # a folder works as well as a name
    assert run("new", "bare")[0] == 0
    assert heads.main_text("bare") == doc_paths("bare").current_md.read_text() == ""


def test_main_text_ignores_a_checkout(two, monkeypatch):
    run, s1, s2 = two
    assert run("checkout", D, s1)[0] == 0
    assert "First title" in doc_paths(D).current_md.read_text()          # chris's own working copy
    assert "Second title" in heads.main_text(D)                           # the shared version


# -- shared readers: the same on every machine -------------------------------------------------------------------

def library_rows():
    from dockitchen import library
    return json.dumps(library.build()["docs"], sort_keys=True)


def test_library_same_after_checkout(two, monkeypatch):
    """Review Focus 5: the server builds the Library; chris checks out a side version on the laptop and builds it
    too. The card (title, kind, word count, everything) is the same, and it shows main."""
    from dockitchen import library
    from dockitchen.flow_canvas import words
    run, s1, s2 = two
    monkeypatch.setenv("DOCKITCHEN_USER", "server")
    theirs = library_rows()
    assert run("checkout", D, s1, user="chris")[0] == 0
    monkeypatch.setenv("DOCKITCHEN_USER", "chris")
    assert library_rows() == theirs
    row = next(r for r in library.build()["docs"] if r["doc"] == D)
    assert row["title"] == "Second title" and row["words"] == words(heads.main_text(D))
    delete_generated()                                                    # a fresh clone: no working copy at all
    assert library_rows() == theirs


def test_library_stale_when_main_moves(two, monkeypatch):
    from dockitchen import library
    run, s1, s2 = two
    library.build()
    built = library._out() / "data.json"
    os.utime(built, (1, 1))                    # everything written since counts as newer than the build
    for f in doc_paths(D).root.rglob("*"):
        os.utime(f, (0, 0))
    for d in (library._state() / "flow_canvases.json",):
        os.utime(d, (0, 0))
    assert not library.stale()
    heads.set_main(D, s1)                      # another machine picked s1: heads.yaml changed
    assert library.stale()


def test_template_proposal_reads_main(two, monkeypatch):
    from dockitchen.engine import template_cli
    run, s1, s2 = two
    monkeypatch.setenv("DOCKITCHEN_USER", "server")
    theirs = template_cli.propose(D)
    assert run("checkout", D, s1, user="chris")[0] == 0
    monkeypatch.setenv("DOCKITCHEN_USER", "chris")
    doc_paths(D).current_md.write_text("# Is this an answer?\n\n## Answer\n\nYes.\n")    # chris's working copy only
    assert template_cli.propose(D) == theirs


def test_gdoc_export_reads_main(two, monkeypatch):
    from dockitchen import gdoc_export
    run, s1, s2 = two
    assert run("checkout", D, s1)[0] == 0
    delete_generated()
    monkeypatch.setattr(gdoc_export.shutil, "which", lambda _: "/usr/bin/pandoc")
    monkeypatch.setattr(gdoc_export.subprocess, "run", lambda *a, **k: None)
    out = gdoc_export.export(D)
    assert out.with_suffix(".md").read_text() == gdoc_export.clean_markdown(heads.main_text(D))
    assert "Second title" in out.with_suffix(".md").read_text()


def dry_run(req: Path) -> dict:
    from dockitchen import publish_queue as pq
    return pq.process_one(req, dry_run=True)


def test_publish_dry_run_same_after_delete(two, monkeypatch):
    """The description a queued publish gets comes from main: the same with the working copy deleted, and the same
    after someone checks out a side version."""
    from dockitchen import publish_queue as pq
    run, s1, s2 = two
    monkeypatch.setattr(pq, "targets", lambda: {"blog": ("fake-publisher", {})})
    req = doc_paths(D).root / "publish_requests" / "20261211-142233-blog.yaml"
    req.parent.mkdir()
    req.write_text(yaml.safe_dump({"doc": D, "target": "blog", "settings": {}, "asked_by_person": True,
                                   "status": "pending"}))
    before = dry_run(req)
    assert before["status"] == "would-publish"
    assert before["settings"]["description"].startswith("Version two of the text")
    delete_generated()
    assert dry_run(req) == before
    assert run("checkout", D, s1)[0] == 0
    assert dry_run(req) == before


def test_meta_review_falls_back_to_main(two, monkeypatch):
    """A review run without its own document.md gives the meta-reviewer main's text, not a person's current.md."""
    from dockitchen import meta_review
    from dockitchen.engine import store
    run, s1, s2 = two
    rv = doc_paths(D).build / "s999" / "runs" / "001"
    (rv / "reviews").mkdir(parents=True)
    (rv / "reviews" / "editor.md").write_text("1. Cut it.\n")
    (rv.parent.parent / "latest").write_text("001")
    assert run("checkout", D, s1)[0] == 0
    delete_generated()
    seen = {}

    class Backend:
        def complete(self, system, user, model):
            seen["user"] = user
            return type("R", (), {"text": "1. Cut it."})()
    monkeypatch.setattr(meta_review, "system_prompt", lambda doc: ("sys", {"model": "m", "persona": "p"}))
    assert store.latest_run(D, "s999") == rv
    meta_review.pick(D, "s999", backend=Backend())
    assert "Second title" in seen["user"] and "First title" not in seen["user"]


# -- ensure: rebuild the working copy when it is missing ------------------------------------------------------------

def test_ensure_rebuilds_graph_md(two):
    run, s1, s2 = two
    want = files()
    assert set(want) == set(GENERATED)
    delete_generated()
    assert current.ensure(D) == doc_paths(D).current_md
    assert files() == want
    (doc_paths(D).root / "graph.md").unlink()
    current.ensure(D)
    assert files() == want


def test_ensure_never_overwrites_hand_edit(two):
    run, s1, s2 = two
    p = doc_paths(D)
    p.current_md.write_text("# My own edit\n")
    (p.root / "current.html").unlink()
    (p.root / "graph.md").unlink()
    current.ensure(D)
    assert p.current_md.read_text() == "# My own edit\n"
    assert (p.root / "current.html").exists() and (p.root / "graph.md").exists()
    assert "Second title" in (p.root / "current.html").read_text()        # the page shows the step, as before


def test_ensure_writes_the_persons_own_checkout(two, monkeypatch):
    run, s1, s2 = two
    assert run("checkout", D, s1)[0] == 0
    delete_generated()
    monkeypatch.setenv("DOCKITCHEN_USER", "chris")
    current.ensure(D)
    assert "First title" in doc_paths(D).current_md.read_text()


def test_any_command_rebuilds_a_missing_working_copy(two):
    """A fresh clone has no current.md: the next command on the document writes it (here `status`, which writes
    nothing else)."""
    run, s1, s2 = two
    want = files()
    delete_generated()
    code, out = run("status", D)
    assert code == 0, out
    assert files() == want


def test_delete_does_not_rebuild(two):
    run, s1, s2 = two
    delete_generated()
    code, out = run("delete", D)            # without --yes: the plan only
    assert code == 0, out
    assert files() == {}


# -- migrate: untrack_generated ---------------------------------------------------------------------------------

def sh(cwd, *a, check=True):
    return subprocess.run(a, cwd=str(cwd), capture_output=True, text=True, check=check)


@pytest.fixture
def repo(two, ws):
    """The workspace as a git repo with the four generated files tracked (as before 0.0.6) and ignored."""
    home = Path(os.environ["HOME"])
    (home / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                     "[init]\n\tdefaultBranch = main\n")
    (ws / ".gitignore").write_text("".join(f"docs/*/{f}\n" for f in GENERATED) + "docs/*/.state/\n")
    sh(ws, "git", "init", "-q", "-b", "main")
    sh(ws, "git", "add", "-A")
    sh(ws, "git", "add", "-f", *(f"docs/{D}/{f}" for f in GENERATED))
    sh(ws, "git", "commit", "-qm", "before 0.0.6")
    assert len(tracked(ws)) == 4
    return ws


def tracked(ws: Path) -> list[str]:
    return [f for f in sh(ws, "git", "ls-files").stdout.split() if f.rsplit("/", 1)[-1] in GENERATED]


def test_untrack_keeps_files(repo, capsys):
    before = files()
    head = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
    capsys.readouterr()
    assert dk.main(["migrate"]) == 0
    assert "untrack_generated" in capsys.readouterr().out
    assert files() == before                                              # still on disk, the same bytes
    assert tracked(repo) == []
    assert sh(repo, "git", "rev-list", "--count", f"{head}..HEAD").stdout.strip() == "1"     # one commit
    gone = sh(repo, "git", "show", "--name-status", "--format=", "HEAD").stdout.splitlines()
    assert sorted(ln for ln in gone if ln.startswith("D")) == sorted(f"D\tdocs/{D}/{f}" for f in GENERATED)
    assert sh(repo, "git", "status", "--short").stdout == ""
    capsys.readouterr()
    assert dk.main(["migrate"]) == 0                                      # idempotent
    assert "0 documents changed" in capsys.readouterr().out
    assert migrate.untrack_generated(D) is False


def test_untrack_dry_run_changes_nothing(repo, capsys):
    capsys.readouterr()
    assert dk.main(["migrate", "--dry-run"]) == 0
    assert "untrack_generated" in capsys.readouterr().out
    assert len(tracked(repo)) == 4
    assert sh(repo, "git", "status", "--short").stdout == ""


def test_untrack_no_commit_leaves_the_removal_staged(repo, capsys):
    head = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
    assert dk.main(["migrate", "--no-commit"]) == 0
    assert sh(repo, "git", "rev-parse", "HEAD").stdout.strip() == head
    staged = sh(repo, "git", "diff", "--cached", "--name-status").stdout.splitlines()
    assert sorted(ln for ln in staged if ln.startswith("D")) == sorted(f"D\tdocs/{D}/{f}" for f in GENERATED)
    assert all((doc_paths(D).root / f).exists() for f in GENERATED)


def test_untrack_refuses_to_commit_other_staged_changes(repo, capsys):
    """Something else is staged: the run is refused before it changes anything (the commit would take the whole
    index). The user unstages it and runs migrate again: every step, the other steps too, lands in one commit."""
    sd = doc_paths(D).root
    (sd / "state.yaml").rename(sd / "writer.yaml")          # an old-format state file: to_state_yaml has work to do
    sh(repo, "git", "add", "-A", "--", f"docs/{D}")
    sh(repo, "git", "commit", "-qm", "old state file")
    (repo / "notes.txt").write_text("mine\n")
    sh(repo, "git", "add", "notes.txt")
    head = sh(repo, "git", "rev-parse", "HEAD").stdout.strip()
    on_disk = {p: p.read_bytes() for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts}
    capsys.readouterr()
    assert dk.main(["migrate"]) == 2
    out = capsys.readouterr().out
    assert "notes.txt" in out and "Traceback" not in out
    assert sh(repo, "git", "rev-parse", "HEAD").stdout.strip() == head    # nothing committed
    assert {p: p.read_bytes() for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts} == on_disk
    assert sh(repo, "git", "diff", "--cached", "--name-only").stdout.split() == ["notes.txt"]
    sh(repo, "git", "reset", "-q", "--", "notes.txt")                    # unstage it, then retry
    capsys.readouterr()
    assert dk.main(["migrate"]) == 0
    assert "to_state_yaml" in capsys.readouterr().out
    assert tracked(repo) == []
    assert sh(repo, "git", "rev-list", "--count", f"{head}..HEAD").stdout.strip() == "1"
    assert sh(repo, "git", "status", "--short").stdout == "?? notes.txt\n"
    files_ = sh(repo, "git", "show", "--name-status", "--format=", "HEAD").stdout
    assert f"docs/{D}/state.yaml" in files_ and f"docs/{D}/writer.yaml" in files_


def test_gitsync_refusal_leaves_the_index_as_it_was(repo):
    """gitsync.commit with removals checks the index before it stages its own paths, so a refusal stages nothing."""
    from dockitchen import gitsync
    (repo / "notes.txt").write_text("mine\n")
    sh(repo, "git", "add", "notes.txt")
    (doc_paths(D).root / "state.yaml").write_text("default_model: x\n")
    sh(repo, "git", "rm", "-q", "--cached", f"docs/{D}/graph.md")
    with pytest.raises(gitsync.SyncError, match="notes.txt"):
        gitsync.commit(repo, [f"docs/{D}/state.yaml"], "m", removed=[f"docs/{D}/graph.md"])
    assert sorted(sh(repo, "git", "diff", "--cached", "--name-only").stdout.split()) == \
        sorted(["notes.txt", f"docs/{D}/graph.md"])


def test_publish_request_off_main_pins_main(two, monkeypatch):
    """Review Focus 5: chris has a side version checked out and asks for a publish without --step. The request pins
    main's step, so the published body and the description both come from main."""
    from dockitchen import publish_queue as pq
    run, s1, s2 = two
    assert run("checkout", D, s1)[0] == 0
    monkeypatch.setenv("DOCKITCHEN_USER", "chris")
    monkeypatch.setattr(pq, "targets", lambda: {"blog": ("fake-publisher", {})})
    req = pq.request(D, "blog", {}, by="chris")
    data = yaml.safe_load(req.read_text())
    assert data["step"] == s2 and data["doc_sha"] == pq._doc_hash(D, s2)
    out = dry_run(req)
    assert out["step"] == s2 and out["settings"]["description"].startswith("Version two of the text")
    run("add", D, "revise", "--persona", "writers/house", "--body", "Write 3.", user="gil")
    s3 = list_steps(D)[-1].id                                  # main's newest step has not run: pin its shown step
    monkeypatch.setenv("DOCKITCHEN_USER", "chris")
    assert heads.main(D) == s3
    assert yaml.safe_load(pq.request(D, "blog", {}).read_text())["step"] == s2
