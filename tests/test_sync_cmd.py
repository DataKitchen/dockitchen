"""`dockitchen sync [--pull | --push]` (Step 2.5, Task 6): fast-forward pull, push only when ahead, never force."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from dockitchen.cli import main


def git(root: Path, *args: str, check: bool = True) -> str:
    return subprocess.run(["git", *args], cwd=root, check=check, capture_output=True, text=True).stdout.strip()


def commit(root: Path, name: str, text: str = "x\n") -> None:
    (root / name).write_text(text)
    git(root, "add", name)
    git(root, "commit", "-qm", f"add {name}")


@pytest.fixture(autouse=True)
def _identity(monkeypatch):
    for k, v in (("NAME", "Test Person"), ("EMAIL", "test@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", v)
        monkeypatch.setenv(f"GIT_COMMITTER_{k}", v)
    monkeypatch.delenv("DOCKITCHEN_SYNC", raising=False)


@pytest.fixture
def repos(tmp_workspace, tmp_path, monkeypatch):
    """a workspace tracking a bare origin on main, and `other`, a second clone of it."""
    root = tmp_workspace()
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "start")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    git(root, "remote", "add", "origin", str(origin))
    git(root, "push", "-q", "-u", "origin", "main")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True, capture_output=True)
    monkeypatch.chdir(root)
    return root, origin, other


def run(capsys, *args):
    capsys.readouterr()
    code = main(["sync", *args])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_sync_pull_ff_only(repos, capsys):
    root, origin, other = repos
    code, out, _ = run(capsys, "--pull")
    assert (code, out.strip()) == (0, "up to date")
    commit(other, "a.txt")
    commit(other, "b.txt")
    git(other, "push", "-q")
    code, out, _ = run(capsys, "--pull")
    assert (code, out.strip()) == (0, "pulled 2 commits")
    assert (root / "b.txt").is_file()
    # diverged (0.5.2): a local commit and a remote one on other files: the local one is rebased onto the remote,
    # never merged; --pull alone pushes nothing
    commit(root, "mine.txt")
    commit(other, "theirs.txt")
    git(other, "push", "-q")
    code, out, err = run(capsys, "--pull")
    assert (code, out.strip()) == (0, "pulled 1 commit"), err
    assert (root / "theirs.txt").is_file() and (root / "mine.txt").is_file()
    assert git(root, "log", "--merges", "--oneline") == ""
    assert git(root, "log", "-2", "--format=%s").split("\n")[:2] == ["add mine.txt", "add theirs.txt"]
    # diverged with a conflict: the rebase is undone, nothing changes, the message names the file
    git(root, "reset", "-q", "--hard", "@{u}")
    commit(root, "same.txt", "mine\n")
    commit(other, "same.txt", "theirs\n")
    git(other, "pull", "-q", "--rebase")
    git(other, "push", "-q")
    here = git(root, "rev-parse", "HEAD")
    code, out, err = run(capsys, "--pull")
    assert code == 2 and "pull stopped" in err and "conflicts in same.txt" in err and "undone" in err
    assert git(root, "rev-parse", "HEAD") == here and (root / "same.txt").read_text() == "mine\n"
    assert git(root, "log", "--merges", "--oneline") == ""


def test_sync_push_only_when_ahead_never_force(repos, capsys, monkeypatch):
    root, origin, other = repos
    code, out, _ = run(capsys, "--push")
    assert (code, out.strip()) == (0, "nothing to push")
    commit(root, "one.txt")
    commit(root, "two.txt")
    code, out, _ = run(capsys, "--push")
    assert (code, out.strip()) == (0, "pushed 2 commits")
    assert git(origin, "rev-parse", "main") == git(root, "rev-parse", "HEAD")
    # never force: every git push the command makes lacks --force
    from dockitchen import gitsync
    seen: list[tuple] = []
    real = gitsync._run

    def spy(root_, *args):
        seen.append(args)
        return real(root_, *args)
    monkeypatch.setattr(gitsync, "_run", spy)
    commit(root, "three.txt")
    git(other, "pull", "-q")
    commit(other, "rival.txt")
    git(other, "push", "-q")
    code, out, _ = run(capsys, "--push")                 # rejected once, rebased, pushed again
    assert code == 0 and out.strip() == "pushed 1 commit"
    pushes = [a for a in seen if a and a[0] == "push"]
    assert pushes and not any("--force" in a or "-f" in a or any(x.startswith("--force") for x in a) for a in pushes)
    assert git(origin, "log", "--format=%s", "-3", "main").splitlines()[0] == "add three.txt"


def test_sync_both_by_default_and_json(repos, capsys):
    root, origin, other = repos
    commit(other, "a.txt")
    git(other, "push", "-q")
    code, out, _ = run(capsys)
    assert code == 0 and out.splitlines() == ["pulled 1 commit", "nothing to push"]
    commit(root, "mine.txt")
    code, out, _ = run(capsys)
    assert code == 0 and out.splitlines() == ["up to date", "pushed 1 commit"]
    capsys.readouterr()
    assert main(["sync", "--json"]) == 0
    obj = json.loads(capsys.readouterr().out)
    assert (obj["branch"], obj["pulled"], obj["pushed"], obj["ahead"], obj["behind"]) == ("main", 0, 0, 0, 0)
    assert obj["lines"] == ["up to date", "nothing to push"]


def test_sync_no_remote_exit_2(tmp_workspace, monkeypatch, capsys):
    root = tmp_workspace()
    git(root, "init", "-q", "-b", "main")
    monkeypatch.chdir(root)
    for flags in ([], ["--pull"], ["--push"]):
        code, out, err = run(capsys, *flags)
        assert code == 2 and "no remote" in err
    capsys.readouterr()
    assert main(["sync", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"].startswith("no remote")


def test_sync_not_a_git_repo_exit_2(tmp_workspace, monkeypatch, capsys):
    monkeypatch.chdir(tmp_workspace())
    code, out, err = run(capsys, "--pull")
    assert code == 2 and "no remote" in err


def test_sync_errors_never_show_a_url_credential(repos, capsys, monkeypatch):
    from dockitchen import gitsync

    def boom(*a, **k):
        raise gitsync.SyncError("pull failed: unable to access https://user:s3cret@example.com/org/repo.git?token=abc")
    monkeypatch.setattr(gitsync, "before_change", boom)
    code, out, err = run(capsys, "--pull")
    assert code == 2 and "example.com" in err
    assert "user:" not in err and "s3cret" not in err and "token=abc" not in err
