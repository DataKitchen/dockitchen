"""Task 7: `dockitchen clone example-site` and the first-run offer. Never touches the network: the example URL is a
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


def test_first_run_offers_example_on_tty(example_url, home_env, monkeypatch, capsys):
    prompts = tty(monkeypatch, "y")
    code, out, _ = run(capsys)
    assert code == 0
    assert prompts == [f"No workspace yet. Start with the example workspace (clones {example_url} "
                       "into ~/example-site)? [y/N] "]
    assert (home_env / "example-site" / FILE).is_file()
    assert "next: cd ~/example-site && dockitchen status <doc>" in out
    assert "alpha" in out and "beta" in out and "gamma" in out


def test_first_run_other_answer_prints_help(example_url, home_env, monkeypatch, capsys):
    tty(monkeypatch, "n")
    code, out, _ = run(capsys)
    assert code == 0 and "usage:" in out and not (home_env / "example-site").exists()


def test_first_run_no_tty_prints_hint(example_url, home_env, capsys):
    code, out, _ = run(capsys)
    assert code == 0 and "usage:" in out
    assert "No workspace yet: dockitchen clone example-site, or dockitchen init <folder>" in out
    assert not (home_env / "example-site").exists()


def test_first_run_ci_never_prompts(example_url, monkeypatch, capsys):
    prompts = tty(monkeypatch, "y")
    monkeypatch.setenv("CI", "true")
    code, out, _ = run(capsys)
    assert prompts == [] and "No workspace yet: dockitchen clone" in out


def test_first_run_skipped_when_a_workspace_is_named(example_url, tmp_path, monkeypatch, capsys):
    ws = tmp_path / "mine"
    ws.mkdir()
    (ws / FILE).write_text("")
    userconfig.add("mine", ws)
    prompts = tty(monkeypatch, "y")
    code, out, _ = run(capsys)
    assert prompts == [] and "usage:" in out and "No workspace yet" not in out


def test_first_run_names_the_github_repo_by_default(home_env, monkeypatch, capsys):
    prompts = tty(monkeypatch, "n")
    run(capsys)
    assert prompts == ["No workspace yet. Start with the example workspace (clones DataKitchen/example-site "
                       "into ~/example-site)? [y/N] "]


def test_first_run_with_a_file_url_override_and_no_docs_folder(tmp_path, home_env, monkeypatch, capsys):
    """A file:// override is shown as is (no IndexError), and a clone with no docs/ folder still prints next:."""
    src, bare = tmp_path / "src2", tmp_path / "bare2.git"
    src.mkdir()
    (src / FILE).write_text("")
    sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(bare))
    sh(src, "git", "init", "-q", "-b", "main"); sh(src, "git", "add", "-A"); sh(src, "git", "commit", "-qm", "x")
    sh(src, "git", "push", "-q", str(bare), "main")
    monkeypatch.setenv("DOCKITCHEN_EXAMPLE_URL", f"file://{bare}")
    prompts = tty(monkeypatch, "y")
    code, out, err = run(capsys)
    assert code == 0, err
    assert f"clones file://{bare} into" in prompts[0]
    assert "next: cd ~/example-site && dockitchen status <doc>" in out and "(docs:" not in out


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


def test_skill_has_first_run_section():
    skill = (Path(__file__).parent.parent / "skills" / "dockitchen" / "SKILL.md").read_text()
    assert "\n## First run\n" in skill and "dockitchen clone example-site" in skill
