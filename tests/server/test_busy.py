"""Step 2.6 M0, Task 10: the busy result a second request for a busy document gets."""
from __future__ import annotations

import datetime as dt

import pytest

from dockitchen.server import busy
from dockitchen.server.models import Job


def row(via="mcp", tool="draft"):
    return Job(id="j20261218-140301-abcdef", tool=tool, doc="alpha", via=via, status="running",
               started=dt.datetime(2026, 12, 18, 14, 3, 1, tzinfo=dt.timezone.utc))


def test_busy_line_names_client():
    out = busy.busy_result(row("mcp"), "Aarthy")
    assert out == {"busy": True, "by": "Aarthy", "via": "via Claude Code", "action": "First draft",
                   "started_at": "2026-12-18T14:03:01+00:00", "job": "j20261218-140301-abcdef",
                   "line": "Busy: Aarthy (via Claude Code) is running First draft (started 14:03)",
                   "next": "call job_status j20261218-140301-abcdef or try again when it finishes"}
    app = busy.busy_result(row("app", "review"), "Chris")
    assert app["via"] == "in the web app"
    assert app["line"] == "Busy: Chris (in the web app) is running Review (started 14:03)"


def test_busy_falls_back_to_created_when_not_started():
    r = Job(id="j20261218-140301-abcdef", tool="draft", doc="alpha", via="app", status="queued",
            created=dt.datetime(2026, 12, 18, 9, 30, tzinfo=dt.timezone.utc))
    assert busy.busy_result(r, "Chris")["started_at"] == "2026-12-18T09:30:00+00:00"


def test_exceptions_carry_their_result():
    for cls in (busy.Busy, busy.BudgetExceeded):
        e = cls({"busy": True})
        assert e.result == {"busy": True} and isinstance(e, Exception)
    with pytest.raises(busy.Busy):
        raise busy.Busy({"x": 1})
