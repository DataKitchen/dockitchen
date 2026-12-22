"""DocKitchen commits on a machine where git has no identity (0.6 D2): a fresh Linux account with no user.name or
user.email and an empty full name, where git says "Please tell me who you are" (identity.commit_env).

The GECOS full name cannot be emptied from a test, so every test here runs git with an empty HOME, no global or system
config, no $EMAIL and `user.useConfigOnly=true` (given through GIT_CONFIG_COUNT, so it reaches every repo, the ones
`dockitchen init` makes too): git then refuses its implicit identity, as on that machine."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from dockitchen import cli, gitsync, identity, sitepush

ROLES = ("AUTHOR", "COMMITTER")


@pytest.fixture(autouse=True)
def no_identity(monkeypatch, tmp_path):
    home = tmp_path / "empty-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "user.useConfigOnly")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")
    for k in ("EMAIL", "DOCKITCHEN_USER", "DOCKITCHEN_REQUESTED_BY", "GIT_DIR",
              *(f"GIT_{r}_{w}" for r in ROLES for w in ("NAME", "EMAIL"))):
        monkeypatch.delenv(k, raising=False)


def git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=check)


def who(root: Path, rev: str = "HEAD") -> tuple[str, str]:
    """(author, committer) of `rev`, as `Name <email>`."""
    out = git(root, "log", "-1", "--format=%an <%ae>%n%cn <%ce>", rev).stdout.splitlines()
    return out[0], out[1]


@pytest.fixture
def repo(tmp_path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "a.md").write_text("a\n")
    return root


def test_git_alone_refuses_here(repo):
    """The setup reproduces the machine: a plain `git commit` has no identity."""
    git(repo, "add", "a.md")
    r = git(repo, "commit", "-qm", "plain", check=False)
    assert r.returncode != 0
    assert "user.useConfigOnly" in r.stderr or "tell me who you are" in r.stderr.lower()


def test_commit_without_identity_uses_dockitchen(repo):
    sha = gitsync.commit(repo, ["a.md"], "Add a")
    assert sha and who(repo) == ("DocKitchen <dockitchen@localhost>", "DocKitchen <dockitchen@localhost>")


def test_commit_names_the_dockitchen_user(repo, monkeypatch):
    monkeypatch.setenv("DOCKITCHEN_USER", "ana")
    gitsync.commit(repo, ["a.md"], "Add a")
    assert who(repo) == ("ana <dockitchen@localhost>", "ana <dockitchen@localhost>")


def test_server_requester_stays_the_author(repo, monkeypatch):
    """A server job sets $GIT_AUTHOR_NAME/EMAIL to the person who asked (identity.Requester.worker_env): they stay
    the author, and the clone with no identity of its own commits as them too."""
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Ana Writer")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "ana@example.com")
    gitsync.commit(repo, ["a.md"], "Add a")
    assert who(repo) == ("Ana Writer <ana@example.com>", "Ana Writer <ana@example.com>")


def test_server_requester_and_configured_committer(repo, monkeypatch):
    """With a committer identity configured (docs/server/install.md), the requester is the author and the
    configured identity the committer, as before."""
    git(repo, "config", "user.name", "DocKitchen Server")
    git(repo, "config", "user.email", "server@example.com")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Ana Writer")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "ana@example.com")
    assert identity.commit_env(repo) is None
    gitsync.commit(repo, ["a.md"], "Add a")
    assert who(repo) == ("Ana Writer <ana@example.com>", "DocKitchen Server <server@example.com>")


def test_configured_identity_is_never_replaced(repo, monkeypatch):
    git(repo, "config", "user.name", "Pat Person")
    git(repo, "config", "user.email", "pat@example.com")
    monkeypatch.setenv("DOCKITCHEN_USER", "ana")
    assert identity.commit_env(repo) is None
    gitsync.commit(repo, ["a.md"], "Add a")
    assert who(repo) == ("Pat Person <pat@example.com>", "Pat Person <pat@example.com>")


def test_half_configured_identity_keeps_its_half(repo):
    git(repo, "config", "user.name", "Pat Person")
    gitsync.commit(repo, ["a.md"], "Add a")
    assert who(repo) == ("Pat Person <dockitchen@localhost>", "Pat Person <dockitchen@localhost>")


def test_only_committing_commands_get_an_identity(repo):
    assert identity.git_env(repo, ("status",)) is None
    assert identity.git_env(repo, ("rev-parse", "HEAD")) is None
    env = identity.git_env(repo, ("-c", "commit.gpgsign=false", "commit", "-m", "x"))
    assert env is not None and env["GIT_AUTHOR_EMAIL"] == "dockitchen@localhost"


def test_pull_rebase_without_identity(tmp_path, repo):
    """A diverged clone rebases its commits onto the upstream: rebase (and its autostash) commit too."""
    gitsync.commit(repo, ["a.md"], "Add a")
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "-u", "origin", "main")
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(bare), str(other))
    (other / "b.md").write_text("b\n")
    gitsync.commit(other, ["b.md"], "Add b")
    git(other, "push", "-q")
    (repo / "c.md").write_text("c\n")
    gitsync.commit(repo, ["c.md"], "Add c")
    git(repo, "fetch", "-q")
    r = gitsync._run(repo, "rebase", "--autostash", "origin/main")
    assert r.returncode == 0, r.stderr
    assert (repo / "b.md").is_file()
    assert who(repo)[1] == "DocKitchen <dockitchen@localhost>"


def test_site_push_commit_without_identity(repo):
    git(repo, "add", "a.md")
    c = sitepush._git(repo, "commit", "-q", "-m", "Publish a")
    assert c.returncode == 0, c.stderr
    assert who(repo)[0] == "DocKitchen <dockitchen@localhost>"


def test_init_without_identity(tmp_path, capsys):
    """`dockitchen init` used to refuse ("git does not know who you are"); it makes its first commit now."""
    folder = tmp_path / "docs"
    assert cli.main(["init", str(folder)]) == 0, capsys.readouterr().err
    assert who(folder)[0] == "DocKitchen <dockitchen@localhost>"
