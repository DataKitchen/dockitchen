"""`dockitchen app [--port N] [--no-browser]`: open the local web app (Step 2.5, Design call 1).

Serves the workspace on 127.0.0.1 only (port 0, the default: the OS picks one) and prints

    DocKitchen app: http://127.0.0.1:<port>/?t=<token>
    Site: http://127.0.0.1:<site port>/          (when the workspace has site/)
    Press Ctrl-C to stop.

The link's token is new each launch and is printed nowhere else. The browser opens on the link unless
`--no-browser`. While it runs, `.dockitchen/app/app.json` (a folder that ignores itself) holds `{pid, port, site_port,
started_at, version}` (never the token) so other commands can link into the app (`app_link`). Ctrl-C stops it,
removes app.json (or, when another app on the workspace wrote it before and still runs, names that app again; never
one a later app wrote) and exits 0. Outside a workspace: exit 2. `--json` is not taken (its stdout is the link line).
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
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


def _write(root: Path, app) -> Path:
    from dockitchen import __version__
    f = _dir(root) / FILE
    tmp = f.with_name(f"{FILE}.{os.getpid()}.tmp")       # two apps on one workspace never share a temp file
    tmp.write_text(json.dumps({"pid": os.getpid(), "port": app.port, "site_port": app.site_port,
                               "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                               "version": __version__}, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, f)
    return f


def _live_record(root: Path) -> dict | None:
    """app.json as it is now when it names an app that is still running (app_link), else None."""
    data = _read(root)
    return data if data and app_link(root) else None


def _remove(root: Path, app, previous: dict | None = None) -> None:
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


_stopping = False


def _stopping_now() -> None:
    global _stopping
    _stopping = True


def _stop(signum, frame):
    """The first SIGINT/SIGTERM stops the app; any later one, while it stops, changes nothing."""
    global _stopping
    if _stopping:
        return
    _stopping = True
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen app", description="Open the local web app on 127.0.0.1: it prints "
                                 "its link (with a new token each launch) and runs until Ctrl-C.")
    ap.add_argument("--port", type=int, default=0, help="the port (default 0: the system picks a free one)")
    ap.add_argument("--no-browser", action="store_true", help="print the link but do not open a browser")
    args = ap.parse_args(argv)
    if not 0 <= args.port < 65536:
        print("error: --port must be between 0 and 65535", file=sys.stderr)
        return 2
    from dockitchen import workspace
    try:
        root = workspace.settings().root.resolve()
    except workspace.WorkspaceError as e:
        print(e, file=sys.stderr)
        return 2
    os.environ[workspace.ENV] = str(root)        # in-process reads and every child command use this workspace
    from dockitchen.app.server import App
    try:
        app = App(root, port=args.port)
    except OSError as e:
        print(f"error: cannot listen on 127.0.0.1:{args.port}: {e.strerror or e}", file=sys.stderr)
        return 2
    for sig in (signal.SIGINT, signal.SIGTERM):     # also when started with Ctrl-C ignored (a background job)
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):       # not the main thread
            pass
    previous = None
    try:
        app.start()
        previous = _live_record(root)
        _write(root, app)
        print(f"DocKitchen app: {app.link}", flush=True)
        if app.site_url:
            print(f"Site: {app.site_url}", flush=True)
        print("Press Ctrl-C to stop.", flush=True)
        if not args.no_browser:
            import webbrowser
            try:
                webbrowser.open(app.link)
            except Exception:  # noqa: BLE001 - no browser: the printed link is enough
                pass
        while not app.stopping.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        _stopping_now()             # a second Ctrl-C while stopping must not leave files behind
        app.stop()
        _remove(root, app, previous)
    return 0
