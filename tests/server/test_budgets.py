"""Step 2.6 M0, Task 11: the per-person daily call budget and the API monthly cap."""
from __future__ import annotations

import datetime as dt
import os
import time
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from dockitchen import jobs
from dockitchen.server import budgets, dbupgrade
from dockitchen.server.busy import BudgetExceeded
from dockitchen.server.config import Budgets
from dockitchen.server.models import Job

UTC = dt.timezone.utc
B = Budgets(daily_calls=200, api_monthly_usd=500.0)


@pytest.fixture
def sess(pg):
    eng = create_engine(pg)
    dbupgrade.upgrade(eng)
    with Session(eng) as s:
        yield s
    eng.dispose()


_n = [0]


def add(s, who, calls, claimed=None, status=None, cost=None, backend="claude-cli"):
    _n[0] += 1
    s.add(Job(id=f"j{_n[0]}", tool="draft", requester_id=who, backend=backend, estimate_calls=calls, claimed=claimed,
              status=status or ("running" if claimed else "queued"), cost_usd=cost))
    s.flush()
    return f"j{_n[0]}"


def check(s, who, n, now, at="submit", kind="subscription", **kw):
    budgets.check(s, who, kind, n, now, B, at=at, **kw)


# Windows has no time.tzset, so a test cannot move this process's local zone there; the UTC day is still checked on
# Windows by every other test here.
NEEDS_TZSET = pytest.mark.skipif(not hasattr(time, "tzset"), reason="Windows has no time.tzset to change the local zone")


@NEEDS_TZSET
def test_day_start_is_midnight_utc_whatever_the_local_zone(monkeypatch):
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    try:
        now = dt.datetime(2026, 12, 18, 23, 59, tzinfo=UTC)
        assert budgets.day_start(now) == dt.datetime(2026, 12, 18, 0, 0, tzinfo=UTC)
        la = now.astimezone(dt.timezone(dt.timedelta(hours=-8)))
        assert budgets.day_start(la) == dt.datetime(2026, 12, 18, 0, 0, tzinfo=UTC)
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_daily_budget_refuses_201st_call(sess):
    now = dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    add(sess, "a", 120, claimed=now)
    check(sess, "a", 80, now)
    with pytest.raises(BudgetExceeded) as e:
        check(sess, "a", 81, now)
    r = e.value.result
    assert r["budget"] == "daily"
    assert r["resets_at"] == "2026-12-19T00:00:00+00:00"
    assert r["error"].startswith("budget reached")
    assert "200" in r["error"]


@NEEDS_TZSET
def test_budget_rechecked_at_claim_on_new_utc_day(sess, monkeypatch):
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    try:
        d1 = dt.datetime(2026, 12, 18, 23, 59, tzinfo=UTC)
        add(sess, "a", 150, claimed=dt.datetime(2026, 12, 18, 9, 0, tzinfo=UTC))
        check(sess, "a", 50, d1)
        queued = add(sess, "a", 50)
        with pytest.raises(BudgetExceeded):
            check(sess, "a", 10, d1)
        d2 = dt.datetime(2026, 12, 19, 0, 1, tzinfo=UTC)
        check(sess, "a", 50, d2, at="claim", exclude_job=queued)
        row = sess.get(Job, queued)
        row.status, row.claimed = "running", d2
        sess.flush()
        d2b = dt.datetime(2026, 12, 19, 0, 2, tzinfo=UTC)
        check(sess, "a", 150, d2b)
        with pytest.raises(BudgetExceeded):
            check(sess, "a", 151, d2b)
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_claim_refused_row_stays_over_budget_until_next_day(sess):
    now = dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    add(sess, "a", 190, claimed=now)
    q = add(sess, "a", 20)
    with pytest.raises(BudgetExceeded):
        check(sess, "a", 20, now, at="claim", exclude_job=q)
    check(sess, "a", 20, dt.datetime(2026, 12, 19, 0, 0, tzinfo=UTC), at="claim", exclude_job=q)


def test_claimed_row_not_counted_twice(sess):
    now = dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    add(sess, "a", 100, claimed=now)
    mine = add(sess, "a", 100, claimed=now)      # the row being claimed: already marked claimed
    check(sess, "a", 100, now, at="claim", exclude_job=mine)
    with pytest.raises(BudgetExceeded):
        check(sess, "a", 100, now)                # at submit nothing is excluded: 200 used + 100


def test_budget_per_person(sess):
    now = dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    add(sess, "a", 200, claimed=now)
    check(sess, "b", 200, now)
    with pytest.raises(BudgetExceeded):
        check(sess, "a", 1, now)


def test_monthly_cap_only_for_api_backends(sess):
    now = dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    add(sess, "a", 1, claimed=dt.datetime(2026, 12, 2, tzinfo=UTC), cost=Decimal("500.0"), backend="anthropic-api")
    add(sess, "b", 1, claimed=dt.datetime(2026, 11, 30, 23, 0, tzinfo=UTC), cost=Decimal("900"), backend="anthropic-api")
    kind_of = lambda b: "api" if b == "anthropic-api" else "subscription"       # noqa: E731
    with pytest.raises(BudgetExceeded) as e:
        budgets.check(sess, "c", "api", 1, now, B, at="submit", kind_of=kind_of)
    r = e.value.result
    assert r["budget"] == "monthly"
    assert r["resets_at"] == "2027-01-01T00:00:00+00:00"
    assert "$500.00 of $500.00 this month" in r["error"]
    budgets.check(sess, "c", "subscription", 1, now, B, at="submit", kind_of=kind_of)
    # the same spend on a subscription backend is not API spend
    add(sess, "a", 1, claimed=now, cost=Decimal("50"), backend="claude-cli")
    budgets.check(sess, "c", "api", 1, now, Budgets(200, 550.0), at="submit", kind_of=kind_of)


def test_monthly_cap_below_not_at(sess):
    now = dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    add(sess, "a", 1, claimed=now, cost=Decimal("499.99"), backend="anthropic-api")
    budgets.check(sess, "a", "api", 1, now, B, at="submit")


def test_spend_sums_cost_lines_of_the_jobs_own_calls(tmp_path, monkeypatch):
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))
    runs = tmp_path / "beta" / "build" / "s1" / "runs"
    new, old = runs / "r2", runs / "r1"
    for d, body in ((new, "call 1: backend x\n  cost: $0.0125\ncall 2: backend x\n  cost: $0.0100\n"),
                    (old, "call 1: backend x\n  cost: $9.0000\n")):
        d.mkdir(parents=True)
        (d / "call.md").write_text(body)
    os.utime(old / "call.md", (time.time() - 3600,) * 2)
    assert jobs._spend(tmp_path, "beta", time.time() - 60) == pytest.approx(0.0225)
    assert jobs._spend(tmp_path, "gamma", time.time() - 60) is None


def test_monthly_cap_counts_running_api_jobs_spend_so_far(sess):
    now = dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    add(sess, "a", 1, claimed=now, cost=Decimal("300"), status="done", backend="anthropic-api")
    run = add(sess, "a", 1, claimed=now, backend="anthropic-api")
    kind_of = lambda b: "api" if b == "anthropic-api" else "subscription"       # noqa: E731
    budgets.check(sess, "c", "api", 1, now, B, at="submit", kind_of=kind_of)
    spent = {run: 150.0}
    budgets.check(sess, "c", "api", 1, now, B, at="submit", kind_of=kind_of, inflight=lambda r: spent[r.id])
    spent[run] = 200.0
    with pytest.raises(BudgetExceeded) as e:
        budgets.check(sess, "c", "api", 1, now, B, at="submit", kind_of=kind_of, inflight=lambda r: spent[r.id])
    assert "$500.00 of $500.00" in e.value.result["error"]


def test_litellm_spend_counts_toward_the_monthly_cap(sess, tmp_path, monkeypatch):
    """A litellm call under a server job writes a cost line `_spend` reads, and a litellm row is API spend."""
    import sys
    from types import SimpleNamespace as NS

    from dockitchen.backends import get_backend
    monkeypatch.setitem(sys.modules, "litellm", NS(
        completion=lambda **kw: NS(choices=[NS(message=NS(content="hi"))], model="anthropic/claude-opus-5-5",
                                   usage=NS(prompt_tokens=1_000_000, completion_tokens=1_000_000)),
        completion_cost=lambda resp: None))
    monkeypatch.setenv("DOCKITCHEN_SERVER_JOB", "1")
    c = get_backend("litellm").complete("s", "u", "anthropic/claude-opus-5-5")
    assert c.cost_usd == pytest.approx(24.0)
    from dockitchen.engine import runner
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))
    d = tmp_path / "beta" / "build" / "s1" / "runs" / "r1"
    d.mkdir(parents=True)
    (d / "call.md").write_text("call 1: backend litellm\n" + runner.cost_line(c) + "\n")
    spent = jobs._spend(tmp_path, "beta", time.time() - 60)
    assert spent == pytest.approx(24.0)
    assert budgets.kind_of("litellm") == "api" and budgets.kind_of("anthropic") == "api"
    assert budgets.kind_of("claude-cli") == "subscription" and budgets.kind_of("codex-cli") == "subscription"
    now = dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    add(sess, "a", 1, claimed=now, cost=Decimal(str(spent)), status="done", backend="litellm")
    budgets.check(sess, "c", "api", 1, now, Budgets(200, 25.0), at="submit", kind_of=budgets.kind_of)
    with pytest.raises(BudgetExceeded):
        budgets.check(sess, "c", "api", 1, now, Budgets(200, 24.0), at="submit", kind_of=budgets.kind_of)
