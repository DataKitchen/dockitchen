"""Daily housekeeping (C18): `run_due` runs every job in `JOBS` once when the UTC date has changed since its last run,
and always on its first call. `run()` calls it once at start (C25 step 2); the executor thread calls it from every
`tick()`, sharing the same state (`Executor.housekeeping`), so the start run is not repeated the same day.

Each job gets its own database session, committed when it returns and rolled back when it raises; a job that raises
is logged and the others still run. A day on which a job failed is tried again an hour later (`RETRY_S`), not at every
tick, until every job has run cleanly. A job takes `(session, now, cfg)`, `now` an aware UTC datetime.

The jobs:
- `delete_unused_clients` (Task 18, Review Focus 2): OAuth clients that got no token within 24 hours of registering
  (Claude Code registers one per sign-in, so abandoned ones pile up). Their codes go with them. "Used" is
  `first_token_at`, set at the first code exchange and never cleared: a client whose families expired and were pruned
  stays, because Claude Code keeps its client_id and starts the next sign-in with it.
- `delete_expired_codes`: authorization codes past their five minutes (a used code is deleted when it is used).
- `delete_dead_tokens`: token families past their 30 days, and families whose refresh token was revoked more than a
  day ago once their access tokens have expired. Every refresh adds a row, so a live sign-in adds 24 a day; a dead
  family's rows can never be used again (a refresh is refused once the family expired or was revoked, and so is an
  access token whose row is gone).
- `prune_sessions`: web sessions past their expiry (`sessions.prune`).
- `warn_expiring_pats` (Task 20): one log warning per personal access token within 7 days of expiring
  (`pat.expiring`), then the token is marked warned. The token jobs above never touch a PAT row (B4).
- `expire_join_requests` (Task 28): `pending` accounts (requests to join) whose request is more than
  `join.STALE_DAYS` (30) days old. Approved, disabled and older pending rows without a request date stay.
- `run_ci` (Task 36): with `ci.schedule: daily`, one `ci` job for the executor in `state["executor"]`, the day's first
  run: it covers the commits since the last one (`ci_action`). It is not in `JOBS` (it needs the executor, not a session).
Task 23 adds `delete_old_audit` (rows past 365 days) and `warn_expiring_subscription`.
"""
from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable

from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from dockitchen.server import audit, join, pat, sessions, settings_models
from dockitchen.server.config import ServerConfig
from dockitchen.server.models import Account
from dockitchen.server.oauth import tokens
from dockitchen.server.oauth.models import CODE_TTL_S, OAuth2AuthorizationCode, OAuth2Client, OAuth2Token

LOG = logging.getLogger("dockitchen.server.housekeeping")

UNUSED_CLIENT_S = 24 * 3600
DAY_S = 86400
RETRY_S = 3600


def _epoch(now: dt.datetime) -> int:
    return int(now.timestamp())


def delete_unused_clients(session: Session, now: dt.datetime, cfg: ServerConfig) -> None:  # noqa: ARG001
    n = session.execute(delete(OAuth2Client).where(OAuth2Client.first_token_at.is_(None),
                                                   OAuth2Client.client_id_issued_at
                                                   < _epoch(now) - UNUSED_CLIENT_S)).rowcount
    if n:
        LOG.info("deleted %d OAuth clients that got no token within 24 hours", n)


def delete_expired_codes(session: Session, now: dt.datetime, cfg: ServerConfig) -> None:  # noqa: ARG001
    session.execute(delete(OAuth2AuthorizationCode).where(OAuth2AuthorizationCode.auth_time + CODE_TTL_S
                                                          < _epoch(now)))


def delete_dead_tokens(session: Session, now: dt.datetime, cfg: ServerConfig) -> None:  # noqa: ARG001
    t = _epoch(now)
    expired = OAuth2Token.family_issued_at + tokens.REFRESH_TTL_S < t - DAY_S
    revoked = ((OAuth2Token.refresh_revoked_at != 0) & (OAuth2Token.refresh_revoked_at < t - DAY_S)
               & (OAuth2Token.issued_at + OAuth2Token.expires_in <= t))
    # Only OAuth rows: a PAT is its own one-row "family" that lives up to 90 days, past the refresh TTL (B4).
    dead = select(OAuth2Token.family_id).where(OAuth2Token.kind == "oauth", expired | revoked)
    # A family goes whole: rows of a family whose newest row is still live stay (reuse detection reads them).
    live = select(OAuth2Token.family_id).where(~(expired | revoked))
    n = session.execute(delete(OAuth2Token).where(OAuth2Token.kind == "oauth", OAuth2Token.family_id.in_(dead),
                                                  OAuth2Token.family_id.not_in(live))).rowcount
    if n:
        LOG.info("deleted %d rows of dead OAuth token families", n)


def prune_sessions(session: Session, now: dt.datetime, cfg: ServerConfig) -> None:  # noqa: ARG001
    sessions.prune(session, now)


def warn_expiring_pats(session: Session, now: dt.datetime, cfg: ServerConfig) -> None:  # noqa: ARG001
    for row, account in pat.expiring(session, now):
        LOG.warning("personal access token %r of %s expires on %s", row.name, account.user_id,
                    dt.datetime.fromtimestamp(row.issued_at + row.expires_in, dt.UTC).date())
        row.warned_at = _epoch(now)


def expire_join_requests(session: Session, now: dt.datetime, cfg: ServerConfig) -> None:  # noqa: ARG001
    cutoff = now - dt.timedelta(days=join.STALE_DAYS)
    n = session.execute(delete(Account).where(Account.state == "pending", Account.requested_at < cutoff)).rowcount
    if n:
        LOG.info("deleted %d requests to join older than %d days", n, join.STALE_DAYS)


def _check_model_credential(session, now: dt.datetime, cfg: ServerConfig) -> None:
    """settings_models.check_model_credential, looked up at each run (D1a)."""
    settings_models.check_model_credential(session, now, cfg)


def delete_stale_uploads(session: Session, now: dt.datetime, cfg: ServerConfig) -> None:  # noqa: ARG001
    """Image upload links past their ten minutes, sent or not (0.6.2): every upload call sweeps them too; this catches
    the ones left when nobody called again."""
    from dockitchen import uploads
    uploads.sweep(cfg.workspace, now.timestamp())


JOBS: list[Callable[[Session, dt.datetime, ServerConfig], None]] = [
    delete_unused_clients, delete_expired_codes, delete_dead_tokens, prune_sessions,
    warn_expiring_pats, audit.delete_old_audit, settings_models.warn_expiring_subscription, _check_model_credential, expire_join_requests,
    delete_stale_uploads,
]


def _run_ci(cfg: ServerConfig, state: dict) -> bool:
    """Start the scheduled ci run, when the config asks for one and an executor is there to take it; False when it
    failed (logged), so the day is tried again an hour later like any housekeeping job."""
    executor = state.get("executor")
    if cfg.ci.schedule != "daily" or executor is None:
        return True
    from dockitchen.server import ci_action
    from dockitchen.server.busy import Busy
    try:
        out = ci_action.start(executor, cfg, None)
        LOG.info("scheduled ci run: %s", out.get("line") or out.get("status"))
    except Busy:
        LOG.info("scheduled ci run skipped: one is still running")     # today's range joins the next run's
    except Exception:       # noqa: BLE001 - one failing job must not stop the others
        LOG.exception("the scheduled ci run failed to start")
        return False
    return True


def run_due(engine: Engine, cfg: ServerConfig, now: dt.datetime, state: dict) -> bool:
    """Run every job when `now`'s UTC date differs from the last clean run's (and on the first call), at most once an
    hour while a job keeps failing. True when they ran."""
    day = now.astimezone(dt.UTC).date()
    if state.get("day") == day:
        return False
    retry = state.get("retry_at")
    if retry is not None and now < retry:
        return False
    failed = False
    if not _run_ci(cfg, state):
        failed = True
    for job in list(JOBS):
        try:
            with Session(engine) as session:
                try:
                    job(session, now, cfg)
                    session.commit()
                except BaseException:
                    session.rollback()
                    raise
        except Exception:       # noqa: BLE001 - one failing job (or its rollback) must not stop the others
            failed = True
            LOG.exception("housekeeping job %s failed", getattr(job, "__name__", job))
    if failed:
        state["retry_at"] = now + dt.timedelta(seconds=RETRY_S)
    else:
        state["day"] = day
        state.pop("retry_at", None)
    return True
