"""Loaded by every Python process whose PYTHONPATH holds this folder (SECURITY.md's tests put it there): records every
socket connect and every file opened for writing to the log $DOCKITCHEN_SECURITY_LOG names, one JSON line each.

It uses audit hooks (PEP 578), so nothing in the process can turn it off or go around it: `open` (builtins.open,
io.open, os.open), `socket.connect`, and the calls that make, move or delete files. The log itself is opened once,
before the hook is installed, and written with os.write, which raises no audit event. A process started without
this folder on its path (git, a browser) is not recorded."""
import json
import os
import sys

_LOG = os.environ.get("DOCKITCHEN_SECURITY_LOG")
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
_FILE_EVENTS = {"os.mkdir": "mkdir", "os.rename": "rename", "os.remove": "remove", "os.rmdir": "rmdir",
                "os.symlink": "symlink", "os.link": "link", "os.truncate": "truncate", "shutil.copyfile": "copy",
                "shutil.rmtree": "rmtree", "os.chmod": "chmod", "os.utime": "utime"}


def _install(fd: int) -> None:
    busy = False

    def put(record: dict) -> None:
        os.write(fd, (json.dumps(record) + "\n").encode("utf-8", "replace"))

    def hook(event: str, args: tuple) -> None:
        nonlocal busy
        if busy:
            return
        busy = True
        try:
            if event == "socket.connect":
                sock, address = args
                put({"event": "connect", "family": int(getattr(sock, "family", 0)), "address": _addr(address),
                     "pid": os.getpid()})
            elif event == "open":
                path, mode, flags = args
                if isinstance(path, int) or path is None:
                    return
                writes = bool(flags & _WRITE_FLAGS) if isinstance(flags, int) else False
                if isinstance(mode, str) and any(c in mode for c in "wax+"):
                    writes = True
                if writes:
                    put({"event": "write", "path": os.fsdecode(path), "pid": os.getpid()})
            elif event in _FILE_EVENTS:
                paths = [a for a in args if isinstance(a, (str, bytes, os.PathLike))]
                for p in paths[:2]:
                    put({"event": _FILE_EVENTS[event], "path": os.fsdecode(p), "pid": os.getpid()})
        except Exception:      # noqa: BLE001 - a recorder must never break the process it records
            pass
        finally:
            busy = False

    sys.addaudithook(hook)


def _addr(address):
    if isinstance(address, tuple):
        return [str(address[0]), int(address[1])] if len(address) >= 2 else [str(a) for a in address]
    return os.fsdecode(address) if isinstance(address, (str, bytes)) else str(address)


if _LOG:
    _install(os.open(_LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600))
