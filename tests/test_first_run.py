"""Task 7: `dockitchen clone example-site`, and (0.5.3) the first run pointing at `dockitchen start`. Never touches the network: the example URL is a
local bare repo."""
import subprocess
import sys
from pathlib import Path

import pytest

from dockitchen import cli, setup_cli, userconfig
from dockitchen.workspace import FILE


def sh(cwd, *a):
    return subprocess.run(a, cwd=str(cwd), capture_output=True, text=True, check=True)


@pytest.fixture(autouse=True)
def home_env(monkeypatch, tmp_path):
    home = Path(__import__("os").environ["HOME"])
    (home / ".gitconfig").write_text("[user]\n\tname = T\n\temail = t@example.com\n[init]\n\tdefaultBranch = main\n")
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("DOCKITCHEN_EXAMPLE_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    return home


@pytest.fixture(autouse=True)
def started(monkeypatch):
    """The first run starts `dockitchen serve --single-user` (Task 25); here it records the config it was given."""
    seen = []
    monkeypatch.setattr(setup_cli, "start_serve", lambda config: seen.append(config) or 0)
    return seen


@pytest.fixture
def example_url(tmp_path, monkeypatch):
    src, bare = tmp_path / "src", tmp_path / "bare.git"
    for d in ("alpha", "beta", "gamma"):
        (src / "docs" / d).mkdir(parents=True)
        (src / "docs" / d / "brief.md").write_text("x\n")
    (src / FILE).write_text("")
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(bare))
    sh(src, "git", "init", "-q", "-b", "main"); sh(src, "git", "add", "-A"); sh(src, "git", "commit", "-qm", "x")
    sh(src, "git", "push", "-q", str(bare), "main")
    url = f"file://{bare}"
    monkeypatch.setenv("DOCKITCHEN_EXAMPLE_URL", url)
    return url


def run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def tty(monkeypatch, answer):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    prompts = []
    monkeypatch.setattr("builtins.input", lambda p="": prompts.append(p) or answer)
    return prompts


def test_clone_example_uses_env_url(example_url, home_env, capsys):
    code, out, _ = run(capsys, "clone", "example-site")
    assert code == 0 and (home_env / "example-site" / FILE).is_file()


def test_clone_example_default_folder_is_home(example_url, home_env, capsys):
    run(capsys, "clone", "example-site")
    assert userconfig.load()["workspaces"]["example-site"]["path"] == str((home_env / "example-site").resolve())


def test_clone_example_names_it_example_site(example_url, capsys):
    run(capsys, "clone", "example-site")
    assert list(userconfig.load()["workspaces"]) == ["example-site"]


def test_clone_example_existing_folder_refused(example_url, home_env, capsys):
    (home_env / "example-site").mkdir()
    (home_env / "example-site" / "x").write_text("x")
    code, _, err = run(capsys, "clone", "example-site")
    assert code == 2 and "is not empty" in err and userconfig.load()["workspaces"] == {}


def test_clone_example_failure_says_private(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DOCKITCHEN_EXAMPLE_URL", f"file://{tmp_path}/missing.git")
    code, _, err = run(capsys, "clone", "example-site")
    assert code == 2
    assert err.startswith("could not clone the example workspace: ")
    assert err.strip().endswith("It is private until DocKitchen goes public; ask for access, or start your own "
                                "with dockitchen init <folder>")
    assert userconfig.load()["workspaces"] == {}


def test_example_url_default():
    assert setup_cli.EXAMPLE_URL == "https://github.com/DataKitchen/example-site.git"


def test_first_run_points_at_start_on_a_tty(home_env, monkeypatch, capsys, started):
    """0.5.3: no example offer any more. `dockitchen start` makes the workspace on this computer."""
    prompts = tty(monkeypatch, "y")
    code, out, _ = run(capsys)
    assert code == 0 and prompts == [] and started == []
    assert "usage:" in out and out.rstrip().endswith("No workspace yet: run dockitchen start")
    assert not (home_env / "example-site").exists()


def test_first_run_points_at_start_without_a_terminal(home_env, capsys):
    code, out, _ = run(capsys)
    assert code == 0 and "No workspace yet: run dockitchen start" in out and "dockitchen clone" not in out


def test_first_run_skipped_when_a_workspace_is_named(example_url, tmp_path, monkeypatch, capsys):
    ws = tmp_path / "mine"
    ws.mkdir()
    (ws / FILE).write_text("")
    userconfig.add("mine", ws)
    prompts = tty(monkeypatch, "y")
    code, out, _ = run(capsys)
    assert prompts == [] and "usage:" in out and "No workspace yet" not in out


def test_clone_example_never_prompts_for_a_password(example_url, monkeypatch, capsys):
    seen = []
    real = subprocess.run

    def spy(args, **kw):
        if Path(args[0]).stem == "git" and args[1] == "clone":      # git, /usr/bin/git or C:\...\git.exe
            seen.append((kw.get("env") or {}).get("GIT_TERMINAL_PROMPT"))
        return real(args, **kw)
    monkeypatch.setattr(setup_cli.subprocess, "run", spy)
    assert run(capsys, "clone", "example-site")[0] == 0
    assert seen == ["0"]


def test_clone_example_name_already_registered(example_url, home_env, tmp_path, capsys):
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / FILE).write_text("")
    userconfig.add("example-site", other)
    code, _, err = run(capsys, "clone", "example-site")
    assert code == 2 and "a workspace named 'example-site' already exists" in err and "--name" in err
    assert not (home_env / "example-site").exists()
    assert userconfig.load()["workspaces"]["example-site"]["path"] == str(other.resolve())


def test_clone_example_without_git(example_url, home_env, tmp_path, monkeypatch, capsys):
    empty = tmp_path / "nobin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    code, _, err = run(capsys, "clone", "example-site")
    assert code == 2
    assert err.strip() == "git is not installed (not on PATH); install git (https://git-scm.com/downloads) and retry"
    assert userconfig.load()["workspaces"] == {}


def test_advanced_page_has_first_run_section():
    """Task 49: the skill drives a server's MCP tools, so the first run on your own computer is on the advanced page."""
    page = (Path(__file__).parent.parent / "docs" / "how-to" / "run-without-a-server.md").read_text()
    assert "\n## Start from the example\n" in page and "dockitchen clone example-site" in page
    section = page.split("\n## Start from the example\n", 1)[1].split("\n## ", 1)[0]
    assert "dockitchen serve" in section and "--single-user" in section and "dockitchen app" not in section


