"""Step 2.6 M1, Task 23: the audit log (C7, C23): sign-ins, denials, token use, publishes, settings changes and model
spend; one `token_used` per token per hour; a year of retention; never a secret."""
from __future__ import annotations

import datetime as dt
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.http import Live, post, request, sign_in_raw
from dockitchen import jobs, portable
from dockitchen.server import accounts, audit, db, dbupgrade, housekeeping
from dockitchen.server.config import ServerConfig
from dockitchen.server.models import AuditRecord, Job

from .harness import OWNER_EMAIL
from .mcp_helpers import token_for
from .test_executor import ME, _req, clock, engines, mk, ws  # noqa: F401 - fixtures

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

NOW = dt.datetime(2026, 12, 18, 12, 30, tzinfo=dt.UTC)


def rows(s, *actions):
    with s["app"].state.sessionmaker() as d:
        q = select(AuditRecord).order_by(AuditRecord.id)
        if actions:
            q = q.where(AuditRecord.action.in_(actions))
        return list(d.scalars(q))


def user_live(s, email="user@example.com", password="another long passphrase"):
    with s["app"].state.sessionmaker() as d:
        accounts.create(d, email, "U", "password", "user", password=password, approved_by="owner")
        d.commit()
    return Live(s["port"], *sign_in_raw(s["port"], email, password), Path("."), None, s)


def test_audit_records_signin_and_token_and_publish(served):
    s = served()
    request(s["port"], "POST", "/signin", {"Origin": s["url"], "Content-Type": "application/json", "X-DocKitchen-CSRF": "x"},
            "{}")                                                       # refused before it is a sign-in attempt
    cookies, csrf = sign_in_raw(s["port"])
    ok = rows(s, "signin")
    assert len(ok) == 1 and ok[0].user_id == s["owner"].user_id and ok[0].account_id == s["owner"].id
    with pytest.raises(AssertionError):
        sign_in_raw(s["port"], OWNER_EMAIL, "wrong password at all")
    assert len(rows(s, "signin_failed")) == 1
    live = Live(s["port"], cookies, csrf, Path("."), None, s)
    assert post(live, "/signout").status == 200
    assert len(rows(s, "signout")) == 1
    # token_created / token_revoked (Task 20) and publish (Task 24) write through the same call
    with s["app"].state.sessionmaker() as d:
        audit.record(d, "token_created", s["owner"], name="laptop", expires="2027-01-01")
        audit.record(d, "token_revoked", s["owner"], name="laptop")
        audit.record(d, "publish", s["owner"], doc="alpha", target="site")
    assert [r.action for r in rows(s, "token_created", "token_revoked", "publish")] == [
        "token_created", "token_revoked", "publish"]
    assert rows(s, "publish")[0].fields == {"doc": "alpha", "target": "site"}


def test_audit_records_denial_and_token_use(served):
    s = served()
    user = user_live(s)
    assert post(user, "/api/settings/models", {"writer": "claude-haiku-5-5"}).status == 403
    denied = rows(s, "denied")
    assert len(denied) == 1 and denied[0].user_id == "user" and "admin" in denied[0].fields["reason"]
    # the same refusal again within the minute is not a second row; a CSRF failure is a different one
    post(user, "/api/settings/models", {"writer": "claude-haiku-5-5"})
    assert len(rows(s, "denied")) == 1
    r = request(user.port, "POST", "/api/settings/models",
                {"Cookie": user.cookies, "Origin": user.origin, "Content-Type": "application/json"}, "{}")
    assert r.status == 403
    assert any("CSRF" in d.fields["reason"] for d in rows(s, "denied"))
    # a cross-site request is refused by the gate and audited without an account
    r = request(s["port"], "GET", "/api/settings", {"Sec-Fetch-Site": "cross-site", "Cookie": user.cookies})
    assert r.status == 403
    assert any(d.account_id is None and "cross-site" in d.fields["reason"] for d in rows(s, "denied"))
    # an admin MCP tool called by a user
    tok = token_for(s, account_id=uuid.UUID(_account_id(s, "user@example.com")))
    import httpx
    from .mcp_helpers import ACCEPT, PROTOCOL
    h = {"Authorization": f"Bearer {tok}", "Accept": ACCEPT, "Content-Type": "application/json",
         "MCP-Protocol-Version": PROTOCOL}
    init = httpx.post(s["url"] + "/mcp", headers=h, timeout=30, json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
    assert init.status_code == 200
    for i in (2, 3):
        c = httpx.post(s["url"] + "/mcp", headers={**h, "Mcp-Session-Id": init.headers.get("mcp-session-id", "")},
                       timeout=30, json={"jsonrpc": "2.0", "id": i, "method": "tools/list"})
        assert c.status_code == 200
    used = rows(s, "token_used")
    assert len(used) == 1 and used[0].user_id == "user"                  # two calls, one token, one hour: one row
    # a new UTC hour writes another
    with s["app"].state.sessionmaker() as d:
        acct = d.scalar(select(accounts.Account).where(accounts.Account.user_id == "user"))
        jti = d.scalar(text("SELECT jti FROM oauth_token WHERE account_id = :a"), {"a": acct.id})
        later = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
        assert audit.token_used(d, acct, jti=jti, now=later) is True
        assert audit.token_used(d, acct, jti=jti, now=later) is False
    assert len(rows(s, "token_used")) == 2


def _account_id(s, email):
    with s["app"].state.sessionmaker() as d:
        return str(d.scalar(select(accounts.Account.id).where(accounts.Account.email == email)))


def _mcp_calls(s, token, n=2):
    import httpx

    from .mcp_helpers import ACCEPT, PROTOCOL
    h = {"Authorization": f"Bearer {token}", "Accept": ACCEPT, "Content-Type": "application/json",
         "MCP-Protocol-Version": PROTOCOL}
    init = httpx.post(s["url"] + "/mcp", headers=h, timeout=30, json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
    assert init.status_code == 200, init.text
    for i in range(2, 2 + n):
        c = httpx.post(s["url"] + "/mcp", headers={**h, "Mcp-Session-Id": init.headers.get("mcp-session-id", "")},
                       timeout=30, json={"jsonrpc": "2.0", "id": i, "method": "tools/list"})
        assert c.status_code == 200


def test_oauth_and_pat_each_write_one_token_used_per_window(served, caplog):
    """On a database that has applied 0005 (PAT `last_used`, bigint) and then 0006: the hour is kept in `audited_at`."""
    from dockitchen.server import pat
    s = served()
    with s["app"].state.sessionmaker() as d:
        token, _ = pat.create(d, d.get(accounts.Account, s["owner"].id), "mcp", instance=s["cfg"].instance)
    oauth = token_for(s)
    with caplog.at_level("ERROR"):
        _mcp_calls(s, oauth)
        _mcp_calls(s, token)
    used = rows(s, "token_used")
    assert sorted(r.fields["kind"] for r in used) == ["oauth", "pat"]
    assert not [r for r in caplog.records if r.name.startswith("dockitchen.server.audit") or r.exc_info]
    with s["app"].state.sessionmaker() as d:
        assert d.scalar(text("SELECT count(*) FROM oauth_token WHERE audited_at IS NOT NULL")) == 2
        h = d.scalar(text("SELECT audited_at FROM oauth_token WHERE kind = 'pat'"))
        assert h is not None
        # the next UTC hour writes again for each, and "last_used" stays the PAT's own business
        later = dt.datetime.fromtimestamp(h, dt.UTC) + dt.timedelta(hours=1)
        who = d.get(accounts.Account, s["owner"].id)
        assert audit.token_used(d, who, token_hash=__import__("dockitchen.server.oauth.tokens",
                                                              fromlist=["x"]).sha256(token), now=later) is True
    assert len(rows(s, "token_used")) == 3


def test_job_spend_recorded_on_settle(mk, ws, clock, engines):  # noqa: F811
    ex = mk()
    with db_for(ex) as d:
        accounts.create(d, "aarthy@example.com", "Aarthy", "password", "user", password="a long passphrase here",
                        approved_by="owner", user_id="aarthy")
        d.commit()
    out = ex.submit(_req(ws, n=1))
    with Session(ex.engine) as sess:
        row = sess.get(Job, out["job"])
        row.status, row.claimed = "running", clock()
        sess.commit()
    d = ws.root / jobs.DIR / out["job"]
    (d / "log.txt").write_text("dockitchen-progress: call done 1.5\ndockitchen-progress: call done 2.5\n")
    jobs._update(d, status="done", cost_usd=1.25)
    ex.tick()
    with Session(ex.engine) as sess:
        spend = list(sess.scalars(select(AuditRecord).where(AuditRecord.action == "job_spend")))
    assert len(spend) == 1
    f = spend[0].fields
    assert f["job"] == out["job"] and f["calls"] == 2 and f["cost_usd"] == 1.25 and f["backend"] == "claude-cli"
    assert spend[0].user_id == "aarthy"


class db_for:
    def __init__(self, ex):
        self.s = Session(ex.engine)

    def __enter__(self):
        return self.s

    def __exit__(self, *a):
        self.s.close()


def test_audit_retention_batches_its_delete(pg, monkeypatch):
    engine = db.init_engine(pg)
    dbupgrade.upgrade(engine)
    monkeypatch.setattr(audit, "DELETE_BATCH", 7)
    now = dt.datetime(2026, 12, 18, 12, 0, tzinfo=dt.UTC)
    with Session(engine) as s:
        s.add_all([AuditRecord(action="signin", at=now - dt.timedelta(days=400)) for _ in range(20)]
                  + [AuditRecord(action="signin", at=now)])
        s.commit()
        audit.delete_old_audit(s, now, None)
        s.commit()
        assert s.scalar(text("SELECT count(*) FROM audit_log")) == 1
    engine.dispose()


def test_audit_retention_deletes_over_1_year(pg):
    engine = db.init_engine(pg)
    dbupgrade.upgrade(engine)
    now = dt.datetime(2026, 12, 18, 12, 0, tzinfo=dt.UTC)
    with Session(engine) as s:
        s.add_all([AuditRecord(action="signin", at=now - dt.timedelta(days=366)),
                   AuditRecord(action="signin", at=now - dt.timedelta(days=364)),
                   AuditRecord(action="denied", at=now)])
        s.commit()
    cfg = ServerConfig(state_dir=Path("/nonexistent"), workspace=Path("/nonexistent"), single_user=True,
                       public_url="http://127.0.0.1:1")
    assert housekeeping.run_due(engine, cfg, now, {}) is True
    with Session(engine) as s:
        left = sorted((r.action, (now - r.at).days) for r in s.scalars(select(AuditRecord)))
    assert left == [("denied", 0), ("signin", 364)]
    engine.dispose()


def test_audit_never_holds_token_or_password(pg):
    engine = db.init_engine(pg)
    dbupgrade.upgrade(engine)
    with Session(engine) as s:
        audit.record(s, "signin_failed", None, password="hunter2", token="dkp_x_abcdefghijkl", access_token="a",
                     cookie="dk_session=zzz", authorization="Bearer abc.def", csrf="c", api_key="k",
                     note="used dkp_default_abcdefghijklmnop and sk-ant-oat01-abcdefghijkl and Bearer abc123",
                     nested={"refresh_token": "r", "client_id": "keep-me", "list": ["Bearer q", 3]},
                     jwt="eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.sig", token_id="42", ip="127.0.0.1")
    with Session(engine) as s:
        f = s.scalar(select(AuditRecord)).fields
    blob = str(f)
    for leak in ("hunter2", "dkp_", "sk-ant", "abc123", "Bearer", "zzz", "eyJ", "abc.def"):
        assert leak not in blob, (leak, f)
    assert f["password"] == f["token"] == f["cookie"] == "[redacted]"
    assert f["ip"] == "127.0.0.1" and f["token_id"] == "42" and f["nested"]["client_id"] == "keep-me"
    engine.dispose()


@pytest.mark.filterwarnings("error::sqlalchemy.exc.SAWarning")
def test_an_audit_row_stays_when_the_callers_transaction_rolls_back(pg):
    """0.7.1: the row is written in a transaction of its own, never a savepoint inside the caller's. A caller whose
    session sits on a connection with a transaction open (and work in it) rolls back: its work goes, the audit row
    stays, and SQLAlchemy never joins the two (its 'already in a transaction' SAWarning is an error here)."""
    engine = db.init_engine(pg)
    dbupgrade.upgrade(engine)
    with engine.connect() as conn:
        outer = conn.begin()
        with Session(bind=conn) as caller:
            caller.add(AuditRecord(action="signout", fields={"by": "the caller"}))
            caller.flush()
            audit.record(caller, "denied", None, reason="kept")
        outer.rollback()
    with Session(engine) as s:
        s.add(AuditRecord(action="signin", fields={}))      # a plain session with pending work, rolled back
        s.flush()
        audit.record(s, "denied", None, reason="kept too")
        s.rollback()
    with Session(engine) as s:
        got = [(r.action, r.fields.get("reason")) for r in s.scalars(select(AuditRecord).order_by(AuditRecord.id))]
    assert got == [("denied", "kept"), ("denied", "kept too")]
    engine.dispose()


@pytest.mark.filterwarnings("error::sqlalchemy.exc.SAWarning")
def test_an_audit_row_for_a_session_on_no_database_is_refused_and_logged(caplog):
    """0.7.1 (the SAWarning in test_serve_boot::test_body_limit): an app built with a stand-in executor has a
    MagicMock for an engine. The audit row was "committed" to the mock, its fake connection said it was already in a
    transaction and SQLAlchemy warned. A bind that is not a database is now refused, logged, never a silent write."""
    from unittest.mock import MagicMock
    audit.record(Session(MagicMock()), "denied", None, reason="x")
    assert "could not write the audit row for denied" in caplog.text
    assert "not a database engine" in caplog.text


def test_audit_filter_on_publish_and_unpublish_takes_the_agent_rows_too(pg):
    """0.6.5 review: filtering on `publish` shows `publish_live_by_agent` too, and `unpublish` shows
    `unpublish_live_by_agent`; every other action is still matched exactly."""
    from dockitchen.server import admin_ops
    engine = db.init_engine(pg)
    dbupgrade.upgrade(engine)
    names = ("publish", "publish_live_by_agent", "publish_refused", "unpublish", "unpublish_live_by_agent",
             "unpublish_refused", "signin")
    with Session(engine) as s:
        s.add_all([AuditRecord(action=a) for a in names])
        s.commit()
        got = lambda action: sorted(r["action"] for r in admin_ops.audit_rows(s, action=action))  # noqa: E731
        assert got("publish") == ["publish", "publish_live_by_agent"]
        assert got("unpublish") == ["unpublish", "unpublish_live_by_agent"]
        assert got("publish_live_by_agent") == ["publish_live_by_agent"]
        assert got("publish_refused") == ["publish_refused"]
        assert got("signin") == ["signin"]
    engine.dispose()


def test_blocked_plugins_go_in_the_audit_log_once_the_database_is_up(pg):
    """P2 logs each installed plugin the allowlist blocks at start; prepare() also writes a `plugin_blocked` row for
    each once the database is up (server._audit_blocked_plugins)."""
    from dockitchen import server
    engine = db.init_engine(pg)
    dbupgrade.upgrade(engine)
    server._audit_blocked_plugins(engine, [])
    server._audit_blocked_plugins(engine, [{"plugin": "ghost", "package": "dockitchen-ghost", "version": "0.1.0",
                                            "reason": "not allowed on this server"}])
    with Session(engine) as s:
        got = list(s.scalars(select(AuditRecord).where(AuditRecord.action == "plugin_blocked")))
    assert len(got) == 1 and got[0].account_id is None
    assert got[0].fields == {"plugin": "ghost", "package": "dockitchen-ghost", "version": "0.1.0",
                             "reason": "not allowed on this server"}
    engine.dispose()
