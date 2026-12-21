"""0.5.3 Task 5: the MinGit that install.ps1 puts in DocKitchen's own folder goes on DocKitchen's own PATH."""
import os
import shutil

from dockitchen import portable


def _mingit(base):
    cmd = base / "MinGit" / "cmd"
    cmd.mkdir(parents=True)
    (cmd / "git.exe").write_text("")
    return cmd


def test_bundled_git_put_on_path_on_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(portable, "WINDOWS", True)
    monkeypatch.setenv("DOCKITCHEN_INSTALL_DIR", str(tmp_path))
    monkeypatch.setenv("PATH", os.pathsep.join(["/somewhere/else", "/usr/bin"]))
    cmd = _mingit(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda n, **k: None)
    assert portable.bundled_git_dir() == cmd
    portable.ensure_git_on_path()
    assert os.environ["PATH"].split(os.pathsep)[0] == str(cmd)
    portable.ensure_git_on_path()       # twice is the same as once
    assert os.environ["PATH"].split(os.pathsep).count(str(cmd)) == 1


def test_bundled_git_defaults_to_local_app_data(monkeypatch, tmp_path):
    monkeypatch.setattr(portable, "WINDOWS", True)
    monkeypatch.delenv("DOCKITCHEN_INSTALL_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cmd = _mingit(tmp_path / "DocKitchen")
    assert portable.bundled_git_dir() == cmd
    monkeypatch.delenv("LOCALAPPDATA")
    assert portable.bundled_git_dir() is None


def test_bundled_git_ignored_when_git_on_path_or_not_windows(monkeypatch, tmp_path):
    monkeypatch.setenv("DOCKITCHEN_INSTALL_DIR", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin")
    cmd = _mingit(tmp_path)
    # a Git on PATH wins: nothing changes
    monkeypatch.setattr(portable, "WINDOWS", True)
    monkeypatch.setattr(shutil, "which", lambda n, **k: "/usr/bin/git")
    portable.ensure_git_on_path()
    assert os.environ["PATH"] == "/usr/bin"
    # not Windows: never a bundled Git, even with the folder there
    monkeypatch.setattr(portable, "WINDOWS", False)
    monkeypatch.setattr(shutil, "which", lambda n, **k: None)
    assert portable.bundled_git_dir() is None
    portable.ensure_git_on_path()
    assert os.environ["PATH"] == "/usr/bin"
    # Windows without git.exe in the folder: None
    monkeypatch.setattr(portable, "WINDOWS", True)
    (cmd / "git.exe").unlink()
    assert portable.bundled_git_dir() is None
    portable.ensure_git_on_path()
    assert os.environ["PATH"] == "/usr/bin"


def test_cli_main_puts_bundled_git_on_path_first(monkeypatch):
    from dockitchen import cli
    calls = []
    monkeypatch.setattr(portable, "ensure_git_on_path", lambda: calls.append("git"))
    monkeypatch.setattr(portable, "utf8_rerun", lambda argv: calls.append("utf8") or 0)
    assert cli.main(["--version"]) == 0
    assert calls == ["git", "utf8"]
