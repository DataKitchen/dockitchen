"""0.5.3 Task 5: the one-line installers (install/install.sh, install/install.ps1).

Each runs with a PATH of stubs only: a fake `uv` that records its argv, and fakes for `uname`, `xcode-select`, `git`
and `dockitchen` as a test needs them. Nothing here downloads anything or installs anything for real. The PowerShell
tests run only where `pwsh` is installed (the Windows CI runner has it)."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import dockitchen

ROOT = Path(__file__).resolve().parent.parent
SH_PATH = ROOT / "install" / "install.sh"
PS1_PATH = ROOT / "install" / "install.ps1"
SH = SH_PATH.read_text(encoding="utf-8")
PS1 = PS1_PATH.read_text(encoding="utf-8")
WINDOWS = sys.platform == "win32"
PWSH = shutil.which("pwsh")
posix = pytest.mark.skipif(WINDOWS, reason="install.sh is for macOS and Linux")
needs_pwsh = pytest.mark.skipif(PWSH is None, reason="needs pwsh (PowerShell 7)")

INSTALL_ARGV = ["tool", "install", "--upgrade", "--python", "3.12",
                f"dockitchen[anthropic,litellm]=={dockitchen.__version__}"]
MISMATCH = "The Git download did not match what DocKitchen expected. Nothing was installed."

FAKE_UV = """\
import json, os, sys
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
"""


def _fake(bindir: Path, name: str, sh_body: str | None = None, py_body: str | None = None) -> Path:
    """A stub program `name` in `bindir`: a shell script, or a Python script (with a .cmd wrapper on Windows)."""
    bindir.mkdir(parents=True, exist_ok=True)
    if py_body is not None:
        script = bindir / f"{name}.py"
        script.write_text(py_body, encoding="utf-8")
        if WINDOWS:
            path = bindir / f"{name}.cmd"
            path.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
            return path
        path = bindir / name
        path.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{script}' \"$@\"\n", encoding="utf-8")
    else:
        path = bindir / name
        path.write_text("#!/bin/sh\n" + sh_body, encoding="utf-8")
    path.chmod(0o755)
    return path


def fake_uv_calls(tmp_path: Path) -> list[list[str]]:
    log = tmp_path / "uv.log"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def xcode_select_calls(tmp_path: Path) -> list[list[str]]:
    log = tmp_path / "xcode.log"
    return [line.split("\t")[:-1] for line in log.read_text().splitlines()] if log.exists() else []


def _stub_bin(tmp_path: Path, *, uname="Darwin", xcode_select_ready_after=0, git=True, git_version="2.39.5",
              uv=True, dockitchen_on_path=True) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for tool in ("sleep", "sh"):
        os.symlink(shutil.which(tool), bindir / tool)
    _fake(bindir, "uname", f"echo {uname}\n")
    # xcode-select: `-p` fails until it has been asked `xcode_select_ready_after` times, then prints a path
    _fake(bindir, "xcode-select", f"""\
printf '%s\\t' "$@" >> '{tmp_path / "xcode.log"}'; printf '\\n' >> '{tmp_path / "xcode.log"}'
[ "$1" = "-p" ] || exit 0
n=$(/bin/cat '{tmp_path / "xcode.count"}' 2>/dev/null || echo 0)
echo $((n + 1)) > '{tmp_path / "xcode.count"}'
[ "$n" -ge {xcode_select_ready_after} ] || exit 2
echo /Library/Developer/CommandLineTools
""")
    if git:
        _fake(bindir, "git", f"echo 'git version {git_version}'\n")
    if uv:
        _fake(bindir, "uv", py_body=FAKE_UV)
    if dockitchen_on_path:
        _fake(bindir, "dockitchen", "exit 0\n")
    return bindir


def run_sh(tmp_path: Path, *, check=True, poll_seconds=0, **stubs) -> subprocess.CompletedProcess:
    bindir = _stub_bin(tmp_path, **stubs)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {"PATH": str(bindir), "HOME": str(home), "FAKE_LOG": str(tmp_path / "uv.log"),
           "DOCKITCHEN_POLL_SECONDS": str(poll_seconds)}
    r = subprocess.run(["/bin/sh", str(SH_PATH)], env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if check:
        assert r.returncode == 0, r.stdout + r.stderr
    return r


def run_sh_with_fake_uv(tmp_path: Path, dockitchen_on_path=True) -> str:
    return run_sh(tmp_path, uname="Linux", dockitchen_on_path=dockitchen_on_path).stdout


# -- versions and syntax ------------------------------------------------------------------------------------------------

def test_installer_versions_match_package():
    assert re.search(r'^DOCKITCHEN_VERSION="([^"]+)"$', SH, re.M)[1] == dockitchen.__version__
    assert re.search(r'^\$DockitchenVersion = "([^"]+)"$', PS1, re.M)[1] == dockitchen.__version__
    assert len(re.findall(r"^DOCKITCHEN_VERSION=", SH, re.M)) == 1
    assert len(re.findall(r"^\$DockitchenVersion = ", PS1, re.M)) == 1


@posix
def test_install_sh_is_posix_sh():
    assert subprocess.run(["sh", "-n", str(SH_PATH)]).returncode == 0
    assert SH.startswith("#!/bin/sh\n") and re.search(r"^\s*set -eu$", SH, re.M)
    if shutil.which("dash"):
        assert subprocess.run(["dash", "-n", str(SH_PATH)]).returncode == 0


def test_installers_copy_is_plain():
    for text in (SH, PS1):
        assert "\u2014" not in text and not re.search(r"datakitchen(?!/dockitchen)", text, re.I)


# -- install.sh ---------------------------------------------------------------------------------------------------------

@posix
def test_install_sh_runs_uv_tool_install_with_extras(tmp_path):
    out = run_sh_with_fake_uv(tmp_path, dockitchen_on_path=True)
    assert fake_uv_calls(tmp_path)[-1] == INSTALL_ARGV
    assert ["tool", "update-shell"] not in fake_uv_calls(tmp_path)
    assert out.strip().splitlines()[-1] == "Now run: dockitchen start"


@posix
def test_install_sh_rerun_is_an_upgrade(tmp_path):
    first = run_sh_with_fake_uv(tmp_path)
    shutil.rmtree(tmp_path / "bin")
    second = run_sh_with_fake_uv(tmp_path)
    assert fake_uv_calls(tmp_path) == [INSTALL_ARGV, INSTALL_ARGV]
    assert first.splitlines()[-1] == second.splitlines()[-1] == "Now run: dockitchen start"


@posix
def test_install_sh_new_terminal_hint_when_not_on_path(tmp_path):
    out = run_sh_with_fake_uv(tmp_path, dockitchen_on_path=False)
    assert fake_uv_calls(tmp_path) == [INSTALL_ARGV, ["tool", "update-shell"]]
    assert out.strip().splitlines()[-1] == "Open a new terminal, then run: dockitchen start"


@posix
def test_install_sh_installs_uv_when_missing(tmp_path):
    """No uv: uv's own installer runs (here a fake curl serves a script that puts the fake uv and its tools in
    ~/.local/bin), that folder is on this run's PATH for the install, and since it is not on your terminal's PATH
    yet, the script runs `uv tool update-shell` and says to open a new terminal."""
    src = tmp_path / "uvsrc"
    _fake(src, "uv", py_body=FAKE_UV)
    _fake(src, "dockitchen", "exit 0\n")         # uv tool's bin folder is the same ~/.local/bin
    _fake(tmp_path / "bin", "curl", f"""\
case "$*" in *https://astral.sh/uv/install.sh*) ;; *) exit 9 ;; esac
case "$*" in *"--proto =https"*) ;; *) exit 8 ;; esac
echo '/bin/mkdir -p "$HOME/.local/bin" && /bin/cp "{src}"/* "$HOME/.local/bin/"'
""")
    out = run_sh(tmp_path, uname="Linux", uv=False, dockitchen_on_path=False).stdout
    assert (tmp_path / "home" / ".local" / "bin" / "uv").exists()
    assert fake_uv_calls(tmp_path) == [INSTALL_ARGV, ["tool", "update-shell"]]
    assert out.splitlines()[-1] == "Open a new terminal, then run: dockitchen start"


@posix
def test_install_sh_points_git_bash_to_powershell(tmp_path):
    r = run_sh(tmp_path, uname="MINGW64_NT-10.0", check=False)
    assert r.returncode == 1 and "install.ps1" in r.stdout and not fake_uv_calls(tmp_path)


@posix
def test_install_sh_mac_without_devtools_installs_them_first(tmp_path):
    out = run_sh(tmp_path, uname="Darwin", xcode_select_ready_after=1, git=False, poll_seconds=0).stdout
    assert ("Installing Apple's developer tools, which include Git. A window will ask you to confirm. This takes about"
            " 5 to 15 minutes.") in out
    assert xcode_select_calls(tmp_path)[:3] == [["-p"], ["--install"], ["-p"]]
    assert fake_uv_calls(tmp_path) == [INSTALL_ARGV]         # went on to install after the tools arrived


@posix
def test_install_sh_mac_with_devtools_asks_nothing(tmp_path):
    out = run_sh(tmp_path, uname="Darwin", xcode_select_ready_after=0, git=False).stdout
    assert xcode_select_calls(tmp_path) == [["-p"]]
    assert "developer tools" not in out and fake_uv_calls(tmp_path) == [INSTALL_ARGV]


@posix
def test_install_sh_mac_gives_up_after_the_wait(tmp_path):
    r = run_sh(tmp_path, uname="Darwin", xcode_select_ready_after=10_000, git=False, check=False)
    assert r.returncode == 1
    assert r.stdout.strip().splitlines()[-1] == ("The developer tools are not installed yet. When they are, run this"
                                                 " line again.")
    assert xcode_select_calls(tmp_path).count(["-p"]) == 1 + 270       # every 10 s for 45 minutes
    assert not fake_uv_calls(tmp_path)


@posix
def test_install_sh_linux_without_git_stops_with_hint(tmp_path):
    r = run_sh(tmp_path, uname="Linux", git=False, check=False)
    assert r.returncode == 1 and "sudo apt install git" in r.stdout and not fake_uv_calls(tmp_path)
    assert "DocKitchen needs Git. Install it, then run this line again:" in r.stdout
    for line in ("  Debian/Ubuntu: sudo apt install git", "  Fedora: sudo dnf install git", "  Arch: sudo pacman -S git"):
        assert line in r.stdout.splitlines()
    assert not xcode_select_calls(tmp_path)


@posix
def test_install_sh_linux_with_an_old_git_stops_with_hint(tmp_path):
    r = run_sh(tmp_path, uname="Linux", git_version="2.25.1", check=False)
    assert r.returncode == 1 and "2.30" in r.stdout and "sudo apt install git" in r.stdout
    assert not fake_uv_calls(tmp_path)


# -- install.ps1 --------------------------------------------------------------------------------------------------------

def test_install_ps1_pins_mingit():
    assert re.search(r'\$MinGitVersion = "\d+\.\d+\.\d+"', PS1)
    assert len(re.findall(r'"[0-9a-f]{64}"', PS1)) == 2 and "git-for-windows/git/releases/download/" in PS1
    assert re.search(r'\$MinGitSha256 = @\{\s*"64-bit" = "[0-9a-f]{64}";\s*"arm64" = "[0-9a-f]{64}"\s*\}', PS1)
    assert '$env:LOCALAPPDATA\\DocKitchen' in PS1


def test_install_ps1_never_changes_the_saved_path():
    assert "SetEnvironmentVariable" not in PS1 and "setx" not in PS1.lower()


def make_zip(tmp_path: Path, *members: str) -> Path:
    path = tmp_path / "MinGit-test.zip"
    with zipfile.ZipFile(path, "w") as z:
        for m in members:
            z.writestr(m, "")
    return path


def _user_path() -> str | None:
    if not WINDOWS:
        return None
    return subprocess.run([PWSH, "-NoProfile", "-c", "[Environment]::GetEnvironmentVariable('Path','User')"],
                          capture_output=True, text=True).stdout


def run_ps1(tmp_path: Path, *, mingit_zip: Path, sha: str, git=False, git_version="2.45.1.windows.1",
            dockitchen_on_path=True, uv=True, extra_env=None) -> subprocess.CompletedProcess:
    bindir = tmp_path / "bin"
    if uv:
        _fake(bindir, "uv", py_body=FAKE_UV)
    if git:
        _fake(bindir, "git", py_body=f"print('git version {git_version}')\n")
    if dockitchen_on_path:
        _fake(bindir, "dockitchen", py_body="")
    env = {**os.environ, "PATH": str(bindir), "FAKE_LOG": str(tmp_path / "uv.log"),
           "DOCKITCHEN_INSTALL_DIR": str(tmp_path / "inst"),
           "DOCKITCHEN_MINGIT_URL": mingit_zip.as_uri(), "DOCKITCHEN_MINGIT_SHA256": sha, **(extra_env or {})}
    before = _user_path()
    r = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(PS1_PATH)],
                       env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    r.user_path_changed = before != _user_path()
    return r


@needs_pwsh
def test_install_ps1_parses():
    r = subprocess.run([PWSH, "-NoProfile", "-c",
                        f"[scriptblock]::Create((Get-Content -Raw -LiteralPath '{PS1_PATH}')) | Out-Null"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


@needs_pwsh
def test_install_ps1_fetches_pinned_mingit_when_git_missing(tmp_path):
    z = make_zip(tmp_path, "cmd/git.exe", "mingw64/bin/git.exe")
    r = run_ps1(tmp_path, git=False, mingit_zip=z, sha=hashlib.sha256(z.read_bytes()).hexdigest())
    assert r.returncode == 0, r.stdout + r.stderr
    assert (tmp_path / "inst" / "MinGit" / "cmd" / "git.exe").exists() and fake_uv_calls(tmp_path) == [INSTALL_ARGV]
    assert (tmp_path / "inst" / "MinGit" / "VERSION").read_text().strip()
    assert not r.user_path_changed
    assert r.stdout.strip().splitlines()[-1] == "Now run: dockitchen start"


@needs_pwsh
def test_install_ps1_refuses_a_mismatched_mingit(tmp_path):
    z = make_zip(tmp_path, "cmd/git.exe")
    r = run_ps1(tmp_path, git=False, mingit_zip=z, sha="0" * 64)
    assert r.returncode == 1
    assert MISMATCH in r.stdout
    assert not (tmp_path / "inst" / "MinGit").exists() and not fake_uv_calls(tmp_path)


@needs_pwsh
def test_install_ps1_replaces_an_older_mingit(tmp_path):
    old = tmp_path / "inst" / "MinGit"
    (old / "cmd").mkdir(parents=True)
    (old / "cmd" / "git.exe").write_text("old")
    (old / "stale.txt").write_text("")
    (old / "VERSION").write_text("2.40.0.windows.1\n")
    z = make_zip(tmp_path, "cmd/git.exe")
    r = run_ps1(tmp_path, git=False, mingit_zip=z, sha=hashlib.sha256(z.read_bytes()).hexdigest())
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (old / "stale.txt").exists() and (old / "cmd" / "git.exe").read_text() == ""


@needs_pwsh
def test_install_ps1_uses_a_new_enough_git(tmp_path):
    z = make_zip(tmp_path, "cmd/git.exe")
    r = run_ps1(tmp_path, git=True, mingit_zip=z, sha="0" * 64)     # a wrong hash would fail, if it downloaded
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (tmp_path / "inst" / "MinGit").exists() and fake_uv_calls(tmp_path) == [INSTALL_ARGV]


@needs_pwsh
def test_install_ps1_brings_mingit_when_git_is_too_old(tmp_path):
    z = make_zip(tmp_path, "cmd/git.exe")
    r = run_ps1(tmp_path, git=True, git_version="2.29.0.windows.1", mingit_zip=z,
                sha=hashlib.sha256(z.read_bytes()).hexdigest())
    assert r.returncode == 0, r.stdout + r.stderr
    assert (tmp_path / "inst" / "MinGit" / "cmd" / "git.exe").exists()


@needs_pwsh
def test_install_ps1_new_terminal_hint_when_not_on_path(tmp_path):
    z = make_zip(tmp_path, "cmd/git.exe")
    r = run_ps1(tmp_path, git=True, mingit_zip=z, sha="0" * 64, dockitchen_on_path=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert fake_uv_calls(tmp_path) == [INSTALL_ARGV, ["tool", "update-shell"]]
    assert r.stdout.strip().splitlines()[-1] == "Open a new terminal, then run: dockitchen start"


@needs_pwsh
def test_install_ps1_installs_uv_when_missing(tmp_path):
    """No uv: uv's installer runs (a fake `powershell` copies the fake uv and dockitchen into ~/.local/bin). That
    folder is only on this run's PATH, so the script runs `uv tool update-shell` and says to open a new terminal."""
    src = tmp_path / "uvsrc"
    _fake(src, "uv", py_body=FAKE_UV)
    _fake(src, "dockitchen", py_body="")
    _fake(tmp_path / "bin", "powershell", py_body=f"""\
import os, shutil, sys
assert "https://astral.sh/uv/install.ps1" in " ".join(sys.argv), sys.argv
dst = os.path.join(os.environ["USERPROFILE"], ".local", "bin")
os.makedirs(dst, exist_ok=True)
for f in os.listdir({str(src)!r}):
    shutil.copy2(os.path.join({str(src)!r}, f), dst)
""")
    home = tmp_path / "home"
    home.mkdir()
    z = make_zip(tmp_path, "cmd/git.exe")
    r = run_ps1(tmp_path, git=True, mingit_zip=z, sha="0" * 64, dockitchen_on_path=False, uv=False,
                extra_env={"USERPROFILE": str(home)})
    assert r.returncode == 0, r.stdout + r.stderr
    assert fake_uv_calls(tmp_path) == [INSTALL_ARGV, ["tool", "update-shell"]]
    assert r.stdout.strip().splitlines()[-1] == "Open a new terminal, then run: dockitchen start"
