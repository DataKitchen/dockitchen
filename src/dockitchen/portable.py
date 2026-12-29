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
# Where a Windows lock sits in its file (msvcrt locks a byte range, and a locked byte cannot be read by another
# process): far past what a lock file holds, so `serve.lock`'s pid and instance stay readable while it is held, as
# with flock on POSIX.
_WIN_LOCK_AT = 1 << 30


# `python -m` and `python -c` put the current folder first on sys.path. A launch with the workspace (or a copy of it)
# as the current folder would then import a `yaml.py` or `dockitchen/` planted there instead of the installed one.
# This drops it before anything is imported (-P / PYTHONSAFEPATH need Python 3.11).
_LAUNCH = "import sys; sys.path[:] = [p for p in sys.path if p not in ('', '.')]; from {mod} import {fn}; sys.exit({fn}())"
LAUNCHER = _LAUNCH.format(mod="dockitchen.cli", fn="main")


def dockitchen_cmd(*argv: str, module: str = "dockitchen.cli", fn: str = "main") -> list[str]:
    """argv for `python -m dockitchen <argv>` (or another `module`'s `fn()`) that never imports from the current
    folder: use it for every dockitchen this process starts, with `env=dockitchen_env(...)`."""
    code = LAUNCHER if (module, fn) == ("dockitchen.cli", "main") else _LAUNCH.format(mod=module, fn=fn)
    return [sys.executable, "-c", code, *argv]


def dockitchen_env(env: dict | None = None) -> dict:
    """A copy of `env` (default: this process's) for a `dockitchen_cmd` launch: PYTHONPATH keeps only its absolute
    entries. Python turns an empty, `.` or relative entry (`$PYTHONPATH:/x` with PYTHONPATH unset gives one) into the
    current folder, or a folder under it, before LAUNCHER runs, and imports `sitecustomize` from there at startup.
    $DOCKITCHEN_GIT_LOCK names the git sync locks the calling thread holds, and nothing when it holds none
    (gitsync.child_env): the child of a thread that holds one goes straight in, any other child waits."""
    from dockitchen import gitsync
    out = gitsync.child_env(os.environ if env is None else env)
    parts = [p for p in out.get("PYTHONPATH", "").split(os.pathsep) if p and os.path.isabs(p)]
    if parts:
        out["PYTHONPATH"] = os.pathsep.join(parts)
    else:
        out.pop("PYTHONPATH", None)
    return out


def bundled_git_dir() -> Path | None:
    """The folder holding the MinGit that install.ps1 put in DocKitchen's own folder (`%LOCALAPPDATA%\\DocKitchen\\
    MinGit\\cmd`, the base overridden by DOCKITCHEN_INSTALL_DIR), when its `git.exe` is there. None elsewhere, and
    always None off Windows."""
    if not WINDOWS:
        return None
    base = os.environ.get("DOCKITCHEN_INSTALL_DIR")
    if not base:
        local = os.environ.get("LOCALAPPDATA")
        if not local:
            return None
        base = os.path.join(local, "DocKitchen")
    cmd = Path(base) / "MinGit" / "cmd"
    return cmd if (cmd / "git.exe").is_file() else None


def ensure_git_on_path() -> None:
    """When no `git` is on PATH and the installer's MinGit is there, put its folder first on this process's PATH, so
    `serve`, its workers and every `git` call inherit it. The saved user and system PATH are never changed."""
    if shutil.which("git") is not None:
        return
    cmd = bundled_git_dir()
    if cmd is None:
        return
    parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p and p != str(cmd)]
    os.environ["PATH"] = os.pathsep.join([str(cmd), *parts])


def exe(name: str) -> str:
    """The full path of a program on PATH (Windows needs it for `claude.cmd`), else the name unchanged."""
    return shutil.which(name) or name


def popen_group(argv: list[str], kill_on_close: bool = False, **kw) -> subprocess.Popen:
    """`subprocess.Popen` with the program in its own process group (POSIX: its own session), so `kill_group` can stop
    it and everything it started. `kill_on_close` (Windows): the job object kills the whole tree when its last handle
    closes, which is when this process ends in any way (a closed console window, a crash), so the child can never
    outlive it. POSIX has no such switch: the caller stops the child itself."""
    argv = [exe(argv[0]), *argv[1:]]
    if not WINDOWS:
        return subprocess.Popen(argv, start_new_session=True, **kw)
    kw["creationflags"] = kw.get("creationflags", 0) | subprocess.CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen(argv, **kw)
    proc._dockitchen_job = _job_for(proc, kill_on_close)   # holds every child, also after the program has exited
    return proc


def _kernel32():
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    k32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    k32.QueryInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                              ctypes.c_void_p)
    return k32


_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x1000      # the job holds only the process put in it, not its children
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9      # JOBOBJECTINFOCLASS


def _job_limit_struct():
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION as a ctypes structure."""
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class IoCounters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                                   "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]
    return Extended


def job_kills_on_close(proc: subprocess.Popen) -> bool:
    """Windows: is `proc`'s job object set to kill its tree when its last handle closes? False elsewhere."""
    job = getattr(proc, "_dockitchen_job", None)
    if not WINDOWS or not job:
        return False
    import ctypes
    info = _job_limit_struct()()
    ok = _kernel32().QueryInformationJobObject(job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info),
                                               ctypes.sizeof(info), None)
    return bool(ok) and bool(info.BasicLimitInformation.LimitFlags & _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)


def _job_for(proc: subprocess.Popen, kill_on_close: bool = False, children: bool = True):
    """A Windows job object holding `proc` (its children join it unless `children` is False), or None when the OS
    refuses one."""
    try:
        k32 = _kernel32()
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        if kill_on_close or not children:
            import ctypes
            info = _job_limit_struct()()
            info.BasicLimitInformation.LimitFlags = ((_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE if kill_on_close else 0)
                                                     | (0 if children else _JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK))
            if not k32.SetInformationJobObject(job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info),
                                               ctypes.sizeof(info)):
                k32.CloseHandle(job)
                return None
        if not k32.AssignProcessToJobObject(job, int(proc._handle)):
            k32.CloseHandle(job)
            return None
        return job
    except Exception:
        return None


def kill_group(proc: subprocess.Popen) -> None:
    """Kill the program and every child it started, also after the program itself has exited (POSIX: its process
    group; Windows: the job object `popen_group` put it in, then `taskkill /T`). Never raises."""
    job = getattr(proc, "_dockitchen_job", None)
    if job:
        try:
            k32 = _kernel32()
            k32.TerminateJobObject(job, 1)
            k32.CloseHandle(job)
        except Exception:
            pass
        proc._dockitchen_job = None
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


def signal_group(pgid: int, sig: int) -> None:
    """Send `sig` to POSIX process group `pgid` (`os.killpg`). Windows has no process groups to signal: does nothing
    there (stop a tree with `kill_group` or `taskkill /T`). Raises OSError as `os.killpg` does."""
    if not WINDOWS:
        os.killpg(pgid, sig)


@contextlib.contextmanager
def file_lock(path: Path):
    """An exclusive lock on `path` (created if missing), held for the `with` block; waits for another holder."""
    with Path(path).open("a+b") as fh:
        if WINDOWS:
            import msvcrt
            while True:     # LK_LOCK gives up after about 10 s; poll so this blocks like flock does
                fh.seek(_WIN_LOCK_AT)
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
            try:
                yield
            finally:
                fh.seek(_WIN_LOCK_AT)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)


def _lock_nb(fh) -> bool:
    """Take the exclusive lock on open file `fh` without waiting: True when taken."""
    try:
        if WINDOWS:
            import msvcrt
            fh.seek(_WIN_LOCK_AT)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def hold_lock(path: Path):
    """Take the exclusive lock on `path` (created if missing), waiting for another holder, and keep it: the open
    file is returned and the lock lasts until it is closed or the process ends. On POSIX a child given its file
    descriptor (`pass_fds`) holds the same lock for as long as it runs."""
    fh = Path(path).open("a+b")
    while not _lock_nb(fh):
        time.sleep(0.05)
    return fh


def lock_held(path: Path) -> bool:
    """Does some process hold the lock on `path` (hold_lock)? Tries to take it without waiting and gives it back
    at once. A missing file is not held (and is not created)."""
    if not Path(path).is_file():
        return False
    with Path(path).open("a+b") as fh:
        if not _lock_nb(fh):
            return True
        if WINDOWS:
            import msvcrt
            fh.seek(_WIN_LOCK_AT)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_UN)
    return False


def _utf8_mode() -> bool:
    return bool(sys.flags.utf8_mode)


def utf8_rerun(argv: list[str]) -> int | None:
    """On Windows without UTF-8 mode, run `python -m dockitchen <argv>` again with PYTHONUTF8=1 and return its exit
    code; None when no rerun is needed (not Windows, already UTF-8, or PYTHONUTF8=0 asks for the legacy code page)."""
    if not WINDOWS or _utf8_mode() or os.environ.get("PYTHONUTF8") == "0":
        return None
    with _stop_signals_left_to_child():
        proc = subprocess.Popen(dockitchen_cmd(*argv), env=dockitchen_env({**os.environ, "PYTHONUTF8": "1"}))
        # The rerun dies with this process, however it ends (a venv's python.exe launcher ends its interpreter the same
        # way): a parent killed from outside never leaves a `dockitchen serve` running on its own. Only the rerun is
        # held: what it starts on purpose (a server, a job's worker) is its own business, as on POSIX.
        job = _job_for(proc, kill_on_close=True, children=False)
        try:
            return proc.wait()
        finally:
            if job:
                with contextlib.suppress(Exception):
                    _kernel32().CloseHandle(job)


@contextlib.contextmanager
def _stop_signals_left_to_child():
    """While the rerun runs: Ctrl-C and Ctrl-Break reach it too (one console), and it decides how to stop (`dockitchen
    start` stops its server, then exits 0). This process waits for its exit code instead of dying of the same event
    (exit 0xC000013A) or a KeyboardInterrupt in the middle of that stop."""
    old = {}
    for name in ("SIGINT", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            with contextlib.suppress(OSError, ValueError):      # ValueError: not the main thread
                old[sig] = signal.signal(sig, lambda *_: None)
    try:
        yield
    finally:
        for sig, h in old.items():
            with contextlib.suppress(OSError, ValueError, TypeError):
                signal.signal(sig, h)


_STILL_ACTIVE = 259     # GetExitCodeProcess's code for a process that has not exited


def pid_alive(pid: int) -> bool:
    """Is process `pid` still running? POSIX: `os.kill(pid, 0)` (a process we may not signal is alive) then psutil: a zombie
    (dead, not yet reaped by its parent) is not alive. Windows: `OpenProcess` and `GetExitCodeProcess` (unverified: no
    Windows runner). Never raises: a pid that is not a positive int is not alive."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if WINDOWS:
        return _win_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (ProcessLookupError, OSError):
        return False
    import psutil
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False
    except Exception:  # noqa: BLE001 - psutil could not tell: kill(0) said it exists
        return True


def _win_pid_alive(pid: int) -> bool:
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = k32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5             # ERROR_ACCESS_DENIED: it exists, we may not look
        try:
            code = wintypes.DWORD()
            return bool(k32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == _STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 - no answer: treat it as gone, so a job is reported lost, not running forever
        return False
