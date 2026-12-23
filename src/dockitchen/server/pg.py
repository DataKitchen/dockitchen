# Ported from dataops-testgen testgen/common/standalone_postgres.py (Apache-2.0, DataKitchen, Inc.)
"""Embedded PostgreSQL (pixeltable-pgserver) for the server's own tables.

The data dir is `<state dir>/pgdata`; the server listens on a Unix socket only. pgserver bundles several majors: a new
data dir gets `NEW_INSTALL_POSTGRES_VERSION`, an existing one reopens on the major that made it.
"""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

import psutil

LOG = logging.getLogger("dockitchen.server.pg")

NEW_INSTALL_POSTGRES_VERSION = 16
SERVER_LOG_NAME = "log"
HANDLES_NAME = ".handle_pids.json"
_SERVER_LOG_DUMP_PREFIX = "Failed to start server."

_servers: dict[Path, object] = {}


class EmbeddedPostgresError(Exception):
    """The embedded PostgreSQL server could not start."""


class _ErrorCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _prune_dead_handles(data_dir: Path) -> None:
    """Drop dead pids from pgserver's `.handle_pids.json`.

    pgserver adds a pid when a process opens a handle and removes it only on a clean exit, so a SIGKILLed process
    stays listed forever and the server is then never counted as unused (and never stopped by the last live handle).
    """
    path = data_dir / HANDLES_NAME
    try:
        pids = json.loads(path.read_text() or "[]")
    except (OSError, ValueError):
        return
    if not isinstance(pids, list):
        return
    live = [p for p in pids if isinstance(p, int) and psutil.pid_exists(p)]
    if live != pids:
        path.write_text(json.dumps(live))


def _read_from(path: Path, offset: int) -> str:
    try:
        with path.open("rb") as file:
            if offset <= path.stat().st_size:
                file.seek(offset)
            return file.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _describe_start_failure(pgserver_errors: list[str], new_server_log: str, error: Exception) -> str:
    parts = [m for m in pgserver_errors if not m.startswith(_SERVER_LOG_DUMP_PREFIX)]
    parts.append(new_server_log.strip())
    output = "\n".join(p for p in parts if p)
    if not output:
        output = "\n".join(str(p) for p in (error, getattr(error, "stderr", None)) if p)
    return f"Embedded PostgreSQL could not start.\n{output}".rstrip()


# On a first start pixeltable_pgserver scans the running processes for a stale server; on macOS psutil can raise
# SystemError when a process exits mid-read. The scan comes before initdb, so starting again is safe.
START_TRIES = 3


def _get_server(pgserver, data_dir: Path, version):
    for attempt in range(1, START_TRIES + 1):
        try:
            return pgserver.get_server(data_dir, postgres_version=version)
        except (SystemError, psutil.Error) as error:
            # PostgresServer.start() registers the handle before it scans, so a failed scan leaves a half-made handle
            # that get_server would hand straight back: forget it before trying again.
            instances = getattr(getattr(pgserver, "PostgresServer", None), "_instances", None)
            if isinstance(instances, dict):
                instances.pop(data_dir, None)
            if attempt == START_TRIES:
                raise
            LOG.warning("Embedded PostgreSQL start: process scan failed (%s); trying again", error)
    raise AssertionError("unreachable")


def start(data_dir: Path) -> str:
    """Start (or reuse) the embedded server for `data_dir` and return its connection URI.

    Safe to call twice for one dir. A postmaster that outlived a killed process is reused with its data.

    :raises EmbeddedPostgresError: A PostgreSQL command failed while initializing or starting the server.
    """
    import pixeltable_pgserver as pgserver

    data_dir = Path(data_dir).expanduser().resolve()
    existing = _servers.get(data_dir)
    if existing is not None:
        return existing.get_uri()
    data_dir.mkdir(parents=True, exist_ok=True)
    _prune_dead_handles(data_dir)

    found = pgserver.pgdata_version(data_dir)
    version = found if found is not None else NEW_INSTALL_POSTGRES_VERSION
    LOG.info("Starting embedded PostgreSQL (data: %s, pg%s)", data_dir, version)
    server_log = data_dir / SERVER_LOG_NAME
    offset = server_log.stat().st_size if server_log.exists() else 0
    capture = _ErrorCapture()
    pg_logger = logging.getLogger("pixeltable_pgserver")
    pg_logger.addHandler(capture)
    try:
        server = _get_server(pgserver, data_dir, version)
    except subprocess.SubprocessError as error:
        raise EmbeddedPostgresError(
            _describe_start_failure(capture.messages, _read_from(server_log, offset), error)
        ) from error
    finally:
        pg_logger.removeHandler(capture)
    _servers[data_dir] = server
    return server.get_uri()


def stop(data_dir: Path | None = None) -> None:
    """Release this process's handle on the server for `data_dir` (all of them if None).

    The last live handle stops the postmaster. Call it on shutdown: uvicorn re-raises SIGTERM, which skips atexit.
    """
    if data_dir is None:
        keys = list(_servers)
    else:
        keys = [Path(data_dir).expanduser().resolve()]
    for key in keys:
        server = _servers.pop(key, None)
        if server is not None:
            LOG.info("Stopping embedded PostgreSQL (data: %s)", key)
            server.cleanup()
            # pgserver forgets its in-process handle only when it stops the postmaster itself. When another process
            # still held it (a backup beside a live server), the stale handle stays cached here and a later start in
            # this process would get its old socket after that postmaster stopped: drop it.
            cls = type(server)
            with cls._lock:
                cls._instances.pop(key, None)
