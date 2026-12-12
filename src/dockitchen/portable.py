"""What differs between POSIX and Windows, in one place: process groups, executable lookup, file locks, UTF-8.

The rest of DocKitchen never imports `fcntl`, calls `os.killpg` or names `python3`; it asks this module."""
from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

WINDOWS = sys.platform == "win32"


def exe(name: str) -> str:
    """The full path of a program on PATH (Windows needs it for `claude.cmd`), else the name unchanged."""
    return shutil.which(name) or name


def popen_group(argv: list[str], **kw) -> subprocess.Popen:
    """`subprocess.Popen` with the program in its own process group (POSIX: its own session), so `kill_group` can stop
    it and everything it started."""
    argv = [exe(argv[0]), *argv[1:]]
    if WINDOWS:
        kw["creationflags"] = kw.get("creationflags", 0) | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(argv, **kw)


def kill_group(proc: subprocess.Popen) -> None:
    """Kill the program and every child it started (also after the program itself has exited, where the OS allows).
    Never raises."""
    try:
        if WINDOWS:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:       # the group is gone already, or we may not signal it
        pass
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass


@contextlib.contextmanager
def file_lock(path: Path):
    """An exclusive lock on `path` (created if missing), held for the `with` block; waits for another holder."""
    with Path(path).open("a+b") as fh:
        if WINDOWS:
            import msvcrt
            while True:     # LK_LOCK gives up after about 10 s; poll so this blocks like flock does
                fh.seek(0)
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
            try:
                yield
            finally:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)


def _utf8_mode() -> bool:
    return bool(sys.flags.utf8_mode)


def utf8_rerun(argv: list[str]) -> int | None:
    """On Windows without UTF-8 mode, run `python -m dockitchen <argv>` again with PYTHONUTF8=1 and return its exit
    code; None when no rerun is needed (not Windows, already UTF-8, or PYTHONUTF8=0 asks for the legacy code page)."""
    if not WINDOWS or _utf8_mode() or os.environ.get("PYTHONUTF8") == "0":
        return None
    return subprocess.run([sys.executable, "-m", "dockitchen", *argv], env={**os.environ, "PYTHONUTF8": "1"}).returncode
