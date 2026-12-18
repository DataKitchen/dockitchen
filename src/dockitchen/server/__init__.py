"""The DocKitchen server: `prepare` brings one instance's state up, `run` serves it."""
from __future__ import annotations

import contextlib
import logging
import os
import signal
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from sqlalchemy import Engine

from dockitchen.server import config as config_mod
from dockitchen.server.executor import Executor, Kind
from dockitchen.server.statedir import Keys

LOG = logging.getLogger("dockitchen.server")

_SUBSCRIPTION = {"claude-cli", "codex-cli"}
_API = {"anthropic", "litellm"}


def backend_kind(name: str) -> Kind:
    """How a backend bills: `subscription` (claude-cli, codex-cli), `api` (anthropic, litellm), else `none`."""
    from dockitchen import backends
    canon = backends._canon(name or "") or backends.default_backend_name()
    return "subscription" if canon in _SUBSCRIPTION else "api" if canon in _API else "none"


@dataclass
class Prepared:
    lock: IO[bytes]
    port_lock: IO[bytes]
    keys: Keys
    engine: Engine
    executor: Executor
    cfg: config_mod.ServerConfig | None = None
    pgdata: Path | None = None

    def close(self) -> None:
        """Stop the executor thread, dispose the engine, stop Postgres, release both locks: each step runs even when
        an earlier one raises (the first error is re-raised after all have run). Safe to call twice."""
        from dockitchen.server import pg
        with contextlib.ExitStack() as stack:
            for fh in (self.lock, self.port_lock):
                stack.callback(_close_file, fh)
            if self.pgdata is not None:
                stack.callback(pg.stop, self.pgdata)
            stack.callback(self.engine.dispose)
            stack.callback(self.executor.stop, drain=False)


def _close_file(fh: IO[bytes]) -> None:
    try:
        fh.close()
    except OSError:
        pass


def _check_only() -> bool:
    return os.environ.get("DOCKITCHEN_SERVE_CHECK_ONLY") == "1"


def _pause_hook() -> None:
    """Test hook: DOCKITCHEN_SERVE_PAUSE_AFTER_PG=1 prints `pg-started` and waits, so a test can signal a startup."""
    if os.environ.get("DOCKITCHEN_SERVE_PAUSE_AFTER_PG") == "1":
        print("pg-started", flush=True)
        time.sleep(120)


def prepare(cfg: config_mod.ServerConfig) -> Prepared:
    """Validate, lock the state dir, claim the port, load the keys, start Postgres, upgrade, build the executor.
    Raises ValueError, AlreadyRunning or PortTaken before anything is left running."""
    from dockitchen.server import db, dbupgrade, pg, statedir
    os.environ["DOCKITCHEN_SERVER"] = "1"
    config_mod.validate(cfg)
    lock = statedir.acquire(cfg.state_dir, instance=cfg.instance)
    with contextlib.ExitStack() as undo:      # on any failure (a signal too), undo what was done, in reverse
        undo.callback(_close_file, lock)
        port_lock = statedir.claim_port(cfg.instance, cfg.port, cfg.state_dir)
        undo.callback(_close_file, port_lock)
        keys = statedir.ensure_keys(cfg.state_dir)
        pgdata = None
        if cfg.database_url:
            uri = cfg.database_url
        else:
            pgdata = cfg.state_dir / "pgdata"
            undo.callback(pg.stop, pgdata)
            uri = pg.start(pgdata)
            _pause_hook()
        engine = db.init_engine(uri)
        undo.callback(engine.dispose)
        dbupgrade.upgrade(engine)
        executor = Executor(engine, cfg.workspace, cfg, backend_kind)
        executor.reconcile()
        undo.pop_all()
    return Prepared(lock, port_lock, keys, engine, executor, cfg, pgdata)


class _Shutdown(BaseException):
    """SIGTERM or SIGINT arrived while the server was starting."""


def run(cfg: config_mod.ServerConfig) -> int:
    from dockitchen.server import statedir
    if _check_only():
        # The refusals only: lock and port, nothing started.
        os.environ["DOCKITCHEN_SERVER"] = "1"
        try:
            config_mod.validate(cfg)
            lock = statedir.acquire(cfg.state_dir, instance=cfg.instance)
            try:
                statedir.claim_port(cfg.instance, cfg.port, cfg.state_dir).close()
            finally:
                lock.close()
        except (ValueError, statedir.AlreadyRunning, statedir.PortTaken) as e:
            print(f"dockitchen serve: {e}", file=sys.stderr)
            return 2
        return 0
    stop = threading.Event()
    state = {"starting": True}

    def on_signal(signum, _frame):
        if state["starting"]:   # during startup: unwind prepare(), which undoes what it did (Postgres, locks)
            raise _Shutdown(signum)
        stop.set()
    old = {s: signal.signal(s, on_signal) for s in (signal.SIGTERM, signal.SIGINT)}
    prepared: Prepared | None = None
    try:
        try:
            prepared = prepare(cfg)
        except (ValueError, statedir.AlreadyRunning, statedir.PortTaken) as e:
            print(f"dockitchen serve: {e}", file=sys.stderr)
            return 2
        state["starting"] = False
        if not stop.is_set():
            prepared.executor.start()
            print(f"ready {cfg.instance} {cfg.port}", flush=True)
            stop.wait()
    except _Shutdown:
        pass
    finally:
        state["starting"] = False
        for s, h in old.items():
            signal.signal(s, h)
        if prepared is not None:
            prepared.close()
    return 0
