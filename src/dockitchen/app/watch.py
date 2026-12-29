"""The folder watcher (Step 2.5, Design call 6): polls registered scanners and publishes what changed.

    watch.register("jobs", scan, on_change, every=1.0)

`scan()` returns a cheap signature (names, sizes, mtimes: no file contents); its first value is the baseline. When a
later value differs (`!=`), `on_change(old, new)` returns the events to publish, each `(type, data)`. One thread
(`start`) runs every scanner when it is due; a scanner that raises is skipped that round (one stderr line per new
message). The thread also reaps finished job workers this process started (`jobs.reap`). A scanner that sees a change
first tells app/docstate.py (`docstate.changed`), whose quick cache check relies on it while the thread runs.
"""
from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable

from dockitchen.app import events

TICK = 0.2      # seconds between the thread's rounds

_UNSET = object()


@dataclass
class _Scanner:
    scan: Callable[[], object]
    on_change: Callable[[object, object], list[tuple[str, dict]]]
    every: float
    last: object = _UNSET
    due: float = 0.0
    said: str = ""


_scanners: dict[str, _Scanner] = {}
_lock = threading.Lock()


def register(name: str, scan: Callable[[], object], on_change: Callable[[object, object], list[tuple[str, dict]]],
             every: float = 1.0) -> None:
    """Add (or replace) the scanner `name`."""
    with _lock:
        _scanners[name] = _Scanner(scan, on_change, every)


def unregister(name: str) -> None:
    with _lock:
        _scanners.pop(name, None)


def tick(now: float | None = None) -> int:
    """Run every scanner that is due once: the number of events published."""
    now = time.monotonic() if now is None else now
    with _lock:
        due = [(n, s) for n, s in _scanners.items() if s.due <= now]
    sent = 0
    for name, s in due:
        s.due = now + s.every
        try:
            value = s.scan()
            if s.last is not _UNSET and value != s.last:
                from dockitchen.app import docstate
                docstate.changed()      # before any event: the refetch it causes signs its documents again
                for kind, data in s.on_change(s.last, value) or []:
                    events.publish(kind, **data)
                    sent += 1
            s.last = value
            s.said = ""
        except Exception as e:  # noqa: BLE001 - one scanner must not stop the others
            msg = f"{type(e).__name__}: {e}"
            if msg != s.said:
                print(f"dockitchen serve: watcher {name}: {msg}", file=sys.stderr, flush=True)
                s.said = msg
    return sent


def start(stop: threading.Event) -> threading.Thread:
    """Run the scanners on a daemon thread until `stop` is set."""
    def loop():
        from dockitchen import jobs
        from dockitchen import changestamp
        from dockitchen.app import docstate
        from dockitchen.workspace import settings
        try:
            changestamp.ensure(settings().root)     # from now on every command stamps its end (changestamp.py)
        except Exception:  # noqa: BLE001 - no workspace: the quick check is never trusted without a stamp
            pass
        docstate.watching(True)         # its quick check trusts this thread to see changes (docstate.py)
        try:
            while not stop.is_set():
                tick()
                jobs.reap()
                stop.wait(TICK)
        finally:
            docstate.watching(False)
    t = threading.Thread(target=loop, name="dockitchen-app-watch", daemon=True)
    t.start()
    return t
