"""Step 2.6 M1, Task 18: housekeeping (C18): the daily jobs, run once at start and once per UTC day from the executor's
tick: unused OAuth clients, expired codes, dead token families and old web sessions."""
from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from dockitchen import portable
from dockitchen.server import accounts, db, dbupgrade, housekeeping, sessions
from dockitchen.server.config import ServerConfig
from dockitchen.server.executor import Executor
from dockitchen.server.models import Account, WebSession
from dockitchen.server.oauth import tokens
from dockitchen.server.oauth.models import CODE_TTL_S, OAuth2AuthorizationCode, OAuth2Client, OAuth2Token

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

UTC = dt.UTC
NOW = dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
EPOCH = int(NOW.timestamp())
HOUR = 3600


@pytest.fixture
def eng(pg):
    engine = db.init_engine(pg)
    dbupgrade.upgrade(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def cfg(tmp_path) -> ServerConfig:
    return ServerConfig(state_dir=tmp_path / "state", workspace=tmp_path, single_user=True,
                        public_url="http://127.0.0.1:8765")


@pytest.fixture
def owner(eng) -> Account:
    with Session(eng, expire_on_commit=False) as s:
        return accounts.create(s, "owner@example.com", "Owner", "local", "admin", password="correct horse battery",
                               approved_by="owner")


def add_client(s, client_id: str, issued_at: int, first_token_at: int | None = None) -> None:
    c = OAuth2Client(client_id=client_id, client_id_issued_at=issued_at, first_token_at=first_token_at)
    c.set_client_metadata({"client_name": client_id, "redirect_uris": ["http://localhost:1/cb"],
                           "token_endpoint_auth_method": "none"})
    s.add(c)
    s.flush()


def add_token(s, client_id: str, account, *, family_issued_at: int, issued_at: int | None = None,
              refresh_revoked_at: int = 0, family=None) -> OAuth2Token:
    issued_at = family_issued_at if issued_at is None else issued_at
    row = OAuth2Token(id=uuid.uuid4(), client_id=client_id, account_id=account.id, family_id=family or uuid.uuid4(),
                      aud="http://127.0.0.1:8765/mcp", jti=uuid.uuid4().hex, issued_at=issued_at,
                      expires_in=tokens.ACCESS_TTL_S, refresh_hash=uuid.uuid4().hex,
                      family_issued_at=family_issued_at, refresh_revoked_at=refresh_revoked_at)
    s.add(row)
    s.flush()
    return row


def client_ids(eng) -> set[str]:
    with Session(eng) as s:
        return set(s.scalars(select(OAuth2Client.client_id)))


def run_all(eng, cfg, now=NOW) -> bool:
    return housekeeping.run_due(eng, cfg, now, {})


# ---- the schedule (C18)

def test_housekeeping_runs_at_start_and_once_per_utc_day(eng, cfg, monkeypatch):
    """`run_due` runs every job on its first call, not again later the same UTC day (23:59 UTC), and again at
    00:00 UTC, whatever the server's local time zone."""
    ran = []
    monkeypatch.setattr(housekeeping, "JOBS", [lambda s, now, c: ran.append(now)])
    state: dict = {}
    start = dt.datetime(2026, 12, 18, 0, 30, tzinfo=UTC)
    assert housekeeping.run_due(eng, cfg, start, state) is True
    assert housekeeping.run_due(eng, cfg, dt.datetime(2026, 12, 18, 23, 59, tzinfo=UTC), state) is False
    # the same instant written in another zone is still the 18th in UTC
    est = dt.timezone(dt.timedelta(hours=-5))
    assert housekeeping.run_due(eng, cfg, dt.datetime(2026, 12, 18, 18, 59, tzinfo=est), state) is False
    midnight = dt.datetime(2026, 12, 19, 0, 0, tzinfo=UTC)
    assert housekeeping.run_due(eng, cfg, midnight, state) is True
    assert housekeeping.run_due(eng, cfg, midnight + dt.timedelta(hours=1), state) is False
    assert ran == [start, midnight]


def test_jobs_listed(eng):
    assert housekeeping.delete_unused_clients in housekeeping.JOBS
    assert housekeeping.delete_expired_codes in housekeeping.JOBS
    assert housekeeping.delete_dead_tokens in housekeeping.JOBS
    assert housekeeping.prune_sessions in housekeeping.JOBS
    assert housekeeping.delete_stale_uploads in housekeeping.JOBS


def test_stale_uploads_deleted(tmp_path):
    """0.6.2: an image upload link nobody used is gone once its ten minutes are over."""
    from types import SimpleNamespace
    from dockitchen import uploads
    made = uploads.create(tmp_path, "alpha", "acct", now=1_000.0)
    later = dt.datetime.fromtimestamp(1_000.0 + uploads.TTL_S + 1, UTC)
    housekeeping.delete_stale_uploads(None, later, SimpleNamespace(workspace=tmp_path))
    assert not (tmp_path / uploads.DIR / f"{made['id']}.json").exists()
    housekeeping.delete_stale_uploads(None, later, SimpleNamespace(workspace=tmp_path / "none"))
    assert not (tmp_path / "none").exists()


def test_a_failing_job_does_not_stop_the_others(eng, cfg, monkeypatch, caplog):
    ran = []

    def boom(s, now, c):
        raise RuntimeError("boom")
    monkeypatch.setattr(housekeeping, "JOBS", [boom, lambda s, now, c: ran.append(1)])
    assert housekeeping.run_due(eng, cfg, NOW, {}) is True
    assert ran == [1]
    assert "boom" in caplog.text


def test_executor_tick_runs_housekeeping(eng, cfg, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(housekeeping, "run_due", lambda engine, c, now, state: calls.append((engine, c, now, state)))
    ex = Executor(eng, tmp_path, cfg, lambda b: "none", clock=lambda: NOW)
    ex.tick()
    ex.tick()
    assert len(calls) == 2
    assert all(c[0] is eng and c[1] is cfg and c[2] == NOW and c[3] is ex.housekeeping for c in calls)


def test_executor_tick_survives_a_housekeeping_error(eng, cfg, tmp_path, monkeypatch):
    def boom(*a):
        raise RuntimeError("housekeeping broke")
    monkeypatch.setattr(housekeeping, "run_due", boom)
    ex = Executor(eng, tmp_path, cfg, lambda b: "none", clock=lambda: NOW)
    ex.tick()           # does not raise


def test_run_calls_housekeeping_at_start_before_serving(cfg, monkeypatch):
    """C25 step 2: `run()` runs housekeeping once after the owner step and before the app is built, with the
    executor's own state, so the executor's first tick does not run it again the same day."""
    from unittest.mock import MagicMock

    import uvicorn

    from dockitchen import server as server_mod
    order = []
    executor = MagicMock(housekeeping={})
    prepared = MagicMock(engine="ENGINE", executor=executor)
    monkeypatch.setattr(server_mod, "prepare", lambda c, held=None: (held.append(prepared) if held is not None
                                                                      else None, prepared)[1])
    monkeypatch.setattr(server_mod, "_owner_and_admins", lambda c: order.append("owner"))
    monkeypatch.setattr(housekeeping, "run_due",
                        lambda engine, c, now, state: order.append(("housekeeping", engine, c, state, now.tzinfo)))
    monkeypatch.setattr(server_mod, "create_app", lambda c, executor, keys: order.append("app") or MagicMock())
    monkeypatch.setattr(uvicorn.Server, "run", lambda self, sockets=None: None)
    monkeypatch.setattr(server_mod, "uvicorn_config", lambda c, app, **over: MagicMock())
    server_mod.run(cfg)
    assert order[0] == "owner" and order[2] == "app"
    assert order[1][:4] == ("housekeeping", "ENGINE", cfg, executor.housekeeping)
    assert order[1][4] is not None and order[1][4].utcoffset(None) == dt.timedelta(0)


# ---- the jobs

def test_unused_clients_deleted_after_24h(eng, cfg, owner):
    """Review Focus 2: a client with no token 24 hours after it registered is deleted; younger ones, and ones that
    got a token, stay."""
    with Session(eng) as s:
        add_client(s, "old-unused", EPOCH - 25 * HOUR)
        add_client(s, "young-unused", EPOCH - 23 * HOUR)
        add_client(s, "old-used", EPOCH - 25 * HOUR, first_token_at=EPOCH - 24 * HOUR)
        add_token(s, "old-used", owner, family_issued_at=EPOCH - 24 * HOUR)
        s.add(OAuth2AuthorizationCode(code="h1", client_id="old-unused", account_id=owner.id, redirect_uri="x",
                                      auth_time=EPOCH - 25 * HOUR, code_challenge="c"))
        s.commit()
    assert run_all(eng, cfg)
    assert client_ids(eng) == {"young-unused", "old-used"}
    with Session(eng) as s:
        assert list(s.scalars(select(OAuth2AuthorizationCode))) == []     # its code went with it


def test_expired_codes_pruned(eng, cfg, owner):
    with Session(eng) as s:
        add_client(s, "c", EPOCH)
        for name, age in (("expired", CODE_TTL_S + 1), ("live", CODE_TTL_S - 10)):
            s.add(OAuth2AuthorizationCode(code=name, client_id="c", account_id=owner.id, redirect_uri="x",
                                          auth_time=EPOCH - age, code_challenge="c"))
        s.commit()
    assert run_all(eng, cfg)
    with Session(eng) as s:
        assert [c.code for c in s.scalars(select(OAuth2AuthorizationCode))] == ["live"]


def test_dead_token_families_pruned(eng, cfg, owner):
    """A family past its 30 days (plus a day), or revoked over a day ago with its access tokens expired, is deleted
    whole; live families, and revoked ones whose access token could still be presented, stay."""
    day = 86400
    with Session(eng) as s:
        add_client(s, "c", EPOCH - 60 * day, first_token_at=EPOCH - 60 * day)
        expired = uuid.uuid4()
        add_token(s, "c", owner, family_issued_at=EPOCH - tokens.REFRESH_TTL_S - 2 * day, family=expired)
        add_token(s, "c", owner, family_issued_at=EPOCH - tokens.REFRESH_TTL_S - 2 * day,
                  issued_at=EPOCH - tokens.REFRESH_TTL_S - day - HOUR, family=expired)
        revoked_old = add_token(s, "c", owner, family_issued_at=EPOCH - 5 * day, refresh_revoked_at=EPOCH - 2 * day)
        revoked_new = add_token(s, "c", owner, family_issued_at=EPOCH - 5 * day, refresh_revoked_at=EPOCH - HOUR)
        live = add_token(s, "c", owner, family_issued_at=EPOCH - 5 * day, issued_at=EPOCH - 60)
        s.commit()
        keep = {revoked_new.id, live.id}
        assert revoked_old.id not in keep
    assert run_all(eng, cfg)
    with Session(eng) as s:
        assert {t.id for t in s.scalars(select(OAuth2Token))} == keep


def test_sessions_pruned(eng, cfg, owner):
    with Session(eng) as s:
        sessions.issue(s, s.get(Account, owner.id), b"k" * 32)
        live = s.scalars(select(WebSession)).one().id_hash
        s.add(WebSession(id_hash="old", account_id=owner.id, created=NOW - dt.timedelta(days=8),
                         last_seen=NOW - dt.timedelta(days=8), expires=NOW - dt.timedelta(days=1)))
        s.commit()
    assert run_all(eng, cfg, now=dt.datetime.now(UTC))
    with Session(eng) as s:
        assert [w.id_hash for w in s.scalars(select(WebSession))] == [live]



def test_used_client_survives_after_its_tokens_are_pruned(eng, cfg, owner):
    """A client that once got a token is not "unused" when its families expire and are pruned: Claude Code keeps its
    client_id, and deleting it would strand a person back after a month away."""
    day = 86400
    with Session(eng) as s:
        add_client(s, "came-back", EPOCH - 60 * day, first_token_at=EPOCH - 60 * day)
        add_token(s, "came-back", owner, family_issued_at=EPOCH - 40 * day)
        s.commit()
    assert run_all(eng, cfg)
    with Session(eng) as s:
        assert list(s.scalars(select(OAuth2Token))) == []        # the dead family went ...
    assert run_all(eng, cfg, now=NOW + dt.timedelta(days=1))
    assert run_all(eng, cfg, now=NOW + dt.timedelta(days=2))
    assert client_ids(eng) == {"came-back"}                      # ... the client stays


def test_live_family_with_rotated_rows_survives(eng, cfg, owner):
    """Reuse detection reads a live family's rotated rows: none of them is deleted while the family lives."""
    day = 86400
    fam = uuid.uuid4()
    with Session(eng) as s:
        add_client(s, "c", EPOCH - 20 * day, first_token_at=EPOCH - 20 * day)
        old = add_token(s, "c", owner, family_issued_at=EPOCH - 20 * day, family=fam)
        old.rotated_at = EPOCH - 19 * day
        new = add_token(s, "c", owner, family_issued_at=EPOCH - 20 * day, issued_at=EPOCH - 60, family=fam)
        new.parent_id = old.id
        s.commit()
        keep = {old.id, new.id}
    assert run_all(eng, cfg)
    with Session(eng) as s:
        assert {t.id for t in s.scalars(select(OAuth2Token))} == keep


def test_a_failed_day_is_retried_after_an_hour(eng, cfg, monkeypatch):
    calls = []

    def flaky(s, now, c):
        calls.append(now)
        if len(calls) == 1:
            raise RuntimeError("database away")
    monkeypatch.setattr(housekeeping, "JOBS", [flaky])
    state: dict = {}
    assert housekeeping.run_due(eng, cfg, NOW, state) is True
    assert housekeeping.run_due(eng, cfg, NOW + dt.timedelta(minutes=30), state) is False
    assert housekeeping.run_due(eng, cfg, NOW + dt.timedelta(hours=1), state) is True
    assert housekeeping.run_due(eng, cfg, NOW + dt.timedelta(hours=3), state) is False      # done for the day
    assert len(calls) == 2


def test_run_survives_a_housekeeping_error_at_start(cfg, monkeypatch):
    from unittest.mock import MagicMock

    import uvicorn

    from dockitchen import server as server_mod
    prepared = MagicMock(engine="ENGINE", executor=MagicMock(housekeeping={}))
    built = []
    monkeypatch.setattr(server_mod, "prepare", lambda c, held=None: prepared)
    monkeypatch.setattr(server_mod, "_owner_and_admins", lambda c: None)

    def boom(*a):
        raise RuntimeError("housekeeping broke")
    monkeypatch.setattr(housekeeping, "run_due", boom)
    monkeypatch.setattr(server_mod, "create_app", lambda c, executor, keys: built.append(1) or MagicMock())
    monkeypatch.setattr(uvicorn.Server, "run", lambda self, sockets=None: None)
    monkeypatch.setattr(server_mod, "uvicorn_config", lambda c, app, **over: MagicMock())
    server_mod.run(cfg)
    assert built == [1]
