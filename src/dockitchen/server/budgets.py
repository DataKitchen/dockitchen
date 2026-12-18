"""Budgets: a per-person daily cap on model calls (all backends) and a monthly cap on API spend, both in UTC (C19).

`check` is asked twice for a job: at submit (the queue it joins counts) and at claim (only what was claimed since
midnight UTC counts, so a row held over a midnight is judged against the new day). It raises `BudgetExceeded`, whose
`.result` is what the web app and the MCP tools show: `{error, budget, resets_at, line}`."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dockitchen.server.busy import BudgetExceeded
from dockitchen.server.config import SUBSCRIPTION_BACKENDS, Budgets
from dockitchen.server.models import Job

UTC = timezone.utc


def _utc(now: datetime) -> datetime:
    return now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)


def day_start(now: datetime) -> datetime:
    """00:00:00 UTC of `now`'s UTC date, whatever the server's local zone."""
    n = _utc(now)
    return n.replace(hour=0, minute=0, second=0, microsecond=0)


def month_start(now: datetime) -> datetime:
    return day_start(now).replace(day=1)


def _next_month(now: datetime) -> datetime:
    m = month_start(now)
    return m.replace(year=m.year + 1, month=1) if m.month == 12 else m.replace(month=m.month + 1)


def kind_of(backend: str) -> Literal["subscription", "api", "none"]:
    """A job row's backend kind: claude-cli and codex-cli are subscriptions; no backend is "none"; every other one
    (anthropic, litellm, anything unknown) is API spend, so its cost counts toward the monthly cap."""
    from dockitchen.backends import _canon
    if not backend:
        return "none"
    return "subscription" if _canon(backend) in SUBSCRIPTION_BACKENDS else "api"


def _refuse(budget: str, message: str, resets_at: datetime) -> BudgetExceeded:
    return BudgetExceeded({"error": message, "budget": budget, "resets_at": resets_at.isoformat(), "line": message,
                           "next": f"try again after {resets_at:%Y-%m-%d %H:%M} UTC, or ask an admin to raise the budget"})


def monthly_spend(session: Session, now: datetime, kind_of: Callable[[str], str] | None = None,
                  inflight: Callable[[Job], float] | None = None) -> float:
    """API spend since the first of the month: the `cost_usd` of rows claimed (or, for a held-over one, created) then,
    plus (`inflight`) what each running API row has spent so far, so the cap sees the calls in progress."""
    when = func.coalesce(Job.claimed, Job.created)
    rows = session.execute(select(Job.backend, func.coalesce(func.sum(Job.cost_usd), 0))
                           .where(when >= month_start(now), Job.cost_usd.is_not(None)).group_by(Job.backend)).all()
    total = float(sum(v for b, v in rows if kind_of is None or kind_of(b or "") == "api"))
    if inflight is not None:
        for row in session.scalars(select(Job).where(Job.status == "running")):
            if kind_of is None or kind_of(row.backend or "") == "api":
                total += inflight(row)
    return total


def check(session: Session, requester_id: str, backend_kind: str, estimate: int, now: datetime, b: Budgets, *,
          at: Literal["submit", "claim"], exclude_job: str | None = None,
          kind_of: Callable[[str], str] | None = None, inflight: Callable[[Job], float] | None = None) -> None:
    """Raise `BudgetExceeded` when the requester's job may not start (claim) or be queued (submit).

    Daily: the calls of the requester's rows claimed since midnight UTC, plus (at submit) their queued rows, plus
    `estimate`, must be at most `daily_calls`. Monthly (API backends only, `kind_of` maps a row's backend to its kind;
    without it every row counts; `inflight` prices a running row's calls so far): spend this month must stay below `api_monthly_usd`."""
    now = _utc(now)
    estimate = estimate or 0

    def total(*where) -> int:
        q = select(func.coalesce(func.sum(Job.estimate_calls), 0)).where(Job.requester_id == requester_id, *where)
        if exclude_job is not None:
            q = q.where(Job.id != exclude_job)
        return int(session.scalar(q))

    used = total(Job.claimed >= day_start(now))
    if at == "submit":
        used += total(Job.status == "queued", Job.claimed.is_(None))
    if used + estimate > b.daily_calls:
        reset = day_start(now) + timedelta(days=1)
        raise _refuse("daily", f"budget reached: {used} of {b.daily_calls} model calls today "
                               f"({estimate} more requested)", reset)
    if backend_kind == "api":
        spent = monthly_spend(session, now, kind_of, inflight)
        if spent >= b.api_monthly_usd:
            raise _refuse("monthly", f"budget reached: ${spent:.2f} of ${b.api_monthly_usd:.2f} this month",
                          _next_month(now))
