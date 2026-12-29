"""`dockitchen start`: DocKitchen on this computer, in one command.

The first time it makes a home folder (`~/DocKitchen`, or `--home`, or `$DOCKITCHEN_HOME`):

    workspace/      the starter kit, a git repo with one commit
    .state/         the server's state (database, keys, secrets.env, the launch token's hash)
    server.yaml     the laptop server's config (0600)

Then, every time, it starts `dockitchen serve --config server.yaml` as a child, waits until it answers, mints a
one-time sign-in link (server/laptop.py), opens the browser on it and prints it. Ctrl-C stops the server. When this
home's server is already running, a second `dockitchen start` only prints and opens a fresh link.

The launch link goes to this terminal and the browser only: never to a file or a log (the server's access log drops
every query string). On Windows the state folder lives in `%LOCALAPPDATA%`, inside the user profile, because there
is no 0600 there: the profile's ACL is what keeps secrets.env private.
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import hashlib
import io
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

INSTANCE = "laptop"
PORTS = range(8765, 8800)
READY_TIMEOUT_S = 180
STOP_WAIT_S = 15
GIT_FLOOR = (2, 30)
WORKSPACE_FILE = "dockitchen.workspace.yaml"
FIRST_COMMIT = "Start a DocKitchen workspace"
SPAWN_TRIES = 3

_MAC_ADVICE = "Run: xcode-select --install (about 5 to 15 minutes), then run dockitchen start again."
_WINDOWS_ADVICE = "Run the install line again (it brings its own Git), then run dockitchen start again."
_LINUX_ADVICE = "Install it (for example: sudo apt install git), then run dockitchen start again."
_MISSING = {
    "Darwin": f"DocKitchen needs Git, which comes with Apple's developer tools. {_MAC_ADVICE}",
    "Windows": f"DocKitchen needs Git. {_WINDOWS_ADVICE}",
    "Linux": f"DocKitchen needs Git. {_LINUX_ADVICE}",
}
_ADVICE = {"Darwin": _MAC_ADVICE, "Windows": _WINDOWS_ADVICE, "Linux": _LINUX_ADVICE}


def _system() -> str:
    s = platform.system()
    return s if s in ("Darwin", "Windows") else "Linux"


def _mac_tools_present() -> bool:
    """Are Apple's developer tools installed? `xcode-select -p` answers without the install dialog that running the
    `/usr/bin/git` shim would pop up."""
    try:
        return subprocess.run(["xcode-select", "-p"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def git_problem() -> str | None:
    """None when a `git` at or above 2.30 runs here; otherwise the plain message for this system."""
    system = _system()
    git = shutil.which("git")
    if system == "Darwin" and (git is None or git == "/usr/bin/git" or os.path.realpath(git) == "/usr/bin/git") \
            and not _mac_tools_present():
        return _MISSING[system]             # never run the shim: it would open Apple's install dialog
    if git is None:
        return _MISSING[system]
    try:
        p = subprocess.run([git, "--version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return _MISSING[system]
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", p.stdout or "")
    if p.returncode != 0 or not m:
        return _MISSING[system]
    if (int(m.group(1)), int(m.group(2))) < GIT_FLOOR:
        return f"DocKitchen needs Git 2.30 or newer; this computer has {m.group(0)}. {_ADVICE[system]}"
    return None


# --- the home folder --------------------------------------------------------------------------------------------

def default_home() -> Path:
    env = os.environ.get("DOCKITCHEN_HOME")
    return Path(env).expanduser() if env else Path.home() / "DocKitchen"


# What a start home holds (a run cut short leaves some of them), and what a desktop drops into any folder.
_START_ENTRIES = {"workspace", ".state", "server.yaml"}
_DESKTOP_JUNK = {".DS_Store", "Thumbs.db", "desktop.ini", ".localized"}
_CONFIG_TMP = re.compile(r"\.server\.yaml\.\d+\.tmp")     # `_write_private`'s temporary file: a first run killed mid-write


def _disk_name(path: Path) -> str:
    """The folder's own name on disk: on a disk that ignores letter case (macOS, Windows) ~/DocKitchen opens
    ~/dockitchen when that is what exists, and this says `dockitchen`."""
    try:
        for entry in path.parent.iterdir():
            if entry.name.casefold() == path.name.casefold() and entry.name != path.name and entry.samefile(path):
                return entry.name
    except OSError:
        pass
    return path.name


def _is_laptop_config(config: Path) -> bool:
    try:
        import yaml
        data = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError):     # a YAMLError is not a ValueError
        return False
    return isinstance(data, dict) and data.get("instance") == INSTANCE and data.get("laptop") is True


def home_problem(home: Path) -> str | None:
    """Why `home` is not a folder for `dockitchen start` to make or use, or None. A start home is one that does not
    exist yet, is empty, holds only what a first run cut short makes (workspace/, .state/, a half-written
    .server.yaml.<pid>.tmp), or has start's own server.yaml. Anything else (a server install such as ~/dockitchen/personal, someone's files) is never mixed into
    (0.7.2: on macOS ~/DocKitchen and a server's ~/dockitchen are one folder)."""
    if not home.exists():
        return None
    if not home.is_dir():
        return f"{home} is a file, not a folder."
    config = home / "server.yaml"
    if config.is_file() and _is_laptop_config(config):
        return None
    try:
        others = sorted(p.name for p in home.iterdir() if p.name not in _DESKTOP_JUNK)
    except OSError as e:
        return f"{home} cannot be read: {e.strerror or e}."
    if not config.exists() and all(n in _START_ENTRIES or _CONFIG_TMP.fullmatch(n) for n in others):
        return None
    disk = _disk_name(home)
    same = (f" It is the same folder as {home.parent / disk} (this disk ignores letter case)." if disk != home.name
            else "")
    if config.exists():         # not start's, or not readable as its config
        return f"{home} is not a dockitchen start folder: the server.yaml there is not a dockitchen start config.{same}"
    found = ", ".join(others[:5]) + (", ..." if len(others) > 5 else "")
    return f"{home} is not a dockitchen start folder: it already holds {found}.{same}"


def state_dir_for(home: Path) -> Path:
    """`<home>/.state`; on Windows `%LOCALAPPDATA%\\DocKitchen\\state-<12 hex of the home's path>`, inside the user
    profile whatever folder `--home` names (no 0600 there: the profile's ACL protects secrets.env)."""
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        tag = hashlib.sha256(str(home).lower().encode("utf-8")).hexdigest()[:12]
        return Path(local) / "DocKitchen" / f"state-{tag}"
    return home / ".state"


def _q(value: str) -> str:
    """A YAML double-quoted scalar (a JSON string is one): spaces, non-ASCII letters and backslashes stay as they are."""
    return json.dumps(value, ensure_ascii=False)


def config_text(home: Path, state: Path, port: int) -> str:
    return (f"instance: {INSTANCE}\n"
            "laptop: true\n"
            "single_user: true\n"
            "host: 127.0.0.1\n"
            f"port: {port}\n"
            f"state_dir: {_q(str(state))}\n"
            f"workspace: {_q(str(home / 'workspace'))}\n"
            "code_approval: ask\n"
            "budgets: {api_monthly_usd: 10}\n")


def _write_private(path: Path, text: str) -> None:
    """Write `path` through a 0600 temp file beside it and `os.replace`."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(text.encode("utf-8"))
    os.replace(tmp, path)


def saved_port(config: Path) -> int:
    m = re.search(r"(?m)^port:\s*(\d+)\s*$", config.read_text(encoding="utf-8"))
    return int(m.group(1)) if m else PORTS[0]


def save_port(config: Path, port: int) -> None:
    text = config.read_text(encoding="utf-8")
    new, n = re.subn(r"(?m)^port:\s*\d+\s*$", f"port: {port}", text)
    _write_private(config, new if n else text.rstrip("\n") + f"\nport: {port}\n")


class StartError(Exception):
    """A plain message for the writer; `code` is the exit code."""

    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    from dockitchen import portable
    return subprocess.run([portable.exe("git"), *args], cwd=str(root), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)


def _git_ok(root: Path, *args: str) -> str:
    p = _git(root, *args)
    if p.returncode != 0:
        tail = (p.stderr or p.stdout or "").strip().splitlines()[-1:] or [""]
        raise StartError(f"git {args[0]} did not work in {root}: {tail[0]}")
    return p.stdout.strip()


def _starter_files() -> set[str]:
    """The starter kit's file paths, relative and with forward slashes."""
    from importlib import resources
    out: set[str] = set()

    def walk(node, prefix: str) -> None:
        for item in node.iterdir():
            if item.name == "__pycache__":
                continue
            rel = f"{prefix}{item.name}"
            if item.is_dir():
                walk(item, rel + "/")
            else:
                out.add(rel)
    walk(resources.files("dockitchen") / "data" / "starter", "")
    return out


def _fill_in_starter(ws: Path) -> None:
    """Copy the starter files that are missing from `ws` (an interrupted first copy); never rewrite a file."""
    import tempfile

    from dockitchen import starter
    with tempfile.TemporaryDirectory() as tmp:
        kit = Path(tmp) / "kit"
        starter.copy_into(kit)
        for src in sorted(p for p in kit.rglob("*") if p.is_file()):
            dst = ws / src.relative_to(kit)
            if not os.path.lexists(dst):
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)


def _half_copied(ws: Path) -> bool:
    """Is `ws` an interrupted starter copy: no `.git`, and every file in it is one of the starter's?"""
    if (ws / ".git").exists():
        return False
    kit = _starter_files()
    return all(p.relative_to(ws).as_posix() in kit for p in ws.rglob("*") if not p.is_dir())


def make_workspace(ws: Path) -> None:
    """The workspace from the starter kit, a git repo on `main` with one commit; finish a half-made one."""
    from dockitchen import starter
    from dockitchen.server import laptop
    if not ws.exists():
        starter.copy_into(ws)
    elif not (ws / WORKSPACE_FILE).is_file():
        if not ws.is_dir() or not _half_copied(ws):
            raise StartError(f"{ws} is not a DocKitchen workspace. Move it aside, then run dockitchen start again.", 2)
        _fill_in_starter(ws)
    if not (ws / ".git").exists():
        _git_ok(ws, "init", "-q", "-b", "main")
    if _git(ws, "rev-parse", "--verify", "-q", "HEAD").returncode == 0:
        return                                  # a workspace with history: never touched
    if not (ws / WORKSPACE_FILE).is_file():
        raise StartError(f"{ws} is not a DocKitchen workspace. Move it aside, then run dockitchen start again.", 2)
    _fill_in_starter(ws)                        # a copy that was cut short, still without a commit
    email, name = laptop.owner_identity()
    _git_ok(ws, "config", "core.autocrlf", "false")
    _git_ok(ws, "config", "user.name", name)
    _git_ok(ws, "config", "user.email", email)
    _git_ok(ws, "add", "-A")
    _git_ok(ws, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", FIRST_COMMIT)


def register(ws: Path) -> None:
    """Name the workspace in the user's config (`DocKitchen`, or `DocKitchen-2`, ...) unless its folder already has a
    name. Quiet: the three lines `start` prints are the whole output."""
    from dockitchen import setup_cli, userconfig
    root = ws.resolve()
    named = userconfig.load()["workspaces"]
    if any(Path(e.get("path", "")).expanduser().resolve() == root for e in named.values()):
        return
    name, n = "DocKitchen", 1
    while name in named:
        n += 1
        name = f"DocKitchen-{n}"
    with contextlib.redirect_stdout(io.StringIO()):
        setup_cli._register(name, root)


# --- the server -------------------------------------------------------------------------------------------------

def _url(port: int) -> str:
    return f"http://127.0.0.1:{port}/"


def version_at(port: int, timeout: float = 2.0) -> dict | None:
    """`GET /api/version` on this computer's `port`; None when nothing answers with JSON. Never through a proxy."""
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/version", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def port_free(port: int) -> bool:
    """Can a server listen on 127.0.0.1:`port`, and does no DocKitchen instance claim it?"""
    from dockitchen import portable
    from dockitchen.server import statedir
    if portable.lock_held(statedir.ports_dir() / f"{port}.lock"):
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if not portable.WINDOWS:        # as uvicorn does; on Windows SO_REUSEADDR would let us share a held port
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def pick_port(saved: int, skip: set[int] = frozenset()) -> int:
    if saved not in skip and port_free(saved):
        return saved
    for port in PORTS:
        if port not in skip and port != saved and port_free(port):
            return port
    raise StartError(f"No free port between {PORTS[0]} and {PORTS[-1]}. Close a program that uses one, then run "
                     "dockitchen start again.")


def running(state: Path) -> bool:
    """Does a server hold this home's state folder (`serve.lock`)?"""
    from dockitchen import portable
    return portable.lock_held(state / "serve.lock")


def child_env() -> dict:
    """The server child's environment: no `DOCKITCHEN_SERVER_*` keys, so server.yaml alone decides its port, state
    folder and mode (a team server's settings left in the shell must not move them)."""
    from dockitchen import portable
    from dockitchen.server import config
    return {k: v for k, v in portable.dockitchen_env().items() if not k.startswith(config.ENV_PREFIX)}


class Child:
    """`dockitchen serve --config <config>` in its own process group; its output kept (the last 20 lines), not shown."""

    def __init__(self, config: Path, home: Path, port: int):
        from dockitchen import portable
        self.port = port
        self.ready = threading.Event()
        self.tail: collections.deque[str] = collections.deque(maxlen=20)
        # its own process group (Windows: CREATE_NEW_PROCESS_GROUP and a job object), so the terminal's Ctrl-C
        # reaches only this process, which then stops the server cleanly
        self.proc = portable.popen_group(
            portable.dockitchen_cmd("serve", "--config", str(config)), cwd=str(home),
            env=child_env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, kill_on_close=True)
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        mark = f"ready {INSTANCE} {self.port}"
        for raw in iter(self.proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            self.tail.append(line)
            if line.strip() == mark:
                self.ready.set()

    def lines(self) -> list[str]:
        self._reader.join(timeout=2)
        return list(self.tail)

    def stop(self) -> None:
        """SIGINT (Windows: CTRL_BREAK_EVENT), then up to STOP_WAIT_S for a clean stop, then kill the group."""
        from dockitchen import portable
        if self.proc.poll() is not None:
            return
        try:
            try:
                os.kill(self.proc.pid, signal.CTRL_BREAK_EVENT if portable.WINDOWS else signal.SIGINT)
            except OSError:
                pass
            self.proc.wait(timeout=STOP_WAIT_S)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):     # too slow, or asked again: kill it now
            portable.kill_group(self.proc)
            with contextlib.suppress(subprocess.TimeoutExpired, KeyboardInterrupt):
                self.proc.wait(timeout=5)


def wait_ready(child: Child, deadline: float) -> bool:
    """True once this child printed its ready line and `/api/version` answers as the laptop instance; False when the
    child exited first."""
    while time.monotonic() < deadline:
        if child.proc.poll() is not None:
            return False
        if child.ready.is_set():
            v = version_at(child.port)
            if v and v.get("instance") == INSTANCE:
                return True
        time.sleep(0.2)
    raise TimeoutError


def _open(link: str, browser: bool) -> None:
    if not browser:
        return
    try:
        import webbrowser
        webbrowser.open(link)
    except Exception:       # noqa: BLE001 - no browser here: the printed link is enough
        pass


def _link(state: Path, port: int) -> str:
    from dockitchen.server import laptop
    return f"{_url(port)}signin/launch?t={laptop.mint_launch_token(state)}"


def _show(port: int, link: str) -> None:
    _say(f"DocKitchen is running at {_url(port)}")
    _say(f"Open this link to sign in (it works once): {link}")


def _already_running(state: Path, config: Path, browser: bool) -> int:
    """This home's server is up (or starting): wait for it to answer, then a fresh link."""
    port = saved_port(config)
    deadline = time.monotonic() + READY_TIMEOUT_S
    while time.monotonic() < deadline:
        v = version_at(port)
        if v and v.get("instance") == INSTANCE:
            link = _link(state, port)
            _show(port, link)
            print("It runs in the terminal where you started it. Press Ctrl-C there to stop it.", flush=True)
            _open(link, browser)
            return 0
        if not running(state):
            return -1                           # it stopped while we waited: start a new one
        time.sleep(0.25)
    print(f"DocKitchen is starting in another terminal but did not answer at {_url(port)}. "
          "Stop it there with Ctrl-C, then run dockitchen start again.", file=sys.stderr)
    return 1


def _on_signal(signum, _frame):
    raise KeyboardInterrupt


def _say(text: str, err: bool = False) -> None:
    """Print, best effort: after the terminal hung up a write raises EIO, and that must never skip stopping the
    server."""
    try:
        print(text, file=sys.stderr if err else sys.stdout, flush=True)
    except (OSError, ValueError):       # the terminal is gone: send the rest nowhere, also Python's flush at exit
        with contextlib.suppress(OSError):
            sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")   # noqa: SIM115 - lives to exit


STOP_SIGNALS = ("SIGTERM", "SIGHUP", "SIGBREAK")    # a kill; the terminal closing; Windows Ctrl-Break / window closing


def serve(home: Path, state: Path, config: Path, browser: bool) -> int:
    """Start the server on a free port, wait for it, print and open the link, then run until Ctrl-C. The server never
    outlives this function: whatever ends it (Ctrl-C, SIGTERM, SIGHUP, SIGBREAK, an exception), the child is stopped
    in `finally`."""
    skip: set[int] = set()
    child = None
    stopping = False
    old = {}
    for s in STOP_SIGNALS:
        sig = getattr(signal, s, None)
        if sig is not None and not (s == "SIGHUP" and signal.getsignal(sig) is signal.SIG_IGN):    # nohup: keep it
            old[sig] = signal.signal(sig, _on_signal)
    try:
        for _ in range(SPAWN_TRIES):
            port = pick_port(saved_port(config), skip)
            if port != saved_port(config):
                save_port(config, port)
            child = Child(config, home, port)
            try:
                up = wait_ready(child, time.monotonic() + READY_TIMEOUT_S)
            except TimeoutError:
                child.stop()
                _tail(f"DocKitchen did not answer within {READY_TIMEOUT_S} seconds.", child.lines())
                return 1
            if up:
                break
            if running(state):                  # another `dockitchen start` of this home won the race
                return 0 if _already_running(state, config, browser) == 0 else 1
            said = "\n".join(child.lines())
            if not port_free(port) or "error while attempting to bind" in said or "is held by instance" in said:
                # another program took the port between our check and the server's bind: try the next one
                skip.add(port)
                continue
            _tail("DocKitchen did not start.", child.lines())
            return 1
        else:
            _tail("DocKitchen did not start: every port it tried was taken.", child.lines() if child else [])
            return 1
        link = _link(state, port)
        _show(port, link)
        _say("Press Ctrl-C to stop it.")
        _open(link, browser)
        while child.proc.poll() is None:
            time.sleep(0.25)
        if child.proc.returncode != 0:
            _tail("DocKitchen stopped.", child.lines())
            return 1
        return 0
    except KeyboardInterrupt:
        stopping = True
        return 0
    finally:
        if child is not None and child.proc.poll() is None:
            if stopping:
                _say("\nStopping DocKitchen...")
            child.stop()                        # first and always; the prints around it are best effort
            if stopping:
                _say("DocKitchen stopped.")
        for sig, h in old.items():
            with contextlib.suppress(OSError, ValueError):
                signal.signal(sig, h)


def _tail(headline: str, lines: list[str]) -> None:
    _say(headline + (" The last lines it printed:" if lines else ""), err=True)
    for line in lines[-20:]:
        _say(f"  {line}", err=True)


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="dockitchen start", description=(
        "Open DocKitchen on this computer: makes ~/DocKitchen the first time, then starts it and opens your browser."))
    ap.add_argument("--home", metavar="DIR", help="the folder DocKitchen keeps everything in "
                    "(default: $DOCKITCHEN_HOME, else ~/DocKitchen)")
    ap.add_argument("--no-browser", action="store_true", help="print the sign-in link, do not open a browser")
    return ap


def main(argv: list[str]) -> int:
    args = _parser().parse_args(argv)
    problem = git_problem()
    if problem:
        print(problem, file=sys.stderr)
        return 2
    home = (Path(args.home).expanduser() if args.home else default_home()).resolve()
    problem = home_problem(home)
    if problem:
        print(f"{problem} DocKitchen does not mix its files into it. Pick another folder: "
              f"dockitchen start --home {home.parent / 'DocKitchen-laptop'} (or set DOCKITCHEN_HOME to it).",
              file=sys.stderr)
        return 2
    state = state_dir_for(home)
    config = home / "server.yaml"
    try:
        home.mkdir(parents=True, exist_ok=True)
        state.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            state.chmod(0o700)
        make_workspace(home / "workspace")
        register(home / "workspace")
        if not config.is_file():
            _write_private(config, config_text(home, state, PORTS[0]))
        if running(state):
            code = _already_running(state, config, not args.no_browser)
            if code >= 0:
                return code
        return serve(home, state, config, not args.no_browser)
    except KeyboardInterrupt:           # during the first-time setup: the next start finishes it
        _say("\nStopped. Run dockitchen start again to finish.", err=True)
        return 130
    except StartError as e:
        print(e, file=sys.stderr)
        return e.code
    except OSError as e:
        print(f"DocKitchen could not start: {e}", file=sys.stderr)
        return 1
