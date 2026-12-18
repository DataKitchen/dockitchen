"""The DocKitchen server: `prepare` brings one instance's state up, `run` serves it."""
from __future__ import annotations

import logging
import os
import signal
import sys
import threading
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
        """Stop the executor thread and Postgres, dispose the engine, release both locks. Safe to call twice."""
        from dockitchen.server import pg
        self.executor.stop(drain=False)
        self.engine.dispose()
        if self.pgdata is not None:
            pg.stop(self.pgdata)
        for fh in (self.port_lock, self.lock):
            try:
                fh.close()
            except OSError:
                pass


def _check_only() -> bool:
    return os.environ.get("DOCKITCHEN_SERVE_CHECK_ONLY") == "1"


def prepare(cfg: config_mod.ServerConfig) -> Prepared:
    """Validate, lock the state dir, claim the port, load the keys, start Postgres, upgrade, build the executor.
    Raises ValueError, AlreadyRunning or PortTaken before anything is left running."""
    from dockitchen.server import db, dbupgrade, pg, statedir
    os.environ["DOCKITCHEN_SERVER"] = "1"
    config_mod.validate(cfg)
    lock = statedir.acquire(cfg.state_dir, instance=cfg.instance)
    port_lock = pgdata = None
    try:
        port_lock = statedir.claim_port(cfg.instance, cfg.port, cfg.state_dir)
        keys = statedir.ensure_keys(cfg.state_dir)
        if cfg.database_url:
            uri = cfg.database_url
        else:
            pgdata = cfg.state_dir / "pgdata"
            uri = pg.start(pgdata)
        engine = db.init_engine(uri)
        dbupgrade.upgrade(engine)
        executor = Executor(engine, cfg.workspace, cfg, backend_kind)
        executor.reconcile()
    except BaseException:
        if pgdata is not None:
            pg.stop(pgdata)
        for fh in (port_lock, lock):
            if fh is not None:
                fh.close()
        raise
    return Prepared(lock, port_lock, keys, engine, executor, cfg, pgdata)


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
    try:
        prepared = prepare(cfg)
    except (ValueError, statedir.AlreadyRunning, statedir.PortTaken) as e:
        print(f"dockitchen serve: {e}", file=sys.stderr)
        return 2
    stop = threading.Event()
    old = {s: signal.signal(s, lambda *_: stop.set()) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        prepared.executor.start()
        print(f"ready {cfg.instance} {cfg.port}", flush=True)
        stop.wait()
    finally:
        for s, h in old.items():
            signal.signal(s, h)
        prepared.close()
    return 0
