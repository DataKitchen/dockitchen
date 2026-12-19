"""`.dockitchen/app/app.json`: which single-user server (`dockitchen serve --single-user`) runs on this workspace, so a
step-making command can print an `open:` link into it (Step 2.5, Task 11; Step 2.6 Task 25 moved it here when
`dockitchen app` was retired).

While a single-user server runs, `.dockitchen/app/app.json` (a folder that ignores itself) holds `{pid, port, site_port,
started_at, version}`, never a secret. `write` makes it when the server starts; `remove` takes it away when it stops (or,
when another server on the workspace wrote it before and still runs, names that one again; never one a later server
wrote). `app_link` reads it, ignoring a stale file.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

DIR = ".dockitchen/app"
FILE = "app.json"


def _dir(root: Path) -> Path:
    d = Path(root) / DIR
    d.mkdir(parents=True, exist_ok=True)
    ignore = d / ".gitignore"
    if not ignore.is_file() or ignore.read_text(encoding="utf-8") != "*\n":
        ignore.write_text("*\n", encoding="utf-8")
    return d


def _read(root: Path) -> dict | None:
    try:
        data = json.loads((Path(root) / DIR / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def app_link(root: Path) -> str | None:
    """The base URL (`http://127.0.0.1:<port>`) of the app running on this workspace, or None when app.json is
    missing, names a process that is gone, or names a port nothing listens on (a stale file, also one whose pid was
    reused, is ignored)."""
    from dockitchen import portable
    data = _read(root)
    if not data:
        return None
    pid, port = data.get("pid"), data.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536 or not portable.pid_alive(pid):
        return None
    if not _listening(port):        # the pid may be reused by another process after the app died
        return None
    return f"http://127.0.0.1:{port}"


def _listening(port: int, timeout: float = 0.3) -> bool:
    """Does something accept a connection on 127.0.0.1:<port>?"""
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def write(root: Path, app) -> Path:
    from dockitchen import __version__
    f = _dir(root) / FILE
    tmp = f.with_name(f"{FILE}.{os.getpid()}.tmp")       # two servers on one workspace never share a temp file
    tmp.write_text(json.dumps({"pid": os.getpid(), "port": app.port, "site_port": app.site_port,
                               "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                               "version": __version__}, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, f)
    return f


def live_record(root: Path) -> dict | None:
    """app.json as it is now when it names an app that is still running (app_link), else None."""
    data = _read(root)
    return data if data and app_link(root) else None


def remove(root: Path, app, previous: dict | None = None) -> None:
    """On stop: when app.json still names this app (its pid and port; a second app on the workspace may have written
    its own since), put back `previous` (the record of the app that ran here before this one wrote app.json) if that
    app still runs, else remove the file."""
    data = _read(root)
    if not data or data.get("pid") != os.getpid() or data.get("port") != app.port:
        return
    f = Path(root) / DIR / FILE
    try:
        if previous and previous.get("port") != app.port:
            tmp = f.with_name(f"{FILE}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(previous, indent=1) + "\n", encoding="utf-8")
            os.replace(tmp, f)
            if app_link(root):
                return
        f.unlink()
    except OSError:
        pass
