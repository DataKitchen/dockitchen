"""Fake command-line programs for tests, written in Python so they run on every OS, and process checks that work on
Windows too (there `os.kill(pid, 0)` would terminate the process instead of probing it)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

WINDOWS = sys.platform == "win32"


def make_cli(bindir: Path, name: str, body: str) -> Path:
    """A program `name` in `bindir` that runs the Python source `body` with this interpreter. POSIX: `bindir/name`
    with a `#!` line, mode 0o755. Windows: `bindir/name.py` plus a `bindir/name.cmd` shim that runs it. Returns the
    path to run."""
    bindir = Path(bindir)
    if WINDOWS:
        (bindir / f"{name}.py").write_text(body, encoding="utf-8")
        shim = bindir / f"{name}.cmd"
        shim.write_text(f'@"{sys.executable}" "%~dp0{name}.py" %*\r\n', encoding="utf-8")
        return shim
    exe = bindir / name
    exe.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    exe.chmod(0o755)
    return exe


def alive(pid: int) -> bool:
    """True while process `pid` is running."""
    if WINDOWS:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259   # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def kill(pid: int) -> None:
    """Stop process `pid` if it still runs (test cleanup)."""
    if WINDOWS:
        import subprocess
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
        return
    import signal
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
