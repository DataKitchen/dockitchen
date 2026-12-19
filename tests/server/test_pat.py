"""Step 2.6 M1, Task 20: personal access tokens (`dkp_<instance>_<secret>`): the service, their use as an MCP bearer,
their refusal on a revoked, expired, other-instance or inactive account, the audit calls, housekeeping's warning and
the rule that no token job of housekeeping touches a PAT (B4)."""
from __future__ import annotations

import datetime as dt
import logging
import uuid

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from dockitchen import portable
from dockitchen.server import accounts, audit, db, dbupgrade, housekeeping, pat
from dockitchen.server.config import ServerConfig
from dockitchen.server.models import Account
from dockitchen.server.oauth import tokens
from dockitchen.server.oauth.models import OAuth2Client, OAuth2Token
from server.mcp_helpers import VersionedRaw, Raw
from server.test_mcp_http import INIT, add_user, raw_post, set_state

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

UTC = dt.UTC
NOW = dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
EPOCH = int(NOW.timestamp())
DAY = 86400
INSTANCE = "default"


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
def sess(eng):
    with Session(eng, expire_on_commit=False) as s:
        yield s


@pytest.fixture
def owner(sess) -> Account:
    return accounts.create(sess, "owner@example.com", "Owner", "local", "admin", password="correct horse battery",
                           approved_by="owner")


@pytest.fixture
def other(sess, owner) -> Account:
    return accounts.create(sess, "other@example.com", "Other", "password", "user", password="another horse battery",
                           approved_by="owner")


def make(sess, account, name="ci", days=30, instance=INSTANCE):
    return pat.create(sess, account, name, days, instance=instance)


# ---- the service (ported from enterprise's personal_access_token_service tests, adapted)

def test_create_returns_token_and_summary(sess, owner):
    token, s = make(sess, owner, "  laptop  ", 10)
    assert token.startswith("dkp_default_") and len(token) > 40
    assert (s.name, s.status, s.last_used) == ("laptop", "active", None)
    assert s.expires - s.created == 10 * DAY


def test_default_lifetime_is_30_days(sess, owner):
    _, s = pat.create(sess, owner, "x", instance=INSTANCE)
    assert s.expires - s.created == pat.DEFAULT_DAYS * DAY == 30 * DAY


@pytest.mark.parametrize("name", ["", "   ", None, "x" * 81, "a\nb"])
def test_bad_name_refused(sess, owner, name):
    with pytest.raises(pat.PatError):
        make(sess, owner, name)


def test_days_over_90_refused(sess, owner):
    assert make(sess, owner, "edge", 90)[1].status == "active"
    for days in (91, 0, -1, 1000, True, "30", 2.5):
        with pytest.raises(pat.PatError):
            make(sess, owner, "bad", days)
    assert len(pat.list_for(sess, owner)) == 1


def test_live_token_cap(sess, owner, monkeypatch):
    monkeypatch.setattr(pat, "MAX_ACTIVE", 2)
    t1, _ = make(sess, owner, "a")
    make(sess, owner, "b")
    with pytest.raises(pat.PatError):
        make(sess, owner, "c")
    first = next(t for t in pat.list_for(sess, owner) if t.name == "a")   # same-second issue times: pick by name, not position
    pat.revoke(sess, owner, first.id, "owner")
    make(sess, owner, "c")                  # a revoked token frees its place
    assert pat.verify(sess, t1, INSTANCE) is None


def test_list_newest_first_with_status(sess, owner, other, monkeypatch):
    monkeypatch.setattr(tokens, "now", lambda: EPOCH - 100 * DAY)
    old, _ = make(sess, owner, "old", 30)                                # expired by EPOCH
    monkeypatch.setattr(tokens, "now", lambda: EPOCH - 10)
    _, mid = make(sess, owner, "mid", 30)
    monkeypatch.setattr(tokens, "now", lambda: EPOCH)
    _, new = make(sess, owner, "new", 30)
    make(sess, other, "theirs")
    pat.revoke(sess, owner, mid.id, "owner")
    got = pat.list_for(sess, owner)
    assert [(t.name, t.status) for t in got] == [("new", "active"), ("mid", "revoked"), ("old", "expired")]
    assert got[1].revoked_by == "owner"
    assert pat.verify(sess, old, INSTANCE) is None


def test_token_stored_only_as_hash(sess, owner, eng):
    token, s = make(sess, owner)
    secret = token.split("_", 2)[2]
    with eng.connect() as c:
        dump = "\n".join(str(v) for row in c.execute(text("SELECT * FROM oauth_token")) for v in row)
        assert secret not in dump and token not in dump
        assert c.execute(text("SELECT token_hash FROM oauth_token")).scalar_one() == tokens.sha256(token)
    assert token not in repr(s) and secret not in repr(s)
    assert token not in repr(pat.list_for(sess, owner))


def test_verify_returns_the_account_and_stamps_last_used(sess, owner, monkeypatch):
    token, s = make(sess, owner)
    assert pat.verify(sess, token, INSTANCE).id == owner.id
    first = pat.list_for(sess, owner)[0].last_used
    assert first is not None
    monkeypatch.setattr(tokens, "now", lambda: first + 5)
    pat.verify(sess, token, INSTANCE)
    assert pat.list_for(sess, owner)[0].last_used == first            # not written on every call
    monkeypatch.setattr(tokens, "now", lambda: first + 120)
    pat.verify(sess, token, INSTANCE)
    assert pat.list_for(sess, owner)[0].last_used == first + 120


@pytest.mark.parametrize("bad", ["", "dkp_", "dkp_default_", "dkp_default_short", "nope", None, 5,
                                 "dkp_default_" + "A" * 43])
def test_verify_refuses_unknown_tokens(sess, owner, bad):
    make(sess, owner)
    assert pat.verify(sess, bad, INSTANCE) is None


def test_other_instance_pat_refused(sess, owner):
    token, _ = make(sess, owner, instance="staging")
    assert token.startswith("dkp_staging_")
    assert pat.verify(sess, token, "default") is None
    assert pat.verify(sess, token, "staging").id == owner.id
    other_inst = make(sess, owner, "again", instance="default")[0]
    assert pat.verify(sess, other_inst.replace("dkp_default_", "dkp_staging_", 1), "staging") is None


def test_revoked_pat_refused(sess, owner):
    token, s = make(sess, owner)
    done = pat.revoke(sess, owner, s.id, "owner")
    assert done.status == "revoked"
    assert pat.verify(sess, token, INSTANCE) is None
    assert pat.revoke(sess, owner, s.id, "owner") is None             # already revoked
    assert pat.revoke(sess, owner, "not-a-uuid", "owner") is None
    assert pat.revoke(sess, owner, uuid.uuid4(), "owner") is None


def test_expired_pat_refused(sess, owner, monkeypatch):
    token, s = make(sess, owner, days=1)
    assert pat.verify(sess, token, INSTANCE) is not None
    monkeypatch.setattr(tokens, "now", lambda: s.expires)
    assert pat.verify(sess, token, INSTANCE) is None


def test_user_cannot_revoke_others_token(sess, owner, other):
    token, s = make(sess, owner)
    assert pat.revoke(sess, other, s.id, "other") is None
    assert pat.verify(sess, token, INSTANCE).id == owner.id
    assert pat.list_for(sess, other) == []
    assert pat.revoke_all(sess, other.id) == 0
    assert pat.verify(sess, token, INSTANCE) is not None


def test_revoke_all(sess, owner, other):
    t1, _ = make(sess, owner, "a")
    t2, _ = make(sess, owner, "b")
    t3, _ = make(sess, other, "c")
    assert pat.revoke_all(sess, owner.id, "admin") == 2
    assert pat.verify(sess, t1, INSTANCE) is None and pat.verify(sess, t2, INSTANCE) is None
    assert pat.verify(sess, t3, INSTANCE).id == other.id
    assert {t.revoked_by for t in pat.list_for(sess, owner)} == {"admin"}


def test_pat_create_and_revoke_call_audit(sess, owner, monkeypatch):
    seen = []
    monkeypatch.setattr(audit, "record", lambda session, action, account, **f: seen.append((action, account, f)))
    token, s = make(sess, owner, "audited")
    pat.revoke(sess, owner, s.id, "owner")
    assert [a for a, _, _ in seen] == ["token_created", "token_revoked"]
    for _, account, fields in seen:
        assert account is owner
        assert fields["token_id"] == s.id and fields["name"] == "audited"
        assert token not in repr(fields) and token.split("_", 2)[2] not in repr(fields)


def test_oauth_rows_unchanged_and_clientless_pat_allowed(sess, owner, eng):
    """0005 made `client_id` nullable for a PAT only: an OAuth row still needs a client, a PAT row must have none."""
    token, _ = make(sess, owner)
    with eng.begin() as c:
        with pytest.raises(Exception, match="oauth_token_kind_shape"):
            c.execute(text("UPDATE oauth_token SET kind = 'oauth'"))
    assert pat.verify(sess, token, INSTANCE) is not None


# ---- expiry warning (C18)

def test_expiring_pat_warning_from_housekeeping(eng, cfg, sess, owner, monkeypatch, caplog):
    monkeypatch.setattr(tokens, "now", lambda: EPOCH - 24 * DAY)
    make(sess, owner, "six-days", 30)                      # expires 6 days after NOW
    make(sess, owner, "far", 90)
    monkeypatch.setattr(tokens, "now", lambda: EPOCH)
    state: dict = {}
    with caplog.at_level(logging.INFO, "dockitchen.server.housekeeping"):
        assert housekeeping.run_due(eng, cfg, NOW, state) is True
        assert housekeeping.run_due(eng, cfg, NOW + dt.timedelta(hours=6), state) is False     # same UTC day
    warned = [r.getMessage() for r in caplog.records if "personal access token" in r.getMessage()]
    assert len(warned) == 1 and "six-days" in warned[0] and "owner" in warned[0]
    # a fresh state (a restart the same day) does not warn about the same token again
    caplog.clear()
    with caplog.at_level(logging.INFO, "dockitchen.server.housekeeping"):
        housekeeping.run_due(eng, cfg, NOW + dt.timedelta(days=1), {})
    assert not [r for r in caplog.records if "personal access token" in r.getMessage()]


def test_test_expiring_finds_only_warnable_tokens(sess, owner, other, monkeypatch):
    monkeypatch.setattr(tokens, "now", lambda: EPOCH)
    _, soon = make(sess, owner, "soon", 7)
    make(sess, owner, "later", 8)
    _, gone = make(sess, owner, "revoked", 3)
    pat.revoke(sess, owner, gone.id, "owner")
    set_off = accounts.create(sess, "off@example.com", "Off", "password", "user", password="another horse battery",
                              approved_by="owner")
    make(sess, set_off, "off", 2)
    sess.execute(update(Account).where(Account.id == set_off.id).values(state="disabled"))
    sess.commit()
    assert [r.name for r, _ in pat.expiring(sess, NOW)] == ["soon"]


# ---- housekeeping never touches a PAT (B4)

def test_housekeeping_never_touches_pats(eng, cfg, sess, owner, monkeypatch):
    """A PAT outlives the refresh TTL (30 days) and has no client: neither the dead-family delete nor the unused-client
    prune may remove it, even when it is revoked, expired or its issue time is ancient."""
    monkeypatch.setattr(tokens, "now", lambda: EPOCH - 80 * DAY)
    live, _ = make(sess, owner, "old-but-live", 90)
    _, revoked = make(sess, owner, "revoked", 90)
    pat.revoke(sess, owner, revoked.id, "owner")
    sess.execute(update(OAuth2Token).where(OAuth2Token.name == "revoked").values(access_revoked_at=EPOCH - 70 * DAY))
    sess.commit()
    monkeypatch.setattr(tokens, "now", lambda: EPOCH)
    sess.add(OAuth2Client(client_id="unused", client_id_issued_at=EPOCH - 5 * DAY))
    sess.commit()
    assert housekeeping.run_due(eng, cfg, NOW, {}) is True
    with Session(eng) as s2:
        assert s2.scalar(select(OAuth2Client.client_id)) is None                       # the unused client went
        assert {r.name for r in s2.scalars(select(OAuth2Token))} == {"old-but-live", "revoked"}
        assert pat.verify(s2, live, INSTANCE).id == owner.id


# ---- over /mcp

def test_pat_works_as_mcp_bearer(served):
    s = served()
    with s["app"].state.sessionmaker() as d:
        token, _ = pat.create(d, d.get(Account, s["owner"].id), "mcp", instance=s["cfg"].instance)
    raw = Raw(s["url"], token)
    try:
        raw.initialize()
        assert raw.tool("claims")["isError"] is False
    finally:
        raw.close()
    assert raw_post(s["url"], INIT, token=token.replace("dkp_default_", "dkp_staging_", 1)).status_code == 401


def test_revoked_pat_refused_on_next_mcp_call(served):
    s = served()
    token = s["pat"]()
    raw = Raw(s["url"], token)
    try:
        raw.initialize()
        with s["app"].state.sessionmaker() as d:
            pat.revoke_all(d, s["owner"].id)
        r = raw.post({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "claims"}})
        assert r.status_code == 401 and "resource_metadata" in r.headers["www-authenticate"]
    finally:
        raw.close()


def test_disabled_account_pats_refused(served):
    """B3: 403 `account not active`, no WWW-Authenticate, on the very next call; fine again once active."""
    s = served()
    user = add_user(s)
    token = s["pat"](user)
    raw = Raw(s["url"], token)
    try:
        raw.initialize()
        for state in ("disabled", "pending"):
            set_state(s, user.id, state)
            r = raw.post({"jsonrpc": "2.0", "id": 50, "method": "tools/call", "params": {"name": "claims"}})
            assert r.status_code == 403 and r.json() == {"error": "account not active"}
            assert "www-authenticate" not in r.headers
        set_state(s, user.id, "active")
        assert raw.tool("claims")["isError"] is False
    finally:
        raw.close()


def test_pat_requester_is_the_account(served, tmp_path):
    """B1: a job started with a PAT is the account's (`Job.requester_id` = `Account.user_id`, via mcp)."""
    import json

    from dockitchen import jobs
    from dockitchen.server.models import Job
    from server.test_mcp_http import answers
    s = served()
    user = add_user(s, "pat.doe@example.com", "Pat Doe")
    answers(tmp_path / "responses-default.json")
    raw = VersionedRaw(s["url"], s["pat"](user))
    try:
        raw.initialize()
        r = raw.tool("draft", doc="draft-ready", instruction="Redraft it for buyers.")
        assert r["isError"] is False, r
        job = r["structuredContent"]["job"]
        assert raw.wait(job)["status"] == "done"
    finally:
        raw.close()
    rec = json.loads((s["cfg"].workspace / jobs.DIR / job / "job.json").read_text())["requester"]
    assert rec["account"] == "pat.doe" and rec["via"] == "mcp"
    with s["app"].state.sessionmaker() as d:
        assert d.get(Job, job).requester_id == "pat.doe"
