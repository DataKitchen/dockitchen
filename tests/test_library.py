"""The Library card's versions and last loop (library.versions_of): head labels and the last loop's before → after."""
import yaml

from dockitchen import library
from dockitchen.engine import branches, loops
from dockitchen.engine.config import doc_paths
import pytest
from engine_helpers import REVIEWERS, backend, fake, two

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)

D = "demo"


def test_nothing_without_heads_or_loops(doc):
    assert library.versions_of(doc_paths(D).root) == {}


def test_head_labels_and_the_last_loops_before_and_after(doc, sap, picks):
    loops.run_loop(D, loops.plan_loop(D, "s001", "ai_score<0.6", 3, REVIEWERS), fake())
    assert library.versions_of(doc_paths(D).root) == {"loop": "AI score 0.90 → 0.50"}
    branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none"), backend())
    assert library.versions_of(doc_paths(D).root) == {"heads": ["Acme", "Health"], "loop": "AI score 0.90 → 0.50"}


def test_the_last_loop_wins_and_other_measures_read_plainly(doc):
    d = doc_paths(D).recipe / "loops"
    d.mkdir(parents=True)
    (d / "l001.yaml").write_text(yaml.safe_dump({"id": "l001", "kind": "loop", "until": "ai_score<0.3",
                                                 "before": 0.62, "after": 0.27, "rounds": []}))
    (d / "l002.yaml").write_text(yaml.safe_dump({"id": "l002", "kind": "loop", "until": "score>=30",
                                                 "before": 24, "after": 31, "rounds": []}))
    (d / "l003.yaml").write_text("loop: l003\nstart: s001\nrounds: []\n")       # an old improve record: not a loop
    assert library.versions_of(doc_paths(D).root) == {"loop": "Score 24 → 31"}
    (d / "l002.yaml").write_text(yaml.safe_dump({"id": "l002", "kind": "loop", "until": "no_high_points",
                                                 "before": 3, "after": None, "rounds": []}))
    assert library.versions_of(doc_paths(D).root) == {}


def test_a_bad_loop_record_leaves_the_loop_line_out(doc):
    d = doc_paths(D).recipe / "loops"
    d.mkdir(parents=True)
    f = d / "l001.yaml"
    for bad in ({"id": "l001", "kind": "loop", "until": "ai_score<0.3", "before": "n/a", "after": 0.2},
                {"id": "l001", "kind": "loop", "until": "vibes>3", "before": 1, "after": 2},
                {"id": "l001", "kind": "loop", "until": ["x"], "before": 1, "after": 2},
                {"id": 7, "kind": "loop", "until": "score>=30", "before": [1], "after": {}}):
        f.write_text(yaml.safe_dump(bad))
        assert library.versions_of(doc_paths(D).root) == {}, bad
    f.write_text("- not\n- a mapping\n")
    assert library.versions_of(doc_paths(D).root) == {}


def test_the_library_reads_git_without_taking_the_index_lock(tmp_path, monkeypatch):
    """0.6.2: two jobs on one clone: one job's library page ran `git status`, which refreshes the index under
    .git/index.lock, while the other committed under the sync lock; that commit failed ("index.lock: File exists") and
    the next call refused ("... are not committed"). The library's reads take no optional lock, so they never write
    the index."""
    import os
    import subprocess

    from dockitchen import library

    def git(*a):
        subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q")
    run = tmp_path / "docs" / "a" / "build" / "s1" / "runs" / "1"
    run.mkdir(parents=True)
    (run / "call.md").write_text("x\n")
    git("add", "-A")
    git("-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "one")
    index = tmp_path / ".git" / "index"
    os.utime(run / "call.md", (1, 1))           # stat changed, content not: a plain `git status` rewrites the index
    before = index.stat().st_mtime_ns, index.stat().st_ino
    monkeypatch.setattr(library, "_root", lambda: tmp_path)
    monkeypatch.setattr(library, "_docs", lambda: tmp_path / "docs")
    monkeypatch.setattr(library, "_TIMES", None)
    assert "a" in library._all_times()
    assert (index.stat().st_mtime_ns, index.stat().st_ino) == before
