"""The DocKitchen server: `prepare` brings one instance's state up, `create_app` is its FastAPI app, `run` serves it."""
from __future__ import annotations

import contextlib
import logging
import os
import re
import signal
import sys
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TYPE_CHECKING

from sqlalchemy import Engine

from dockitchen.server import config as config_mod
from dockitchen.server.executor import Executor, Kind
from dockitchen.server.statedir import Keys

if TYPE_CHECKING:
    from fastapi import FastAPI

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
        an earlier one raises. After all have run the last error is re-raised, chained to the earlier ones (ExitStack).
        Safe to call twice."""
        from dockitchen.server import pg
        with contextlib.ExitStack() as stack:
            for fh in (self.lock, self.port_lock):
                stack.callback(_close_file, fh)
            if self.pgdata is not None:
                stack.callback(pg.stop, self.pgdata)
            stack.callback(self.engine.dispose)
            stack.callback(self._stop_jobs)       # after the thread, before the database (F4)
            stack.callback(self.executor.stop, drain=False)

    def _stop_jobs(self) -> None:
        """Under systemd, stop the running jobs here too (0.7.1 server review, F4): a second SIGINT makes uvicorn skip
        the lifespan's shutdown (force_exit), and with it the lifespan's stop_jobs. Executor.stop_jobs runs once."""
        if stops_jobs() and getattr(self.executor, "_jobs_stopped", False) is not True:    # the lifespan's did not run
            wait, deadline = _stop_plan(self.executor)
            self.executor.stop_jobs(wait, deadline=deadline)


def _close_file(fh: IO[bytes]) -> None:
    try:
        fh.close()
    except OSError:
        pass


def _check_only() -> bool:
    return os.environ.get("DOCKITCHEN_SERVE_CHECK_ONLY") == "1"


def _pause_hook() -> None:
    """Test only, never set in production: DOCKITCHEN_TEST_PAUSE_AFTER_PG=1 prints `pg-started` and waits, so a test
    can signal a startup while Postgres is up."""
    if os.environ.get("DOCKITCHEN_TEST_PAUSE_AFTER_PG") == "1":
        print("pg-started", flush=True)
        time.sleep(120)


def _load_secrets(cfg: config_mod.ServerConfig) -> None:
    """Laptop mode: the model keys in `<state dir>/secrets.env` (backend key names only) go into this process's
    environment, which its workers inherit. The file wins over the shell: it is what the key screen saved. ValueError
    when other people can read the file."""
    if not cfg.laptop:
        return
    from dockitchen.server import laptop
    os.environ.update(laptop.read_secrets(cfg.state_dir / laptop.SECRETS))


LAPTOP_ENV = ("DOCKITCHEN_SITE_OUT", "DOCKITCHEN_PUBLIC_URL", "DOCKITCHEN_LAPTOP")


def laptop_env(cfg: config_mod.ServerConfig) -> dict[str, str]:
    """Laptop mode's demo site (publishers/local_site.py, `/site/`): where a `local-site` publish builds the site
    (`<state dir>/site`, the folder this server serves at `/site/`), this server's own address for the page's URL,
    and the mark that lets a loopback page address count as a page (unpublish.is_page_url). {} off laptop."""
    if not cfg.laptop:
        return {}
    public = (cfg.public_url or f"http://127.0.0.1:{cfg.port}").rstrip("/")
    return {"DOCKITCHEN_SITE_OUT": str(Path(cfg.state_dir) / "site"), "DOCKITCHEN_PUBLIC_URL": public,
            "DOCKITCHEN_LAPTOP": "1"}


def _set_laptop_env(cfg: config_mod.ServerConfig) -> None:
    """Put `laptop_env` into this process's environment (its workers inherit it through env.TUNING). Off laptop the
    three names are taken out, so a value left in the shell cannot change a team server. A single-user server (laptop
    mode too) also gets `DOCKITCHEN_SINGLE_USER=1`: one person, no human review (human_review.on_team_server)."""
    from dockitchen import human_review
    for name in (*LAPTOP_ENV, human_review.SINGLE_USER_ENV):
        os.environ.pop(name, None)
    os.environ.update(laptop_env(cfg))
    if cfg.single_user or cfg.laptop:
        os.environ[human_review.SINGLE_USER_ENV] = "1"


def _set_plugins_env(cfg: config_mod.ServerConfig) -> list[dict]:
    """The installed plugins this server and its workers run (plugins/allow.py): DOCKITCHEN_PLUGINS_ALLOW, taken out
    first so a value in the shell cannot loosen the config. Each installed plugin it blocks is logged (never
    imported), and returned ({plugin, package, version, reason}) for the audit log once the database is up."""
    import importlib.metadata
    from dockitchen.plugins import allow, registry
    from dockitchen.packs import pull
    os.environ.pop(allow.ENV, None)
    os.environ.update(config_mod.plugins_env(cfg))
    from dockitchen import packs
    from dockitchen.packs import index
    os.environ.pop(pull.ALLOW_URLS_ENV, None)       # packs: allow_urls: (0.7), the same way: never from the shell
    os.environ.pop(packs.STATE_ENV, None)
    if not cfg.laptop:
        os.environ.pop(index.PUBLIC_ENV, None)      # packs: public_index: on a server; a laptop keeps the variable
    os.environ.update(config_mod.packs_env(cfg))
    registry._reset()           # entry points read before this are read again, under the allowlist
    blocked = []
    for ep in importlib.metadata.entry_points(group="dockitchen.plugins"):
        dist = getattr(ep, "dist", None)
        reason = allow.refusal(ep.name, getattr(dist, "version", None))
        if reason:
            LOG.warning("instance %s: plugin %s blocked: %s", cfg.instance, ep.name, reason)
            blocked.append({"plugin": ep.name, "package": str(getattr(dist, "name", "") or ""),
                            "version": str(getattr(dist, "version", "") or ""), "reason": reason})
    return blocked


def _blocked_after_import(cfg: config_mod.ServerConfig) -> list[dict]:
    """The installed plugins refused after their import ({plugin, package, version, reason}): an entry point the
    allowlist names whose module declares another NAME that it does not (registry._admit). Reading the entry points
    imports the allowed ones, so this runs only once the allowlist is in force (after _set_plugins_env). Each is
    logged, and audited as `plugin_blocked` like one blocked before its import."""
    from dockitchen.plugins import registry
    out = []
    try:
        _, bad = registry._entry_points()
    except Exception:  # noqa: BLE001 - a broken install is refused per plugin, never stops the start here
        return out
    for e in bad:
        if isinstance(e, registry.PluginBlocked) and e.kind is not None:     # kind is known only after the import
            LOG.warning("instance %s: plugin %s blocked: %s", cfg.instance, e.name, e.reason)
            package = (e.source or "").split(":", 1)[1] if ":" in (e.source or "") else ""
            out.append({"plugin": e.name, "package": package, "version": str(getattr(e, "version", "") or ""),
                        "reason": e.reason})
    return out


def _audit_blocked_plugins(engine, blocked: list[dict]) -> None:
    """One `plugin_blocked` audit row for each installed plugin the allowlist blocked at this start (P2: the startup
    log line alone scrolls away). Never raises: audit.record logs a failed write."""
    if not blocked:
        return
    from sqlalchemy.orm import Session

    from dockitchen.server import audit
    with Session(engine) as s:
        for b in blocked:
            audit.record(s, "plugin_blocked", None, **b)


def prepare(cfg: config_mod.ServerConfig, held: list | None = None) -> Prepared:
    """Validate, lock the state dir, claim the port, load the keys, start Postgres, upgrade, build the executor.
    Raises ValueError, AlreadyRunning or PortTaken before anything is left running. The result is appended to `held`
    before the undo stack is let go, so a signal landing between here and the caller's assignment still leaves the
    caller something to close (closing twice is safe)."""
    from dockitchen.server import db, dbupgrade, pg, statedir
    os.environ["DOCKITCHEN_SERVER"] = "1"
    blocked = _set_plugins_env(cfg)     # before anything reads the registry: a blocked plugin is never imported
    config_mod.validate(cfg)
    if cfg.code_approval == "off":      # the server's own trust gate, and every worker through env.tuning()
        os.environ.update(config_mod.trust_env(cfg))
        mode = os.environ.get("DOCKITCHEN_TRUST")
        LOG.warning("instance %s: code_approval is off: %s", cfg.instance,
                    "workspace code runs without approval" if mode == "all"
                    else f"DOCKITCHEN_TRUST={mode} in the environment wins")
    config_mod.apply_publish_env(cfg)     # the site clone and push branch: this process and its workers
    _load_secrets(cfg)
    _set_laptop_env(cfg)
    from dockitchen.server import settings_models
    settings_models.check_overlay(cfg)       # warns when the admin's saved models are stale (B2)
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
        _audit_blocked_plugins(engine, blocked + _blocked_after_import(cfg))    # the database is up: audit them
        from dockitchen.server import drain
        if drain.clear_mark(engine):        # an upgrade ends with a restart: the drain it began is over
            LOG.warning("instance %s: cleared the drain mark left from before this start; jobs are claimed again",
                        cfg.instance)
        executor = Executor(engine, cfg.workspace, cfg, backend_kind)
        executor.reconcile()
        prepared = Prepared(lock, port_lock, keys, engine, executor, cfg, pgdata)
        if held is not None:
            held.append(prepared)
        undo.pop_all()
    return prepared


# uvicorn's TLS default ("TLSv1") leaves TLS 1.2 only legacy CBC/SHA-1 suites, which hardened clients refuse:
# offer a modern AEAD set (Mozilla intermediate).
SSL_CIPHERS = ("ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:"
               "ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:"
               "ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305:"
               "DHE-RSA-AES128-GCM-SHA256:DHE-RSA-AES256-GCM-SHA384")
# FastAPI can record requests and errors with OpenTelemetry, and export them when FASTAPI_OTEL_AUTO_CONFIGURE is set.
# DocKitchen sends no telemetry (SECURITY.md), so every part is off, whatever the environment says.
NO_TELEMETRY = {"tracing": False, "metrics": False, "logs": False, "operation_spans": False, "auto_configure": False}
GRACEFUL_SHUTDOWN_S = 10    # open SSE streams (MCP, live updates) would otherwise hold a shutdown forever
# How long a stop under systemd waits for running jobs to end before it stops them (0.7.1, stops_jobs, Executor.stop_jobs):
# a stopped job runs again from the start on the next start, unless it had committed. A second SIGTERM stops them at
# once.
# DOCKITCHEN_STOP_JOBS_S changes it (tests).
STOP_JOBS_S = 60.0
# The longest a stop may take once SIGTERM (or SIGINT) arrives: the connections' wait (10 s), the executor's last pass,
# the jobs' wait and their stop (10 s more) and Postgres. Past it serve stops Postgres and exits 1, so a stop never
# hangs (0.6.2). The systemd unit's TimeoutStopSec (service.TIMEOUT_STOP_S) is above it, so systemd's SIGKILL never
# comes first. DOCKITCHEN_STOP_LIMIT_S changes it (tests).
STOP_LIMIT_S = 120.0
# The parts of a stop's time budget (0.7.1 server review, S1 and S2): the watchdog's wait for Postgres once the limit is
# reached (which the unit's TimeoutStopSec must also cover), the time the settle after the jobs' stop keeps for itself
# (one job's cleanup can take a git lock wait and a drop per step), what a stop adds to the kill's grace, and the
# short wait used under systemd when the unit's own stop timeout cannot be read.
PG_STOP_S = 20.0
SETTLE_RESERVE_S = 30.0
KILL_SLACK_S = 5.0
FALLBACK_JOBS_WAIT_S = 20.0


def create_app(cfg: config_mod.ServerConfig, *, executor: Executor, keys: Keys,
               mcp_keepalive_s: float | None = None) -> FastAPI:
    """The instance's FastAPI app. Middleware, outermost first: BodyLimit, SecurityHeaders, HostGate, HttpsOnly,
    RequestGate. Every route runs `gate.require_csrf` (set app-wide); the sign-in routes come from `signin.mount`, the
    OAuth metadata and endpoints from `oauth.metadata.mount` and `oauth.routes.mount` (`app.state.oauth`), the web app
    from `web.mount_app_routes`.
    The MCP (`mcp_http.build`, its bearer tokens checked by the same `AuthorizationServer`) answers at "" after
    every route (the router's fallback); the lifespan starts the executor thread and runs the MCP session manager. `mcp_keepalive_s`
    shortens the SSE keep-alive (tests only). Raises ValueError on a trusted proxy that is not an IP address."""
    from fastapi import Depends, FastAPI, Request
    from fastapi.responses import JSONResponse
    from sqlalchemy.orm import sessionmaker
    from starlette.exceptions import HTTPException

    from dockitchen import __version__
    from dockitchen.server import gate, google, mcp_http, middleware, ratelimit, signin, uploads_http, web
    from dockitchen.server.oauth import metadata as oauth_metadata
    from dockitchen.server.oauth import routes as oauth_routes
    from dockitchen.server.oauth.server import AuthorizationServer
    from dockitchen.server.verifier import AccessVerifier

    trusted = gate.trusted_proxies(cfg)

    oauth_server = AuthorizationServer(cfg, keys)
    sessions_of = sessionmaker(executor.engine, expire_on_commit=False)    # this instance's database
    mcp_app, mcp_sessions = mcp_http.build(cfg, AccessVerifier(cfg, keys, oauth=oauth_server, sessionmaker=sessions_of),
                                           executor, **({"keepalive_s": mcp_keepalive_s} if mcp_keepalive_s else {}))

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        executor.start()
        web.start(app)
        app.state.mcp_stopping.clear()
        try:
            async with mcp_sessions.run():
                yield
        finally:
            _hang_hook()
            web.stop(app)
            executor.stop()
            if stops_jobs():        # under systemd, what is left when serve exits is SIGKILLed
                wait, deadline = _stop_plan(executor)
                executor.stop_jobs(wait, deadline=deadline)

    app = FastAPI(title="DocKitchen", version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan, dependencies=[Depends(gate.require_csrf)], telemetry=NO_TELEMETRY)
    app.state.cfg = cfg
    app.state.executor = executor
    app.state.keys = keys
    app.state.sessionmaker = sessions_of
    app.state.mcp_sessions = mcp_sessions
    app.state.mcp_bearer_limiter = mcp_app.state.bearer_limiter
    app.state.mcp_stopping = mcp_app.state.stopping      # set: the MCP's open streams end (end_streams)
    app.state.backoff = ratelimit.Backoff()
    app.state.google_endpoints = google.GOOGLE      # tests point it at a fake Google

    @app.exception_handler(HTTPException)
    async def refused(_request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse({"error": exc.detail}, exc.status_code, headers=exc.headers)

    @app.get("/api/version")
    def version() -> dict:
        """Public and cheap: the post-upgrade check. `draining` is None when the database does not answer, so the
        version still comes back."""
        from sqlalchemy.exc import SQLAlchemyError
        try:
            draining = executor.draining()
        except SQLAlchemyError:
            LOG.warning("/api/version: could not read the drain mark (the database did not answer)")
            draining = None
        return {"version": __version__, "instance": cfg.instance, "draining": draining}

    signin.mount(app, cfg)
    oauth_metadata.mount(app, cfg)
    oauth_routes.mount(app, cfg, oauth_server)
    web.mount_app_routes(app, cfg)       # the web app's API, pages and /static (Task 16)
    uploads_http.mount(app, cfg.workspace)       # PUT /mcp/upload/<id>: image_upload's link (0.6.2)
    # The MCP at "", after every web route (and /static): the router's fallback, so it stays behind every
    # route whenever that route is added (a Mount at "" would shadow routes added after it).
    app.router.default = mcp_http.McpOnly(mcp_app, app.router.not_found)

    # add_middleware is last-in, outermost: add them innermost first.
    app.add_middleware(gate.RequestGate, origins=gate.allowed_origins(cfg))
    app.add_middleware(gate.HttpsOnly, trusted=trusted, local_plain=gate.local_plain(cfg))
    app.add_middleware(gate.HostGate, allowed=gate.allowed_hosts(cfg))
    app.add_middleware(middleware.SecurityHeaders, site=cfg.laptop)
    app.add_middleware(middleware.BodyLimit)
    return app


class _RedactAccessLog(logging.Filter):
    """Rewrites the path of every `uvicorn.access` record: the query string is dropped (OAuth, the Google callback and
    the sign-in page carry codes, states and challenges there) and the preview capability in `/preview/c/<cap>/` is
    replaced by `***`. MCP tokens travel in the `Authorization` header, which uvicorn does not log."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            path = re.sub(r"^/preview/c/[^/?]+", "/preview/c/***", args[2].split("?", 1)[0])
            record.args = (*args[:2], path, *args[3:])
        return True


def install_access_log_filter() -> None:
    """Put `_RedactAccessLog` on the `uvicorn.access` logger (once). uvicorn logs access lines to that logger
    itself, so a logger filter runs before every handler, whatever handlers uvicorn's or anyone's logging set up."""
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _RedactAccessLog) for f in access.filters):
        access.addFilter(_RedactAccessLog())


def end_streams(app) -> None:
    """A stop begins: end the app's open streams, the live-updates ones (/api/events, each checks twice a second) and
    the MCP's SSE streams (an MCP client keeps its session's GET stream open), so uvicorn's graceful shutdown does not
    wait GRACEFUL_SHUTDOWN_S for them."""
    state = getattr(app, "state", None)
    web = getattr(state, "web", None)
    if web is not None:
        web.stopping.set()
    mcp_stopping = getattr(state, "mcp_stopping", None)
    if mcp_stopping is not None:
        mcp_stopping.set()


def uvicorn_config(cfg: config_mod.ServerConfig, app, **over):
    """The uvicorn settings `run` serves with (and the `served` test fixture). One process, no `workers`.
    uvicorn's own proxy-header handling is off: it trusts 127.0.0.1 by default, and HttpsOnly is what decides which
    forwarded headers count. So uvicorn's access log shows the proxy's address for every proxied request: behind
    nginx, nginx's access log is the authoritative record of client addresses. The access log never shows a query
    string (`install_access_log_filter`); nginx's should not either (Task 25a's runbook)."""
    import uvicorn
    tls = {}
    if cfg.tls_cert and cfg.tls_key:
        tls = {"ssl_certfile": str(cfg.tls_cert), "ssl_keyfile": str(cfg.tls_key), "ssl_ciphers": SSL_CIPHERS}
    kw = dict(host=cfg.host, port=cfg.port, proxy_headers=False, server_header=False, lifespan="on",
              timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S, log_level="info", **tls)
    config = uvicorn.Config(app, **{**kw, **over})     # configures uvicorn's logging: filter after it
    install_access_log_filter()
    return config


def _hang_hook() -> None:
    """Test only, never set in production: DOCKITCHEN_TEST_HANG_ON_STOP=1 makes the app's shutdown hang, so a test
    can check that STOP_LIMIT_S cuts it off."""
    if os.environ.get("DOCKITCHEN_TEST_HANG_ON_STOP") == "1":
        time.sleep(3600)


def stops_jobs(environ=os.environ) -> bool:
    """Does a stop wait for the running jobs and then stop them (0.7.1)? Under systemd, yes: the unit's KillMode=mixed
    SIGKILLs whatever is left once serve exits, so a job left running would die mid-write. Anywhere else (a terminal,
    launchd, `dockitchen start`) the workers, each in a process group of its own, outlive serve and the next start
    adopts them, as before. Told by $INVOCATION_ID, which systemd sets for a unit's processes, and serve's parent being
    systemd itself (a unit's ExecStart runs it directly; a shell started from a unit is not that). DOCKITCHEN_STOP_JOBS
    =1 or 0 says it outright."""
    said = environ.get("DOCKITCHEN_STOP_JOBS")
    if said in ("0", "1"):
        return said == "1"
    return in_unit(environ)


def in_unit(environ=os.environ) -> bool:
    """Is serve a systemd unit's own process: $INVOCATION_ID set and serve's parent systemd itself? A process that only
    inherited $INVOCATION_ID (started by hand from a shell in some unit, or a CI runner that is a unit) is not."""
    if not environ.get("INVOCATION_ID"):
        return False
    try:
        return Path(f"/proc/{os.getppid()}/comm").read_text().strip() == "systemd"
    except OSError:
        return False


def stop_budget(limit: float, unit_timeout: float | None) -> float:
    """The longest a stop may take from its signal: `limit` (STOP_LIMIT_S), less when the unit's TimeoutStopSec
    (`unit_timeout`, None when unknown) would SIGKILL serve and Postgres before the watchdog had stopped Postgres (a
    unit written by 0.7.0 or earlier has systemd's default 90 s)."""
    if unit_timeout is None or unit_timeout == float("inf"):
        return limit
    return max(0.0, min(limit, unit_timeout - PG_STOP_S - KILL_SLACK_S))


def jobs_wait(wait_s: float, *, elapsed: float, budget: float, grace: float, unit_known: bool) -> float:
    """How long a stop waits for its running jobs: `wait_s` (STOP_JOBS_S), or FALLBACK_JOBS_WAIT_S under systemd when
    the unit's stop timeout is unknown (`unit_known` False), and never so long that the kill (`grace` and some slack)
    and the settle's reserve no longer fit in what is left of `budget`, `elapsed` seconds after the signal."""
    want = wait_s if unit_known else min(wait_s, FALLBACK_JOBS_WAIT_S)
    return max(0.0, min(want, budget - elapsed - grace - KILL_SLACK_S - SETTLE_RESERVE_S))


def _unit_timeout() -> float | None:
    """The systemd unit's stop timeout when serve is a unit's own process (`in_unit`), else None."""
    if not in_unit():
        return None
    from dockitchen.server import service
    return service.unit_stop_timeout()


def _stop_plan(executor) -> tuple[float, float]:
    """(how long to wait for the running jobs, the monotonic deadline for the whole of stop_jobs), measured from the
    first signal (`Executor.halt` notes it), within the unit's stop timeout read now."""
    from dockitchen import jobs
    now = time.monotonic()
    t0 = getattr(executor, "signalled", None)
    if not isinstance(t0, float):
        t0 = now
    unit = _unit_timeout()
    budget = stop_budget(_stop_limit(), unit)
    wait = jobs_wait(_stop_jobs_s(), elapsed=now - t0, budget=budget, grace=jobs.CANCEL_GRACE_S,
                     unit_known=unit is not None or not in_unit())
    return wait, t0 + budget - KILL_SLACK_S


def warn_short_unit_timeout(unit_timeout: float | None) -> None:
    """At start: a unit whose TimeoutStopSec is below what 0.7.1's stop needs (an old unit) is said in the log."""
    from dockitchen.server import service
    if unit_timeout is not None and unit_timeout < service.TIMEOUT_STOP_S:
        LOG.warning("the systemd unit's TimeoutStopSec is %g s, below the %d s this release's stop needs: a stop waits "
                    "less for running jobs. Reinstall the unit: see docs/server/upgrade.md, \"Upgrading to 0.7.1\" "
                    "(reinstall the unit, then systemctl daemon-reload)", unit_timeout, service.TIMEOUT_STOP_S)


def _stop_jobs_s() -> float:
    try:
        return float(os.environ.get("DOCKITCHEN_STOP_JOBS_S", "") or STOP_JOBS_S)
    except ValueError:
        return STOP_JOBS_S


def _stop_limit() -> float:
    try:
        return float(os.environ.get("DOCKITCHEN_STOP_LIMIT_S", "") or STOP_LIMIT_S)
    except ValueError:
        return STOP_LIMIT_S


def _watchdog(limit: float, held: list) -> None:
    """Started by the first SIGTERM/SIGINT: if serve is still here after `limit` seconds, stop Postgres (waiting at
    most 20 s for it) and exit 1. A stop stuck anywhere (a pass that does not end, a blocked write) never leaves
    serve and its database running."""
    def cut() -> None:
        time.sleep(limit)
        LOG.error("dockitchen serve did not stop within %g s of the signal: stopping Postgres and exiting", limit)
        print(f"dockitchen serve: did not stop within {limit:g} s of the signal; exiting", file=sys.stderr, flush=True)

        def pg_stop() -> None:
            from dockitchen.server import pg
            for p in list(held):
                if p.pgdata is not None:
                    try:
                        pg.stop(p.pgdata)
                    except Exception:       # noqa: BLE001 - best effort: the exit below must happen
                        LOG.exception("stopping Postgres failed")
        t = threading.Thread(target=pg_stop, name="dockitchen-stop-pg", daemon=True)
        t.start()
        t.join(20)
        os._exit(1)
    threading.Thread(target=cut, name="dockitchen-stop-limit", daemon=True).start()


class _Shutdown(BaseException):
    """SIGTERM or SIGINT arrived while the server was starting."""


class _NoOwner(Exception):
    """No account exists and nobody can be asked to make one."""


_NO_OWNER = "no owner yet: run `dockitchen serve --config <f> admin add <email> --password-stdin` first"


def _ask_terminal(prompt: str) -> str:
    if not sys.stdin.isatty():
        raise _NoOwner(_NO_OWNER)
    try:
        return input(prompt)
    except EOFError:            # Ctrl-D: nobody answered
        print(file=sys.stderr)
        raise _NoOwner(_NO_OWNER) from None


def _ask_password(prompt: str) -> str:
    """The owner's password, typed twice without echo. Never printed or logged."""
    import getpass
    if not sys.stdin.isatty():
        raise _NoOwner(_NO_OWNER)
    try:
        pw = getpass.getpass(prompt)
        again = getpass.getpass("Again: ")
    except EOFError:
        print(file=sys.stderr)
        raise _NoOwner(_NO_OWNER) from None
    if pw != again:
        raise ValueError("the two passwords differ")
    return pw


def _owner_and_admins(cfg: config_mod.ServerConfig) -> None:
    """C25 step 2: the owner (asked on the terminal, only when no account exists: email, name and password; in laptop
    mode made from the computer's login without asking, and signed in by the launch link), then the configured
    admins."""
    from dockitchen.server import accounts, db
    with db.session() as sess:
        if cfg.laptop:
            from dockitchen.server import laptop
            laptop.ensure_owner(sess)
        else:
            accounts.ensure_owner(sess, _ask_terminal, _ask_password)
        accounts.ensure_admins(sess, cfg.admins)


def run(cfg: config_mod.ServerConfig) -> int:
    """`prepare` (C25 step 1); the owner and admins, then housekeeping once (step 2, sharing the executor's state so
    its first tick does not repeat it); `create_app` (step 3); uvicorn (step 4), which starts and stops the executor in the app's lifespan. Prints
    `ready <instance> <port>` once it listens. Exit 0 on a clean stop, 2 on a refusal, 1 when it cannot listen."""
    from datetime import datetime, timezone

    from dockitchen.server import diagnostics, gate, housekeeping, statedir
    if _check_only():
        # The refusals only: lock and port, nothing started.
        os.environ["DOCKITCHEN_SERVER"] = "1"
        _set_plugins_env(cfg)
        try:
            config_mod.validate(cfg)
            gate.trusted_proxies(cfg)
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
    state = {"starting": True, "watchdog": False, "limit": _stop_limit()}
    held: list[Prepared] = []

    def stopping() -> None:
        """The first signal: stop the executor now (no pass after this one), and bound the whole stop. A second one:
        stop the running jobs now, without waiting for them."""
        for p in held:
            p.executor.halt()
            if state["watchdog"]:
                p.executor.hurry()
        if not state["watchdog"]:
            state["watchdog"] = True
            _watchdog(state["limit"], held)

    def on_signal(signum, _frame):
        stopping()
        if state["starting"]:   # during startup: unwind prepare(), which undoes what it did (Postgres, locks)
            raise _Shutdown(signum)
        stop.set()

    class _Server(diagnostics.GuardedServer):       # loop_guard: a connection whose close failed never spins the loop
        def handle_exit(self, sig, frame) -> None:
            # uvicorn's own handler while it serves: the executor stops before uvicorn waits for open connections
            # (up to GRACEFUL_SHUTDOWN_S) and before the lifespan and prepare() stop it and then Postgres
            stopping()
            # and open streams end now, not at the lifespan's stop, which uvicorn runs only after its wait for open
            # connections: with the web app open, every stop waited the whole GRACEFUL_SHUTDOWN_S and then cancelled
            # the stream mid-chunk (0.7.1); an MCP client's GET stream ends here too (0.7.2)
            end_streams(self.config.app)
            super().handle_exit(sig, frame)

        async def startup(self, sockets=None) -> None:
            await super().startup(sockets)
            if stop.is_set():       # a signal between startup's end and uvicorn taking the handlers over
                self.should_exit = True
            elif self.started:
                print(f"ready {cfg.instance} {cfg.port}", flush=True)

    old = {s: signal.signal(s, on_signal) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        try:
            gate.trusted_proxies(cfg)       # refused here, before prepare() starts Postgres
            prepared = prepare(cfg, held)
            _owner_and_admins(cfg)
            try:
                housekeeping.run_due(prepared.engine, cfg, datetime.now(timezone.utc), prepared.executor.housekeeping)
            except Exception:       # noqa: BLE001 - housekeeping never stops the server; the executor retries it
                LOG.exception("housekeeping at start failed")
            app = create_app(cfg, executor=prepared.executor, keys=prepared.keys)
            if stops_jobs():        # S2: an old unit's shorter TimeoutStopSec bounds the stop too
                unit = _unit_timeout()
                warn_short_unit_timeout(unit)
                state["limit"] = stop_budget(state["limit"], unit)
        except (ValueError, statedir.AlreadyRunning, statedir.PortTaken, _NoOwner) as e:
            print(f"dockitchen serve: {e}", file=sys.stderr)
            return 2
        server = _Server(uvicorn_config(cfg, app, log_config=diagnostics.log_config()))     # timestamped lines
        diagnostics.dump_threads_on_sigusr1()      # `kill -USR1 <pid>`: every thread's stack into serve's log
        state["starting"] = False
        if stop.is_set():
            return 0
        try:
            server.run()        # uvicorn takes SIGTERM/SIGINT over while it serves and shuts down gracefully
        except SystemExit:
            pass                # uvicorn exits this way when it cannot bind
        if not server.started:
            print(f"dockitchen serve: instance {cfg.instance!r} could not start: it could not listen on "
                  f"{cfg.host}:{cfg.port}, or the app's startup failed (see the log above)", file=sys.stderr)
            return 1
    except _Shutdown:
        pass
    finally:
        state["starting"] = False
        for s, h in old.items():
            signal.signal(s, h)
        for p in held:
            p.close()
    return 0
