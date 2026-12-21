"""Step 2.1, Task 5: `init`, `clone`, `connect git`, `commit`, git.sync manual/auto, identity and Requested-by.

Every remote here is a bare repo in tmp; `gh` is a fake script on PATH. No test reaches a real host."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from dockitchen import cli, gitsync, identity, userconfig
from dockitchen.workspace import FILE
from fakecli import make_cli


def sh(cwd, *a, check=True):
    return subprocess.run(a, cwd=str(cwd), capture_output=True, text=True, check=check)


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    """The tmp HOME has no ~/.gitconfig: give git a user, as a real laptop has."""
    home = Path(os.environ["HOME"])
    (home / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                     "[init]\n\tdefaultBranch = main\n")
    monkeypatch.delenv("DOCKITCHEN_REQUESTED_BY", raising=False)
    monkeypatch.delenv("DOCKITCHEN_USER", raising=False)
    monkeypatch.delenv("GIT_DIR", raising=False)


def run(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out, out.err


@pytest.fixture
def remote(tmp_path):
    """A bare remote seeded with a workspace (one commit on main)."""
    bare = tmp_path / "remote.git"
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(bare))
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / FILE).write_text("requires: dockitchen>=0.0.6\n")
    sh(seed, "git", "init", "-q", "-b", "main")
    sh(seed, "git", "add", "-A")
    sh(seed, "git", "commit", "-qm", "seed")
    sh(seed, "git", "remote", "add", "origin", str(bare))
    sh(seed, "git", "push", "-q", "-u", "origin", "main")
    return bare


def checkout(tmp_path, bare, name, sync="auto"):
    """A clone of the bare remote whose workspace file says git.sync: <sync>."""
    work = tmp_path / name
    sh(tmp_path, "git", "clone", "-q", str(bare), str(work))
    (work / FILE).write_text(yaml.safe_dump({"git": {"sync": sync}}))
    if sh(work, "git", "status", "--porcelain").stdout:           # a second checkout may find it already set
        sh(work, "git", "add", FILE)
        sh(work, "git", "commit", "-qm", f"sync {sync}")
        sh(work, "git", "push", "-q")
    return work


def remote_subjects(bare) -> list[str]:
    return sh(bare, "git", "log", "--format=%s", "main").stdout.split("\n")[:-1]


# -- identity ---------------------------------------------------------------------------------------------------------

def test_identity_rules(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DOCKITCHEN_USER", "Gil-Benghiat!")
    assert identity.user() == "gilbenghiat"
    monkeypatch.setenv("DOCKITCHEN_USER", "AVeryLongUserNameIndeed99")
    assert identity.user() == "averylongusernam"                  # 16 characters
    monkeypatch.delenv("DOCKITCHEN_USER")
    assert identity.user() == "test"                              # first word of git's user.name, lowercased
    (Path(os.environ["HOME"]) / ".gitconfig").write_text("[user]\n\tname = ---\n")
    monkeypatch.setenv("USER", "Chris.B")
    assert identity.user() == "chrisb"                            # git's name normalizes to nothing: $USER
    monkeypatch.setenv("USER", "...")
    assert identity.user() == "user"


# -- init -------------------------------------------------------------------------------------------------------------

def test_init_layout_and_commit(tmp_path, capsys):
    from dockitchen import __version__
    folder = tmp_path / "team-docs"
    code, out, err = run(capsys, "init", folder)
    assert code == 0, err
    data = yaml.safe_load((folder / FILE).read_text())
    assert data == {"requires": f"dockitchen>={__version__}", "git": {"sync": "manual"}}
    for d in ("templates", "personas", "destinations", "docs"):
        assert (folder / d / ".gitkeep").is_file()
    assert (folder / ".gitignore").read_text().split() == [".dockitchen/", "docs/*/.state/", "docs/*/current.*",
                                                             "docs/*/graph.md"]
    assert sh(folder, "git", "branch", "--show-current").stdout.strip() == "main"
    assert sh(folder, "git", "log", "--format=%s").stdout.strip() == "Start a DocKitchen workspace"
    assert sh(folder, "git", "status", "--porcelain").stdout == ""          # everything committed
    assert userconfig.load()["workspaces"]["team-docs"]["path"] == str(folder.resolve())


def test_init_refuses_nonempty(tmp_path, capsys):
    folder = tmp_path / "full"
    folder.mkdir()
    (folder / "notes.txt").write_text("mine\n")
    code, out, err = run(capsys, "init", folder)
    assert code == 2 and "is not empty" in err and len(err.strip().splitlines()) == 1
    assert sorted(p.name for p in folder.iterdir()) == ["notes.txt"]
    assert userconfig.load()["workspaces"] == {}


@pytest.fixture
def fake_hosts(tmp_path, monkeypatch):
    """`gh` and `glab` on PATH that only log their arguments."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "hosts.log"
    for tool in ("gh", "glab"):
        make_cli(bin_, tool, f"import sys\nwith open({str(log)!r}, 'a') as f:\n"
                             f"    f.write(' '.join([{tool!r}, *sys.argv[1:]]) + '\\n')\n")
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ['PATH']}")
    return log


def test_init_create_github_calls_gh(tmp_path, capsys, fake_hosts):
    folder = tmp_path / "gh-docs"
    code, out, err = run(capsys, "init", folder, "--create", "github", "--name", "ghdocs")
    assert code == 0, err
    assert fake_hosts.read_text().strip() == f"gh repo create ghdocs --private --source {folder.resolve()} --push"


def test_init_no_host_without_flag(tmp_path, capsys, fake_hosts):
    folder = tmp_path / "local-docs"
    code, out, err = run(capsys, "init", folder)
    assert code == 0, err
    assert not fake_hosts.exists()                                   # neither gh nor glab ran
    assert sh(folder, "git", "remote").stdout.strip() == ""


# -- clone ------------------------------------------------------------------------------------------------------------

def test_clone_bare_remote_registers(tmp_path, capsys, remote):
    folder = tmp_path / "mine"
    code, out, err = run(capsys, "clone", remote, folder, "--name", "team")
    assert code == 0, err
    assert (folder / FILE).is_file()
    entry = userconfig.load()["workspaces"]["team"]
    assert entry == {"path": str(folder.resolve()), "remote": str(remote), "branch": "main"}


def test_clone_not_a_workspace(tmp_path, capsys):
    bare = tmp_path / "plain.git"
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(bare))
    src = tmp_path / "src"
    src.mkdir()
    (src / "README").write_text("x\n")
    sh(src, "git", "init", "-q", "-b", "main"); sh(src, "git", "add", "-A"); sh(src, "git", "commit", "-qm", "x")
    sh(src, "git", "push", "-q", str(bare), "main")
    folder = tmp_path / "plain"
    code, out, err = run(capsys, "clone", bare, folder)
    assert code == 2
    assert err.strip() == f"cloned, but {folder.resolve()} has no {FILE}; not added"
    assert userconfig.load()["workspaces"] == {}


def test_clone_auth_failure(tmp_path, capsys):
    before = userconfig.path().read_text() if userconfig.path().exists() else None
    code, out, err = run(capsys, "clone", "file:///nonexistent", tmp_path / "x")
    assert code == 2
    assert err.startswith("git clone failed: ") and "nonexistent" in err and len(err.strip().splitlines()) == 1
    assert (userconfig.path().read_text() if userconfig.path().exists() else None) == before
    assert not (tmp_path / "x").exists()


# -- connect git ------------------------------------------------------------------------------------------------------

def test_connect_no_tty_lists_flags(capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    code, out, err = run(capsys, "connect", "git")
    assert code == 2
    for flag in ("--here", "--path", "--url", "--to", "--new", "--name"):
        assert flag in err


def test_connect_url_then_checks_fetch_and_push(tmp_path, capsys, remote):
    code, out, err = run(capsys, "connect", "git", "--url", remote, "--to", tmp_path / "c", "--name", "c")
    assert code == 0, err
    assert "fetch ok" in out.splitlines() and "push ok" in out.splitlines()
    assert remote_subjects(remote) == ["seed"]                          # a dry run pushes nothing
    code, out, err = run(capsys, "connect", "git", "--new", tmp_path / "n")
    assert code == 0 and "push no remote" in out.splitlines()
    assert set(userconfig.load()["workspaces"]) == {"c", "n"}


# -- sync -------------------------------------------------------------------------------------------------------------

def _change(work, name="a.md", text="x\n"):
    (work / name).write_text(text)
    return work / name


def test_sync_manual_never_pushes(tmp_path, capsys, remote, monkeypatch):
    work = checkout(tmp_path, remote, "w", sync="manual")
    gitsync.before_change(work)                                       # no pull: nothing to fail on, nothing fetched
    sha = gitsync.commit(work, [_change(work)], "Add a")
    assert gitsync.after_commit(work, sha) is False
    assert remote_subjects(remote)[0] == "sync manual"
    monkeypatch.chdir(work)
    code, out, err = run(capsys, "commit", "-m", "Add b", _change(work, "b.md"))
    assert code == 0, err
    assert remote_subjects(remote)[0] == "sync manual"


def test_sync_auto_pushes_own_commit(tmp_path, capsys, remote):
    work = checkout(tmp_path, remote, "w")
    other = checkout(tmp_path, remote, "o")
    _change(other, "o.md"); sh(other, "git", "add", "o.md"); sh(other, "git", "commit", "-qm", "other"); sh(other, "git", "push", "-q")
    gitsync.before_change(work)                                       # pull --ff-only brings "other" in
    assert (work / "o.md").is_file()
    sha = gitsync.commit(work, [_change(work)], "Add a")
    assert gitsync.after_commit(work, sha) is True
    assert remote_subjects(remote)[0] == "Add a"


def test_sync_auto_does_not_push_others(tmp_path, capsys, remote):
    work = checkout(tmp_path, remote, "w")
    _change(work, "mine.txt"); sh(work, "git", "add", "mine.txt"); sh(work, "git", "commit", "-qm", "local work")
    capsys.readouterr()
    sha = gitsync.commit(work, [_change(work)], "Add a")
    assert gitsync.after_commit(work, sha) is False
    assert capsys.readouterr().out.strip() == "not pushed: 1 other commits are waiting; push them yourself"
    assert remote_subjects(remote)[0] == "sync auto"


def test_sync_auto_no_upstream(tmp_path, capsys):
    work = tmp_path / "solo"
    work.mkdir()
    (work / FILE).write_text("git: {sync: auto}\n")
    sh(work, "git", "init", "-q", "-b", "main")
    gitsync.before_change(work)                                       # no upstream: nothing to pull, no error
    sha = gitsync.commit(work, [work / FILE], "Start")
    capsys.readouterr()
    assert gitsync.after_commit(work, sha) is False
    assert capsys.readouterr().out.strip() == "no upstream; not pushed"


def _commit(work, name, text, msg):
    _change(work, name, text)
    sh(work, "git", "add", name)
    sh(work, "git", "commit", "-qm", msg)


def test_diverged_pull_rebases_and_the_server_pushes(tmp_path, remote, monkeypatch):
    """0.5.2: the remote has a commit the clone lacks and the clone has one the remote lacks, on other files: the pull
    rebases the local commit onto the remote (no merge commit) and, on a server, pushes it."""
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    work = checkout(tmp_path, remote, "w")
    other = checkout(tmp_path, remote, "o")
    _commit(other, "theirs.md", "theirs\n", "theirs"); sh(other, "git", "push", "-q")
    _commit(work, "mine.md", "mine\n", "mine")
    gitsync.before_change(work)
    assert (work / "theirs.md").is_file() and (work / "mine.md").is_file()
    assert sh(work, "git", "log", "--merges", "--oneline").stdout == ""          # linear
    assert remote_subjects(remote)[:2] == ["mine", "theirs"]                    # rebased onto theirs, and pushed
    assert sh(work, "git", "rev-parse", "HEAD").stdout == sh(remote, "git", "rev-parse", "main").stdout
    assert gitsync.failures(work) == {}


def test_diverged_pull_off_a_server_rebases_but_keeps_other_commits_local(tmp_path, remote, monkeypatch):
    monkeypatch.delenv("DOCKITCHEN_SERVER", raising=False)
    work = checkout(tmp_path, remote, "w")
    other = checkout(tmp_path, remote, "o")
    _commit(other, "theirs.md", "theirs\n", "theirs"); sh(other, "git", "push", "-q")
    _commit(work, "mine.md", "mine\n", "mine")
    gitsync.before_change(work)
    assert sh(work, "git", "log", "--format=%s", "-2").stdout.split("\n")[:2] == ["mine", "theirs"]
    assert remote_subjects(remote)[0] == "theirs"                               # a person's commit is not pushed for them


def test_diverged_pull_with_a_conflict_is_undone_and_names_the_files(tmp_path, remote, monkeypatch):
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    work = checkout(tmp_path, remote, "w")
    other = checkout(tmp_path, remote, "o")
    _commit(other, "a.md", "theirs\n", "t"); sh(other, "git", "push", "-q")
    _commit(work, "a.md", "mine\n", "m")
    _change(work, "notes.txt", "untracked work\n")                             # left exactly where it was
    before = sh(work, "git", "rev-parse", "HEAD").stdout
    status = sh(work, "git", "status", "--porcelain").stdout
    with pytest.raises(gitsync.SyncError, match=rf"^pull stopped in {re.escape(str(work))}: the branch has diverged "
                                                r"from its upstream, and rebasing its 1 local commits onto it conflicts "
                                                r"in a\.md\. The rebase was undone; nothing changed\."):
        gitsync.before_change(work)
    assert sh(work, "git", "rev-parse", "HEAD").stdout == before
    assert sh(work, "git", "status", "--porcelain").stdout == status
    assert (work / "a.md").read_text() == "mine\n" and (work / "notes.txt").read_text() == "untracked work\n"
    assert not (Path(sh(work, "git", "rev-parse", "--absolute-git-dir").stdout.strip()) / "rebase-merge").exists()
    assert "a.md" in gitsync.failures(work)["pull"]                            # for the server's git_sync_failed
    # once the conflict is resolved upstream, the next pull succeeds and takes the failure back
    sh(work, "git", "reset", "-q", "--hard", "@{u}")
    gitsync.before_change(work)
    assert gitsync.failures(work) == {}


def test_pull_failure_that_is_not_a_divergence_says_where(tmp_path, remote):
    work = checkout(tmp_path, remote, "w")
    other = checkout(tmp_path, remote, "o")
    _commit(other, "a.md", "theirs\n", "t"); sh(other, "git", "push", "-q")
    _change(work, "a.md", "untracked here\n")                                  # the pull would overwrite it
    with pytest.raises(gitsync.SyncError, match=rf"^pull failed: .*; resolve it in {re.escape(str(work))} "
                                                r"\(git status\), then retry$"):
        gitsync.before_change(work)


def test_a_failed_fetch_is_not_a_pull_that_worked(tmp_path, remote, monkeypatch):
    """A diverged clone whose fetch fails is not rebased onto its stale upstream, and a recorded pull failure stays."""
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    work = checkout(tmp_path, remote, "w")
    other = checkout(tmp_path, remote, "o")
    _commit(other, "theirs.md", "theirs\n", "theirs"); sh(other, "git", "push", "-q")
    sh(work, "git", "fetch", "-q")                                              # the upstream already looks diverged
    _commit(work, "mine.md", "mine\n", "mine")
    gitsync._note(work, "pull", "an earlier pull failure")
    head = sh(work, "git", "rev-parse", "HEAD").stdout
    sh(work, "git", "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    with pytest.raises(gitsync.SyncError, match="pull failed"):
        gitsync.before_change(work)
    assert sh(work, "git", "rev-parse", "HEAD").stdout == head                 # not rebased
    assert gitsync.failures(work)["pull"] == "an earlier pull failure"


def test_a_rebase_left_in_progress_refuses_the_next_change(tmp_path, remote, monkeypatch):
    """A command killed mid-rebase leaves the branch detached; the next change refuses instead of committing there."""
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    work = checkout(tmp_path, remote, "w")
    other = checkout(tmp_path, remote, "o")
    _commit(other, "a.md", "theirs\n", "t"); sh(other, "git", "push", "-q")
    _commit(work, "a.md", "mine\n", "m")
    sh(work, "git", "fetch", "-q")
    subprocess.run(["git", "rebase", "@{u}"], cwd=work, capture_output=True)   # conflicts and stays in progress
    with pytest.raises(gitsync.SyncError, match="a rebase is in progress"):
        gitsync.before_change(work)
    assert "rebase is in progress" in gitsync.failures(work)["pull"]


def test_a_push_alert_never_quotes_the_remote_address():
    import subprocess as sp
    from dockitchen import notify
    p = sp.CompletedProcess([], 1, "", "To git@gitlab.com:org/site.git\n ! [rejected]        main -> main (fetch first)\n"
                                       "error: failed to push some refs to 'git@gitlab.com:org/site.git'\nhint: pull\n")
    assert gitsync._first(p) == "! [rejected]        main -> main (fetch first)"
    p = sp.CompletedProcess([], 1, "", "To git@gitlab.com:org/site.git\nremote: GitLab: You cannot push commits.\n")
    assert gitsync._first(p) == "GitLab: You cannot push commits."
    assert notify.scrub_error("To git@gitlab.com:org/site.git") == "To gitlab.com:***"


def test_push_rejected_rebases_once_never_forces(tmp_path, remote, monkeypatch):
    work = checkout(tmp_path, remote, "w")
    other = checkout(tmp_path, remote, "o")
    sha = gitsync.commit(work, [_change(work)], "Add a")
    _change(other, "o.md"); sh(other, "git", "add", "o.md"); sh(other, "git", "commit", "-qm", "other"); sh(other, "git", "push", "-q")
    calls = []
    real = gitsync._run

    def spy(root, *args):
        calls.append(args)
        return real(root, *args)
    monkeypatch.setattr(gitsync, "_run", spy)
    assert gitsync.after_commit(work, sha) is True                    # rejected, rebased, pushed
    assert remote_subjects(remote)[:2] == ["Add a", "other"]
    assert [c for c in calls if c[0] == "pull"] == [("pull", "--rebase", "--autostash")]
    assert len([c for c in calls if c[0] == "push"]) == 2
    assert not any(a.startswith("--force") or a == "-f" or a.startswith("+") for c in calls for a in c)


# -- commit and Requested-by -----------------------------------------------------------------------------------------

def _body(work) -> str:
    return sh(work, "git", "log", "-1", "--format=%B").stdout.strip()


def test_requested_by_trailer(tmp_path, remote, monkeypatch):
    work = checkout(tmp_path, remote, "w", sync="manual")
    gitsync.commit(work, [_change(work)], "No trailer")
    assert _body(work) == "No trailer"
    monkeypatch.setenv("DOCKITCHEN_REQUESTED_BY", "Gil Benghiat")
    gitsync.commit(work, [_change(work, "b.md")], "With trailer")
    assert _body(work) == "With trailer\n\nRequested-by: Gil Benghiat"
    author = sh(work, "git", "log", "-1", "--format=%an <%ae>").stdout.strip()
    assert author == "Test Person <test@example.com>"                  # the user's own identity


def test_commit_command(tmp_path, capsys, remote, monkeypatch):
    work = checkout(tmp_path, remote, "w", sync="manual")
    monkeypatch.chdir(work)
    _change(work, "a.md"); _change(work, "untouched.md")
    code, out, err = run(capsys, "commit", "-m", "Add a", "a.md", "--push")
    assert code == 0, err
    assert out.splitlines()[0].startswith("committed ") and "pushed" in out
    assert sh(work, "git", "show", "--name-only", "--format=", "HEAD").stdout.split() == ["a.md"]   # only these paths
    assert remote_subjects(remote)[0] == "Add a"                       # --push pushes even under manual sync
    code, out, err = run(capsys, "commit", "-m", "Nothing", "missing.md")
    assert code == 2 and "git add failed" in err and len(err.strip().splitlines()) == 1


def test_commit_requested_by_overrides_env(tmp_path, capsys, remote, monkeypatch):
    work = checkout(tmp_path, remote, "w", sync="manual")
    monkeypatch.chdir(work)
    monkeypatch.setenv("DOCKITCHEN_REQUESTED_BY", "env-person")
    code, out, err = run(capsys, "commit", "-m", "Add a", "--requested-by", "Flag Person", _change(work))
    assert code == 0, err
    assert _body(work) == "Add a\n\nRequested-by: Flag Person"


# -- template edits go through gitsync --------------------------------------------------------------------------------

def test_template_apply_edit_uses_gitsync(tmp_path, remote, monkeypatch, tmp_workspace):
    """apply_edit pulls (before_change), commits (commit, with Requested-by) and pushes (push_own) through gitsync."""
    from dockitchen.engine import template_cli
    work = checkout(tmp_path, remote, "w")
    t = work / "templates" / "blog"
    t.mkdir(parents=True)
    (t.parent / "schema.json").write_text('{"type": "object"}')        # the package ships no schema; accept any
    (t / "template.yaml").write_text(yaml.safe_dump({"name": "blog", "label": "Blog", "version": 1,
                                                     "description": "a blog post"}))
    sh(work, "git", "add", "-A"); sh(work, "git", "commit", "-qm", "blog template"); sh(work, "git", "push", "-q")
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(work))
    monkeypatch.setenv("DOCKITCHEN_REQUESTED_BY", "Page Person")
    seen = []
    for name in ("before_change", "commit", "push_own"):
        real = getattr(gitsync, name)
        monkeypatch.setattr(gitsync, name, lambda *a, _r=real, _n=name, **k: (seen.append(_n), _r(*a, **k))[1])
    out = template_cli.apply_edit({"action": "save", "template": "blog", "base_version": 1,
                                   "parts": {"label": "Blog post"}, "by": "gil", "store": "test"},
                                  git=True, rebuild=False)
    assert seen == ["before_change", "commit", "push_own"]
    assert out["pushed"] is True, out
    assert remote_subjects(remote)[0].startswith("Template: blog v2 (label)")
    assert sh(work, "git", "log", "-1", "--format=%B").stdout.rstrip().endswith("Requested-by: Page Person")


def test_setup_programs_are_looked_up_like_every_other_program(tmp_path, monkeypatch):
    """`gh`, `glab` and `git` go through portable.exe, so a `.cmd` or `.bat` wrapper on PATH is found on Windows."""
    from dockitchen import portable, setup_cli
    seen = []
    monkeypatch.setattr(portable, "exe", lambda name: seen.append(name) or name)
    setup_cli._sh(tmp_path, "git", "--version")
    assert seen == ["git"]
