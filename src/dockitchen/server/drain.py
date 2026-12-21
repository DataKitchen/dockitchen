"""`dockitchen serve drain`: empty one instance of running jobs before an upgrade.

The drain mark is a row in the instance's own database (`drain_mark`), so the running server sees it on its next
tick and two instances on one machine drain independently. While it is set the executor claims no new job; new jobs
are still accepted and stay queued. Running workers are never stopped: the command waits for them. `--off` clears the
mark, and so does the next server start (an upgrade ends with a restart).
"""
from __future__ import annotations

import argparse
import contextlib
import json
import re
import sys
import time
from datetime import datetime, timezone
from typing import Iterator

from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from dockitchen.server import config as config_mod
from dockitchen.server.models import DrainMark, Job

DEFAULT_WAIT_S = 1800
POLL_S = 1.0        # how often the running jobs are counted
REPORT_S = 30.0     # how often the ones still running are printed


class DrainError(Exception):
    """A refusal or a failure, in one line."""


# ---- the mark

def claim_lock(session: Session) -> None:
    """Hold the instance's claim lock until `session`'s transaction ends (a Postgres advisory lock, so per database).
    The executor's claim takes it before it reads the mark, and `set_mark` before it writes it: once `set_mark` has
    returned, every claim that read no mark has committed its rows `running`, and every later claim sees the mark."""
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext('dockitchen-claim'))"))


def set_mark(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        claim_lock(s)
        s.execute(pg_insert(DrainMark).values(id=True).on_conflict_do_nothing(index_elements=["id"]))


def clear_mark(engine: Engine) -> bool:
    """Delete the mark; True when there was one."""
    with Session(engine) as s, s.begin():
        return s.execute(delete(DrainMark)).rowcount > 0


def is_draining(session: Session) -> bool:
    return session.get(DrainMark, True) is not None


def _marked(engine: Engine) -> bool:
    with Session(engine) as s:
        return is_draining(s)


# ---- the jobs

def _running(engine: Engine, now: datetime) -> list[dict]:
    with Session(engine) as s:
        rows = list(s.scalars(select(Job).where(Job.status == "running").order_by(Job.created)))
        out = []
        for r in rows:
            since = r.started or r.claimed or r.created
            minutes = int((now - since).total_seconds() // 60) if since else 0
            out.append({"job": r.id, "tool": r.tool, "doc": r.doc, "requester": r.requester_id,
                        "minutes": max(0, minutes)})
        return out


def _queued(engine: Engine) -> int:
    with Session(engine) as s:
        return s.scalar(select(func.count()).select_from(Job).where(Job.status == "queued")) or 0


def _line(j: dict) -> str:
    return (f"  {j['job']} {j['tool']} {j['doc'] or '-'} {j['requester'] or 'the server'} "
            f"{j['minutes']} min")


# ---- the database of a running server

def _server_running(cfg: config_mod.ServerConfig) -> bool:
    """Does a server hold the instance's state dir? Takes the lock to ask and gives it back at once; a state dir that
    does not exist is not created."""
    from dockitchen.server import statedir
    state = cfg.state_dir.expanduser()
    if not state.is_dir():
        return False
    try:
        statedir.acquire(state, instance=cfg.instance).close()
    except statedir.AlreadyRunning:
        return True
    return False


@contextlib.contextmanager
def _engine(cfg: config_mod.ServerConfig) -> Iterator[Engine]:
    """An engine on the instance's database: its `database_url`, else its embedded Postgres, which the running server
    holds (a handle is taken for the duration and given back; the server's Postgres stays up)."""
    from sqlalchemy import create_engine

    from dockitchen.server import pg
    pgdata = None
    if cfg.database_url:
        uri = cfg.database_url
    else:
        pgdata = (cfg.state_dir / "pgdata").expanduser().resolve()
        mine = pgdata not in pg._servers          # a server in this process already holds it: keep it up
        try:
            uri = pg.start(pgdata)
        except pg.EmbeddedPostgresError as e:
            raise DrainError(f"the embedded Postgres in {pgdata} did not start: {str(e).splitlines()[0]}") from None
        if not mine:
            pgdata = None
    eng = create_engine(uri, connect_args={"options": "-c TimeZone=UTC"})
    try:
        yield eng
    finally:
        eng.dispose()
        if pgdata is not None:
            pg.stop(pgdata)


# ---- the command

def drain(cfg: config_mod.ServerConfig, wait_s: float, as_json: bool, out=None, err=None) -> int:
    """Set the mark and wait up to `wait_s` for no job to be running: 0 when none is, 1 when some still are (the mark
    stays). A stopped server is already drained: 0, nothing touched."""
    out, err = out or sys.stdout, err or sys.stderr
    if not _server_running(cfg):
        if as_json:
            print(json.dumps({"instance": cfg.instance, "drained": True, "running": [], "queued": 0, "stopped": True}),
                  file=out)
        else:
            print(f"{cfg.instance} is not running: a stopped server is already drained", file=out)
        return 0
    with _engine(cfg) as eng:
        set_mark(eng)
        deadline = time.monotonic() + max(0.0, wait_s)
        next_report = time.monotonic()
        while True:
            running = _running(eng, datetime.now(timezone.utc))
            if not _marked(eng):        # asked after the count: a zero counted while the mark held is a real zero
                if as_json:
                    print(json.dumps({"instance": cfg.instance, "drained": False, "running": running,
                                      "queued": _queued(eng), "mark_cleared": True}), file=out)
                if not as_json:
                    print(f"dockitchen serve drain: the drain mark was cleared while waiting (the server restarted, or "
                          f"`dockitchen serve drain --off` ran), so {cfg.instance} is starting jobs again; nothing was "
                          "drained. Run `dockitchen serve drain` again.", file=err)
                return 1
            if not running:
                queued = _queued(eng)
                if as_json:
                    print(json.dumps({"instance": cfg.instance, "drained": True, "running": [], "queued": queued}),
                          file=out)
                else:
                    print(f"drained {cfg.instance}: 0 running, {queued} queued", file=out)
                return 0
            now = time.monotonic()
            if now >= deadline:
                queued = _queued(eng)
                if as_json:
                    print(json.dumps({"instance": cfg.instance, "drained": False, "running": running,
                                      "queued": queued}), file=out)
                if not as_json:
                    print(f"dockitchen serve drain: {len(running)} still running after {wait_s:g} s; the drain mark "
                          f"stays set (`dockitchen serve drain --off` clears it):", file=err)
                    for j in running:
                        print(_line(j), file=err)
                return 1
            if not as_json and now >= next_report:
                print(f"draining {cfg.instance}: {len(running)} running", file=out)
                for j in running:
                    print(_line(j), file=out)
                out.flush()
                next_report = now + REPORT_S
            time.sleep(min(POLL_S, max(0.0, deadline - now)))


def off(cfg: config_mod.ServerConfig, out=None, as_json: bool = False) -> int:
    out = out or sys.stdout
    if not _server_running(cfg):
        if as_json:
            print(json.dumps({"instance": cfg.instance, "off": True, "stopped": True}), file=out)
        else:
            print(f"{cfg.instance} is not running: its next start clears any drain mark", file=out)
        return 0
    with _engine(cfg) as eng:
        clear_mark(eng)
    if as_json:
        print(json.dumps({"instance": cfg.instance, "off": True}), file=out)
    else:
        print(f"drain off {cfg.instance}: the server claims jobs again", file=out)
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("drain", help="claim no new job and wait for the running ones to finish (before an upgrade)")
    which = p.add_mutually_exclusive_group()
    which.add_argument("--config", metavar="FILE", default=argparse.SUPPRESS, help="the instance's YAML configuration")
    which.add_argument("--instance", metavar="NAME", help="the instance (its state dir: ~/.dockitchen/<NAME>)")
    p.add_argument("--wait", metavar="SECONDS", type=float, default=DEFAULT_WAIT_S,
                   help=f"give up after this long, exit 1, the mark left set (default: {DEFAULT_WAIT_S})")
    p.add_argument("--off", action="store_true", help="clear the drain mark: the server claims jobs again")
    p.add_argument("--json", action="store_true", help="print the result as one JSON object")


def main(cfg: config_mod.ServerConfig, args) -> int:
    def fail(msg: str) -> int:      # --json: the one JSON object on stdout, nothing on stderr
        if args.json:
            print(json.dumps({"instance": cfg.instance, "error": msg}))
        else:
            print(f"dockitchen serve drain: {msg}", file=sys.stderr)
        return 2
    if not re.match(config_mod.INSTANCE_RE, cfg.instance):
        return fail(f"instance {cfg.instance!r} must match {config_mod.INSTANCE_RE}")
    try:
        if args.off:
            return off(cfg, as_json=args.json)
        return drain(cfg, args.wait, args.json)
    except DrainError as e:
        return fail(str(e))
    except Exception as e:     # noqa: BLE001 - the database driver: one line and exit 2, never a traceback
        from sqlalchemy.exc import SQLAlchemyError
        if not isinstance(e, SQLAlchemyError):
            raise
        line = next((ln.strip() for ln in str(e).splitlines() if ln.strip()), "")
        return fail(f"{type(e).__name__}: {line}")

