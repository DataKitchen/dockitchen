"""0.5.3 Task 6: `dockitchen start`, the one command a writer runs on a laptop. It makes ~/DocKitchen (the starter kit
as a git workspace, the state folder, server.yaml), starts the laptop server, and prints a one-time sign-in link.

The server tests run `dockitchen start --home <tmp> --no-browser` as a real child process with real git and the fake
model CLIs from conftest, and stop it the way a person does (Ctrl-C, which is SIGINT)."""
from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest
import yaml

from dockitchen import cli, portable, start_cmd, starter
from dockitchen.server import config

POSIX = pytest.mark.skipif(portable.WINDOWS, reason="POSIX signals and file modes")
LINE0 = re.compile(r"\ADocKitchen is running at http://127\.0\.0\.1:(\d+)/\Z")
LINK = re.compile(r"\AOpen this link to sign in \(it works once\): (http://127\.0\.0\.1:(\d+)/signin/launch\?t=(\S+))\Z")
STARTS: list[subprocess.Popen] = []


def _cmd(home: Path, *extra: str) -> list[str]:
    return [sys.executable, "-m", "dockitchen", "start", "--home", str(home), "--no-browser", *extra]


def _env(path: str | None = None) -> dict:
    env = dict(os.environ)
    env.pop("DOCKITCHEN_HOME", None)
    if path is not None:
        env["PATH"] = path
    return env


def start(home: Path, timeout: float = 240) -> tuple[subprocess.Popen, list[str]]:
    """`dockitchen start` in the background, until it printed its three lines."""
    kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if portable.WINDOWS else {}
    p = subprocess.Popen(_cmd(home), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                         env=_env(), **kw)
    STARTS.append(p)
    lines: list[str] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        line = p.stdout.readline()
        if not line:
            raise AssertionError(f"start exited {p.wait()}: {lines} {p.stderr.read()}")
        lines.append(line.rstrip("\n"))
        if lines[-1] == "Press Ctrl-C to stop it.":
            return p, lines
    raise AssertionError(f"start printed no ready lines within {timeout}s: {lines}")


def stop(p: subprocess.Popen) -> int:
    if p.poll() is None:
        p.send_signal(signal.CTRL_BREAK_EVENT if portable.WINDOWS else signal.SIGINT)
    try:
        return p.wait(timeout=60)
    except subprocess.TimeoutExpired:
        portable.kill_group(p)
        raise


@pytest.fixture(autouse=True)
def _stop_starts():
    yield
    while STARTS:
        p = STARTS.pop()
        try:
            stop(p)
        except Exception:      # noqa: BLE001 - best effort at teardown
            p.kill()
        for stream in (p.stdout, p.stderr):
            if stream:
                stream.close()


@pytest.fixture
def tmp_home(tmp_path):
    return tmp_path / "DocKitchen"


def port_of(lines: list[str]) -> int:
    return int(LINE0.match(lines[0]).group(1))


def link_of(lines: list[str]) -> str:
    return LINK.match(lines[1]).group(1)


def run_git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True, check=True).stdout.strip()


def signed_in_workspace(link: str) -> dict:
    """Follow the launch link (303 with a session cookie), then GET /api/workspace with that cookie."""
    port = int(re.search(r":(\d+)/", link).group(1))
    path = link.split(f":{port}", 1)[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
    r = conn.getresponse()
    r.read()
    assert r.status == 303, r.status
    cookies = "; ".join(v.split(";", 1)[0] for k, v in r.getheaders() if k.lower() == "set-cookie")
    conn.request("GET", "/api/workspace", headers={"Host": f"127.0.0.1:{port}", "Cookie": cookies})
    r = conn.getresponse()
    body = r.read().decode("utf-8")
    assert r.status == 200, (r.status, body)
    conn.close()
    return json.loads(body)


def serve_procs(config_file: Path) -> list[psutil.Process]:
    out = []
    for proc in psutil.process_iter(["cmdline"]):
        cmd = proc.info.get("cmdline") or []
        if "serve" in cmd and str(config_file) in cmd:
            out.append(proc)
    # Windows: a venv's python.exe is a launcher running the interpreter as its child, with the same command line
    pids = set()
    for proc in out:
        with contextlib.suppress(psutil.Error):
            pids.add(proc.ppid())
    return [proc for proc in out if proc.pid not in pids]


def postgres_of(state: Path) -> list[psutil.Process]:
    out = []
    for proc in psutil.process_iter(["cmdline"]):
        cmd = proc.info.get("cmdline") or []
        if cmd and "postgres" in Path(cmd[0]).name and any(str(state) in c for c in cmd):
            out.append(proc)
    return out


# --- with a server ----------------------------------------------------------------------------------------------

def test_first_start_makes_home_and_serves(tmp_home):
    p, lines = start(tmp_home)
    assert lines[0] == f"DocKitchen is running at http://127.0.0.1:{port_of(lines)}/"
    assert LINK.match(lines[1]) and lines[2] == "Press Ctrl-C to stop it." and len(lines) == 3
    assert (tmp_home / "workspace" / "dockitchen.workspace.yaml").is_file()
    if not portable.WINDOWS:
        assert stat.S_IMODE((tmp_home / "server.yaml").stat().st_mode) == 0o600
        assert stat.S_IMODE((tmp_home / ".state").stat().st_mode) == 0o700
    assert run_git(tmp_home / "workspace", "rev-list", "--count", "HEAD") == "1"
    assert run_git(tmp_home / "workspace", "config", "core.autocrlf") == "false"
    assert run_git(tmp_home / "workspace", "branch", "--show-current") == "main"
    assert run_git(tmp_home / "workspace", "status", "--porcelain") == ""
    saved = yaml.safe_load((tmp_home / "server.yaml").read_text(encoding="utf-8"))
    assert saved["budgets"] == {"api_monthly_usd": 10}
    assert saved["port"] == port_of(lines) and saved["laptop"] is True and saved["instance"] == "laptop"
    assert saved["code_approval"] == "ask" and saved["single_user"] is True and saved["host"] == "127.0.0.1"
    ws = signed_in_workspace(link_of(lines))
    assert ws["setup"] is True and ws["laptop"] is True
    # the link went to the terminal only: no file under the home holds the token
    token = LINK.match(lines[1]).group(3)
    for f in tmp_home.rglob("*"):
        if f.is_file() and "pgdata" not in f.parts:
            assert token.encode() not in f.read_bytes(), f
    assert stop(p) == 0


def test_second_start_only_opens_browser(tmp_home):
    p, lines = start(tmp_home)
    t0 = time.monotonic()
    r = subprocess.run(_cmd(tmp_home), capture_output=True, text=True, encoding="utf-8", env=_env(), timeout=60)
    assert r.returncode == 0, r.stderr
    assert time.monotonic() - t0 < 10
    out = r.stdout.splitlines()
    assert out[0] == lines[0]
    assert link_of(out) != link_of(lines)
    assert out[2] == "It runs in the terminal where you started it. Press Ctrl-C there to stop it."
    assert len(serve_procs(tmp_home / "server.yaml")) == 1
    assert signed_in_workspace(link_of(out))["setup"] is True       # the new link works (it replaced the old one)
    assert stop(p) == 0


def test_start_picks_next_port_when_saved_one_is_foreign(tmp_home):
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    held.listen(1)
    taken = held.getsockname()[1]
    try:
        tmp_home.mkdir(parents=True)
        (tmp_home / "server.yaml").write_text(
            start_cmd.config_text(tmp_home.resolve(), start_cmd.state_dir_for(tmp_home.resolve()), taken),
            encoding="utf-8")
        p, lines = start(tmp_home)
        port = port_of(lines)
        assert port != taken and port in start_cmd.PORTS
        assert yaml.safe_load((tmp_home / "server.yaml").read_text(encoding="utf-8"))["port"] == port
        assert stop(p) == 0
    finally:
        held.close()


def test_start_resumes_a_half_made_home(tmp_home):
    ws = tmp_home / "workspace"
    starter.copy_into(ws)
    (ws / "my-notes.md").write_text("mine\n", encoding="utf-8")
    p, lines = start(tmp_home)
    assert run_git(ws, "rev-list", "--count", "HEAD") == "1"
    assert (ws / "my-notes.md").read_text(encoding="utf-8") == "mine\n"
    assert signed_in_workspace(link_of(lines))["setup"] is True
    assert stop(p) == 0


def test_start_works_under_a_unicode_home_with_spaces(tmp_path):
    home = tmp_path / "Zoë Smith" / "DocKitchen"
    p, lines = start(home)
    assert run_git(home / "workspace", "rev-list", "--count", "HEAD") == "1"
    saved = yaml.safe_load((home / "server.yaml").read_text(encoding="utf-8"))
    assert saved["workspace"] == str((home / "workspace").resolve())
    assert signed_in_workspace(link_of(lines))["root"] == str((home / "workspace").resolve())
    assert stop(p) == 0


@POSIX
def test_ctrl_c_stops_server_and_postgres(tmp_home):
    p, lines = start(tmp_home)
    served = serve_procs(tmp_home / "server.yaml")
    assert len(served) == 1 and postgres_of(tmp_home / ".state")
    assert stop(p) == 0
    tail = p.stdout.read()
    assert "DocKitchen stopped." in tail
    assert not served[0].is_running()       # so the port is no longer ours (another test may take it at once)
    deadline = time.monotonic() + 10
    while postgres_of(tmp_home / ".state") and time.monotonic() < deadline:
        time.sleep(0.2)
    assert postgres_of(tmp_home / ".state") == []
    assert serve_procs(tmp_home / "server.yaml") == []


@POSIX
def test_terminal_hangup_stops_server_and_postgres(tmp_home):
    """Closing the terminal window: its pty goes away (every write now fails with EIO) and start gets SIGHUP. The
    server lives in its own session, so it hears nothing itself: start must stop it, and nothing may be left."""
    import pty
    import select
    master, slave = pty.openpty()
    p = subprocess.Popen(_cmd(tmp_home), stdin=slave, stdout=slave, stderr=slave, env=_env())
    STARTS.append(p)
    os.close(slave)
    seen, deadline = b"", time.monotonic() + 240
    while b"Press Ctrl-C to stop it." not in seen and time.monotonic() < deadline:
        if select.select([master], [], [], 1)[0]:
            try:
                seen += os.read(master, 4096)
            except OSError:
                break
    assert b"Press Ctrl-C to stop it." in seen, seen
    served = serve_procs(tmp_home / "server.yaml")
    assert len(served) == 1 and postgres_of(tmp_home / ".state")
    os.close(master)
    p.send_signal(signal.SIGHUP)
    assert p.wait(timeout=60) == 0
    assert not served[0].is_running()
    deadline = time.monotonic() + 10
    while postgres_of(tmp_home / ".state") and time.monotonic() < deadline:
        time.sleep(0.2)
    assert postgres_of(tmp_home / ".state") == []


def test_an_error_after_the_server_started_stops_it(tmp_home, monkeypatch):
    def boom(state, port):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(start_cmd, "_link", boom)
    assert start_cmd.main(["--home", str(tmp_home), "--no-browser"]) == 1
    # Windows: start waits on the venv's python.exe launcher; the interpreter under it may still be ending for a moment
    # when main returns (seen as a leftover whose status is already 'terminated'). Give it that moment.
    _, alive = psutil.wait_procs(serve_procs(tmp_home / "server.yaml"), timeout=10)
    assert alive == []
    deadline = time.monotonic() + 10
    while postgres_of(tmp_home / ".state") and time.monotonic() < deadline:
        time.sleep(0.2)
    assert postgres_of(tmp_home / ".state") == []


def test_stray_server_variables_do_not_reach_the_server(tmp_home, tmp_path, monkeypatch):
    """A team server's settings left in the shell must not move the laptop server: server.yaml decides."""
    elsewhere = tmp_path / "elsewhere"
    monkeypatch.setenv("DOCKITCHEN_SERVER_PORT", "1")
    monkeypatch.setenv("DOCKITCHEN_SERVER_STATE_DIR", str(elsewhere))
    monkeypatch.setenv("DOCKITCHEN_SERVER_LAPTOP", "0")
    p, lines = start(tmp_home)
    assert port_of(lines) in start_cmd.PORTS
    assert signed_in_workspace(link_of(lines))["setup"] is True       # the token and the server share one state dir
    assert not elsewhere.exists()
    assert stop(p) == 0


def test_child_env_drops_server_variables(monkeypatch):
    monkeypatch.setenv("DOCKITCHEN_SERVER_PORT", "1")
    monkeypatch.setenv("DOCKITCHEN_SERVER_TOKEN_KEY", "x" * 43)
    monkeypatch.setenv("DOCKITCHEN_LAPTOP_UNRELATED", "kept")
    env = start_cmd.child_env()
    assert not [k for k in env if k.startswith(config.ENV_PREFIX)]
    assert env["DOCKITCHEN_LAPTOP_UNRELATED"] == "kept" and env["PATH"] == os.environ["PATH"]


def test_the_server_child_dies_with_start(monkeypatch, tmp_path):
    """Windows: the job object kills the tree when start ends in any way (KILL_ON_JOB_CLOSE)."""
    seen = {}

    class Fake:
        stdout = __import__("io").BytesIO(b"")

    def spy(argv, **kw):
        seen.update(kw)
        return Fake()
    monkeypatch.setattr(portable, "popen_group", spy)
    start_cmd.Child(tmp_path / "server.yaml", tmp_path, 8765)
    assert seen["kill_on_close"] is True
    assert not [k for k in seen["env"] if k.startswith(config.ENV_PREFIX)]


@pytest.mark.skipif(not portable.WINDOWS, reason="Windows job objects")
def test_windows_job_object_kills_on_close():
    proc = portable.popen_group([sys.executable, "-c", "import time; time.sleep(30)"], kill_on_close=True)
    try:
        assert portable.job_kills_on_close(proc)
    finally:
        portable.kill_group(proc)
    plain = portable.popen_group([sys.executable, "-c", "pass"])
    try:
        assert not portable.job_kills_on_close(plain)       # other callers keep 0.5.2's behaviour
    finally:
        portable.kill_group(plain)


# --- without a server -------------------------------------------------------------------------------------------

def test_start_refuses_a_foreign_workspace_folder(tmp_home):
    ws = tmp_home / "workspace"
    ws.mkdir(parents=True)
    (ws / "taxes-2025.txt").write_text("mine\n", encoding="utf-8")
    r = subprocess.run(_cmd(tmp_home), capture_output=True, text=True, encoding="utf-8", env=_env(), timeout=60)
    assert r.returncode == 2
    assert r.stderr.strip() == (f"{ws.resolve()} is not a DocKitchen workspace. Move it aside, then run dockitchen "
                                "start again.")
    assert sorted(p.name for p in ws.iterdir()) == ["taxes-2025.txt"]


def test_start_finishes_an_interrupted_starter_copy(tmp_path, monkeypatch):
    """A first copy cut short before the workspace file: the missing starter files are added, then one commit."""
    full = tmp_path / "full"
    starter.copy_into(full)
    ws = tmp_path / "ws"
    some = sorted(p for p in full.rglob("*") if p.is_file() and p.name != start_cmd.WORKSPACE_FILE)[:2]
    for f in some:
        (ws / f.relative_to(full)).parent.mkdir(parents=True, exist_ok=True)
        (ws / f.relative_to(full)).write_bytes(f.read_bytes())
    start_cmd.make_workspace(ws)
    assert (ws / start_cmd.WORKSPACE_FILE).is_file()
    assert run_git(ws, "rev-list", "--count", "HEAD") == "1"
    assert run_git(ws, "status", "--porcelain") == ""


def test_start_without_git_says_so_plainly(tmp_home, tmp_path):
    nobin = tmp_path / "nobin"         # python is run by its full path; nothing else is on PATH, git included
    nobin.mkdir()
    r = subprocess.run(_cmd(tmp_home), capture_output=True, text=True, encoding="utf-8", env=_env(str(nobin)),
                       timeout=60)
    assert r.returncode == 2 and "DocKitchen needs Git" in r.stdout + r.stderr
    assert "Traceback" not in r.stderr and "FileNotFoundError" not in r.stderr
    assert not (tmp_home / "workspace").exists()


def _fake_git(monkeypatch, *, system, git="/usr/local/bin/git", version="git version 2.43.0", xcode=0):
    calls = []

    def run(args, **kw):
        calls.append(list(args))
        if args[0] == "xcode-select":
            return subprocess.CompletedProcess(args, xcode, "", "")
        return subprocess.CompletedProcess(args, 0, version + "\n", "")
    monkeypatch.setattr(start_cmd.platform, "system", lambda: system)
    monkeypatch.setattr(start_cmd.shutil, "which", lambda name: git if name == "git" else None)
    monkeypatch.setattr(start_cmd.subprocess, "run", run)
    return calls


def test_git_problem_messages_per_system(monkeypatch):
    calls = _fake_git(monkeypatch, system="Darwin", git="/usr/bin/git", xcode=1)
    assert start_cmd.git_problem() == (
        "DocKitchen needs Git, which comes with Apple's developer tools. Run: xcode-select --install (about 5 to "
        "15 minutes), then run dockitchen start again.")
    assert calls == [["xcode-select", "-p"]]          # the shim is never run: no dialog
    _fake_git(monkeypatch, system="Darwin", git=None, xcode=1)
    assert start_cmd.git_problem().startswith("DocKitchen needs Git, which comes with Apple's developer tools.")
    _fake_git(monkeypatch, system="Windows", git=None)
    assert start_cmd.git_problem() == ("DocKitchen needs Git. Run the install line again (it brings its own Git), "
                                       "then run dockitchen start again.")
    _fake_git(monkeypatch, system="Linux", git=None)
    assert start_cmd.git_problem() == ("DocKitchen needs Git. Install it (for example: sudo apt install git), then "
                                       "run dockitchen start again.")
    _fake_git(monkeypatch, system="Linux", version="git version 2.20.1")
    assert start_cmd.git_problem() == ("DocKitchen needs Git 2.30 or newer; this computer has 2.20.1. Install it "
                                       "(for example: sudo apt install git), then run dockitchen start again.")
    _fake_git(monkeypatch, system="Windows", version="git version 2.29.2.windows.1")
    assert start_cmd.git_problem().startswith("DocKitchen needs Git 2.30 or newer; this computer has 2.29.2. Run "
                                              "the install line again")
    _fake_git(monkeypatch, system="Darwin", git="/usr/bin/git", xcode=0)
    assert start_cmd.git_problem() is None
    _fake_git(monkeypatch, system="Linux", version="git version 2.30.0")
    assert start_cmd.git_problem() is None


def test_serve_in_laptop_mode_refuses_missing_git(tmp_path, monkeypatch):
    f = tmp_path / "server.yaml"
    f.write_text(start_cmd.config_text(tmp_path / "home", tmp_path / "state", 8765), encoding="utf-8")
    cfg = config.load(argparse.Namespace(config=str(f)), {})
    message = "DocKitchen needs Git. Install it (for example: sudo apt install git), then run dockitchen start again."
    monkeypatch.setattr(start_cmd, "git_problem", lambda: message)
    with pytest.raises(ValueError) as e:
        config.validate(cfg)
    assert str(e.value) == message
    # a server that is not in laptop mode never asks
    plain = config.load(argparse.Namespace(config=None), {"DOCKITCHEN_SERVER_SINGLE_USER": "1",
                                                          "DOCKITCHEN_SERVER_STATE_DIR": str(tmp_path / "s2"),
                                                          "DOCKITCHEN_SERVER_WORKSPACE": str(tmp_path / "w2")})
    config.validate(plain)


def test_bare_dockitchen_points_at_start(capsys):
    assert cli.main([]) == 0
    out = capsys.readouterr().out
    assert "usage:" in out and out.rstrip().endswith("No workspace yet: run dockitchen start")


def test_start_is_a_command():
    assert cli.FORWARDING["start"] == ("start_cmd", "open DocKitchen on this computer: makes ~/DocKitchen the first "
                                                    "time, then starts it and opens your browser")
    assert "start" in cli.NO_REQUIRES_CHECK
    assert start_cmd.INSTANCE == "laptop" and start_cmd.PORTS == range(8765, 8800) and start_cmd.READY_TIMEOUT_S == 180


# --- 0.7.2: the default home on a disk that ignores letter case ---------------------------------------------------

def _start_in_process(home: Path, capsys, monkeypatch) -> tuple[int, str]:
    def no_server(*_a, **_k):
        raise AssertionError("start went on to serve")
    monkeypatch.setattr(start_cmd, "serve", no_server)        # a refusal never gets this far; never start a server
    monkeypatch.setattr(start_cmd, "running", lambda state: False)
    code = start_cmd.main(["--home", str(home), "--no-browser"])
    return code, capsys.readouterr().err


def test_start_refuses_a_home_that_holds_a_server_install(tmp_path, capsys, monkeypatch):
    """A personal server keeps ~/dockitchen/personal (its config, state, workspace): start never mixes into it."""
    home = tmp_path / "DocKitchen"
    (home / "personal").mkdir(parents=True)
    (home / "personal" / "config.yaml").write_text("instance: personal\nport: 8770\n", encoding="utf-8")
    code, err = _start_in_process(home, capsys, monkeypatch)
    assert code == 2
    assert str(home.resolve()) in err and "not a dockitchen start folder" in err
    assert "--home" in err and "DOCKITCHEN_HOME" in err
    assert sorted(p.name for p in home.iterdir()) == ["personal"]        # nothing written


def test_start_names_the_other_cased_folder(tmp_path, capsys, monkeypatch):
    """On case-insensitive macOS ~/DocKitchen *is* ~/dockitchen. Simulated: the folder's name on disk differs in case,
    whatever this test machine's disk does."""
    home = tmp_path / "DocKitchen"
    (home / "personal").mkdir(parents=True)
    monkeypatch.setattr(start_cmd, "_disk_name", lambda p: "dockitchen" if p.name == "DocKitchen" else p.name)
    code, err = _start_in_process(home, capsys, monkeypatch)
    assert code == 2
    assert f"same folder as {home.resolve().parent / 'dockitchen'}" in err
    assert "letter case" in err


def test_start_refuses_a_home_whose_server_yaml_is_not_a_laptop_one(tmp_path, capsys, monkeypatch):
    home = tmp_path / "DocKitchen"
    home.mkdir()
    (home / "server.yaml").write_text("instance: team\nport: 8080\n", encoding="utf-8")
    code, err = _start_in_process(home, capsys, monkeypatch)
    assert code == 2 and "not a dockitchen start folder" in err
    assert "server.yaml there is not a dockitchen start config" in err and "already holds" not in err


def test_start_says_an_unreadable_server_yaml_is_not_its_config(tmp_path):
    home = tmp_path / "DocKitchen"
    home.mkdir()
    (home / "server.yaml").write_text("instance: [unclosed\n", encoding="utf-8")
    assert "server.yaml there is not a dockitchen start config" in start_cmd.home_problem(home)


@pytest.mark.parametrize("layout", ["missing", "empty", "half", "half-tmp", "done", "done-plus"])
def test_start_homes_that_are_fine(tmp_path, layout):
    """The first run, a run cut short (state and workspace but no server.yaml yet), and a made home, even one the
    writer has put files of their own next to, are all start's."""
    home = tmp_path / "DocKitchen"
    if layout != "missing":
        home.mkdir()
    if layout in ("half", "half-tmp", "done", "done-plus"):
        (home / ".state").mkdir()
        (home / "workspace").mkdir()
        (home / ".DS_Store").write_bytes(b"")
    if layout == "half-tmp":        # a first run killed while it wrote server.yaml
        (home / ".server.yaml.4242.tmp").write_text("instance: personal\n", encoding="utf-8")
    if layout in ("done", "done-plus"):
        (home / "server.yaml").write_text(start_cmd.config_text(home, home / ".state", 8765), encoding="utf-8")
    if layout == "done-plus":
        (home / "notes.txt").write_text("mine\n", encoding="utf-8")
    assert start_cmd.home_problem(home) is None
