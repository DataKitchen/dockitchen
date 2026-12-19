from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, text

from dockitchen.server import db, dbupgrade
from dockitchen.server.models import Account, BackendPause, Job, JobStatus


@pytest.fixture
def engine(pg):
    eng = create_engine(pg)
    yield eng
    eng.dispose()


def _scripts(tmp_path, **files):
    for name, sql in files.items():
        (tmp_path / f"{name}.sql").write_text(sql)
    return tmp_path


def test_upgrade_applies_in_order_once(engine, tmp_path):
    scripts = _scripts(
        tmp_path,
        **{
            "0002_b": "INSERT INTO log VALUES ('b');",
            "0001_a": "CREATE TABLE schema_revision (revision integer NOT NULL); CREATE TABLE log (v text);"
                      "INSERT INTO log VALUES ('a');",
        },
    )
    assert dbupgrade.upgrade(engine, scripts) == 2
    assert dbupgrade.upgrade(engine, scripts) == 2
    with engine.connect() as conn:
        assert conn.execute(text("SELECT v FROM log")).scalars().all() == ["a", "b"]
        assert conn.execute(text("SELECT revision FROM schema_revision")).scalars().all() == [2]


def test_failed_script_rolls_back_only_itself(engine, tmp_path):
    scripts = _scripts(
        tmp_path,
        **{
            "0001_a": "CREATE TABLE schema_revision (revision integer NOT NULL); CREATE TABLE one (x int);",
            "0002_b": "CREATE TABLE two (x int); SELECT 1/0;",
        },
    )
    with pytest.raises(Exception, match="division by zero"):
        dbupgrade.upgrade(engine, scripts)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT to_regclass('one')")).scalar() is not None
        assert conn.execute(text("SELECT to_regclass('two')")).scalar() is None
    assert dbupgrade.current_revision(engine) == 1


def test_base_schema_and_orm(pg):
    engine = db.init_engine(pg)
    try:
        assert dbupgrade.upgrade(engine) >= 1
        with db.session() as s:
            s.add(Account(user_id="u1", email="a@x.io", method="local", role="admin", state="active"))
            s.add(Job(id="j1", tool="draft"))
            s.add(BackendPause(backend="claude", until=datetime.now(UTC)))
        with db.session() as s:
            job = s.get(Job, "j1")
            assert job.status == JobStatus.QUEUED and job.made_commit is False and job.via == "app"
            assert s.query(Account).one().created is not None
        with pytest.raises(RuntimeError, match="boom"), db.session() as s:
            s.add(Job(id="j2", tool="draft"))
            s.flush()
            raise RuntimeError("boom")
        with db.session() as s:
            assert s.get(Job, "j2") is None
    finally:
        engine.dispose()


def test_0007_keeps_existing_accounts(engine, tmp_path):
    """Task 28: an account made at revision 0006 survives 0007, its new columns NULL."""
    import shutil
    for f in sorted(dbupgrade.SCRIPTS.glob("*.sql")):
        if int(f.name[:4]) <= 6:
            shutil.copy(f, tmp_path / f.name)
    assert dbupgrade.upgrade(engine, tmp_path) == 6
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO account (id, user_id, email, name, method, role, state, password_hash) "
                          "VALUES (gen_random_uuid(), 'owner', 'owner@example.com', 'Owner', 'password', 'admin', "
                          "'active', 'h')"))
    assert dbupgrade.upgrade(engine) >= 7
    with engine.connect() as conn:
        row = conn.execute(text("SELECT user_id, email, state, password_hash, username, join_reason, requested_at "
                                "FROM account")).one()
    assert tuple(row) == ("owner", "owner@example.com", "active", "h", None, None, None)


def test_0008_keeps_existing_accounts(engine, tmp_path):
    """Task 29: the live owner (a `password` admin made at 0007) survives 0008 with no secret and no last step, so its
    next password sign-in enrols rather than failing."""
    import shutil
    for f in sorted(dbupgrade.SCRIPTS.glob("*.sql")):
        if int(f.name[:4]) <= 7:
            shutil.copy(f, tmp_path / f.name)
    assert dbupgrade.upgrade(engine, tmp_path) == 7
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO account (id, user_id, email, name, method, role, state, password_hash) "
                          "VALUES (gen_random_uuid(), 'owner', 'owner@example.com', 'Owner', 'password', 'admin', "
                          "'active', 'h')"))
    assert dbupgrade.upgrade(engine) >= 8
    with engine.connect() as conn:
        row = conn.execute(text("SELECT user_id, state, password_hash, totp_secret, totp_last_step FROM account")).one()
    assert tuple(row) == ("owner", "active", "h", None, None)


def test_0009_keeps_existing_accounts(engine, tmp_path):
    """Task 30: an account made at 0008 survives 0009 with no forced change and no Google sub, so its next sign-in is
    unchanged and its first Google sign-in links it by email."""
    import shutil
    for f in sorted(dbupgrade.SCRIPTS.glob("*.sql")):
        if int(f.name[:4]) <= 8:
            shutil.copy(f, tmp_path / f.name)
    assert dbupgrade.upgrade(engine, tmp_path) == 8
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO account (id, user_id, email, name, method, role, state, password_hash) "
                          "VALUES (gen_random_uuid(), 'owner', 'owner@example.com', 'Owner', 'password', 'admin', "
                          "'active', 'h')"))
    assert dbupgrade.upgrade(engine) >= 9
    with engine.connect() as conn:
        row = conn.execute(text("SELECT user_id, password_hash, must_change_password, google_sub FROM account")).one()
    assert tuple(row) == ("owner", "h", False, None)
