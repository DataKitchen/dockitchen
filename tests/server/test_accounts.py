"""Step 2.6 M1, Task 14: accounts, bcrypt passwords with a common-password list, the owner on first run, and
`dockitchen serve admin add`."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest
import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from dockitchen.server import accounts, db, dbupgrade, passwords
from dockitchen.server.models import Account

GOOD = "correct horse battery"


@pytest.fixture
def sess(pg):
    eng = db.init_engine(pg)
    dbupgrade.upgrade(eng)
    with Session(eng) as s:
        yield s
    eng.dispose()


def test_owner_made_on_first_run_only(sess):
    answers = iter(["owner@example.com", "Olive Owner"])
    owner = accounts.ensure_owner(sess, lambda prompt: next(answers))
    assert (owner.method, owner.role, owner.state, owner.email) == ("local", "admin", "active", "owner@example.com")
    assert owner.user_id == "owner"
    assert accounts.ensure_owner(sess, lambda prompt: pytest.fail("asked twice")) is None
    assert len(sess.scalars(select(Account)).all()) == 1


def test_common_password_refused():
    assert passwords.problem("PASSWORD", "a@b.co")          # case-folded match in the list
    assert passwords.problem("iloveyou", "a@b.co")
    assert passwords.problem("QwertyUiop", "a@b.co")
    assert passwords.problem(GOOD, "a@b.co") is None


def test_email_and_local_part_refused():
    assert passwords.problem("jane.doe@example.com", "jane.doe@example.com")
    assert passwords.problem("Jane.Doe", "jane.doe@example.com")


def test_short_and_long_password_refused():
    assert passwords.problem("x" * 7, "a@b.co")
    assert passwords.problem("x" * 129, "a@b.co")
    assert passwords.problem("zq7!" * 2, "a@b.co") is None           # 8 characters
    assert passwords.problem("zq7!" * 32, "a@b.co") is None          # 128 characters


def test_hash_and_verify_long_passwords_do_not_collide():
    prefix = "a" * 72
    h1 = passwords.hash_password(prefix + "ONE")
    assert passwords.verify(prefix + "ONE", h1)
    assert not passwords.verify(prefix + "TWO", h1)                  # bcrypt alone would accept this
    assert not passwords.verify(GOOD, h1)
    assert not passwords.verify(GOOD, "not a hash")
    assert passwords.hash_password(GOOD) != passwords.hash_password(GOOD)   # salted


def test_user_id_collision_refused(sess):
    first = accounts.create(sess, "pat@a.example", "Pat", "password", "user", password=GOOD)
    assert first.user_id == "pat"
    with pytest.raises(accounts.IdTaken) as exc:
        accounts.create(sess, "pat@b.example", "Pat Two", "password", "user", password=GOOD)
    assert exc.value.user_id == "pat" and exc.value.suggestion == "pat-2"
    second = accounts.create(sess, "pat@b.example", "Pat Two", "password", "user", password=GOOD,
                             user_id=exc.value.suggestion)
    assert second.user_id == "pat-2"


def test_name_with_newline_refused(sess):
    for bad in ("Pat\nLee", "Pat\x00", "Pat\r"):
        with pytest.raises(ValueError):
            accounts.create(sess, "n@example.com", bad, "password", "user", password=GOOD)
    assert sess.scalars(select(Account)).all() == []


def test_create_refuses_a_bad_password(sess):
    with pytest.raises(ValueError):
        accounts.create(sess, "n@example.com", "N", "password", "user", password="iloveyou")


def test_admins_list_promotes_existing_only(sess):
    accounts.create(sess, "chris@example.com", "Chris", "password", "user", password=GOOD)
    accounts.create(sess, "other@example.com", "Other", "password", "user", password=GOOD)
    accounts.ensure_admins(sess, ("Chris@Example.com", "gil@example.com"))
    roles = {a.email: a.role for a in sess.scalars(select(Account))}
    assert roles == {"chris@example.com": "admin", "other@example.com": "user"}   # gil was not created


def test_run_without_owner_and_no_tty_exits_2(tmp_path, monkeypatch, capfd):
    from dockitchen import server
    from dockitchen.server.config import ServerConfig
    from .conftest import free_port
    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    (tmp_path / "ws").mkdir()
    cfg = ServerConfig(state_dir=tmp_path / "state", workspace=tmp_path / "ws", instance="t14", port=free_port(),
                       single_user=True, public_url="http://127.0.0.1:1")
    assert server.run(cfg) == 2
    err = capfd.readouterr().err
    assert "no owner yet" in err and "admin add" in err
    assert "pgdata" not in err


def _write_cfg(tmp_path, port):
    path = tmp_path / "dk.yaml"
    (tmp_path / "ws").mkdir()
    path.write_text(yaml.safe_dump({"state_dir": str(tmp_path / "state"), "workspace": str(tmp_path / "ws"),
                                    "instance": "t14cli", "port": port, "single_user": True}))
    return path


def _admin_add(tmp_path, *args, stdin=GOOD + "\n"):
    env = {**os.environ, "DOCKITCHEN_PORTS_DIR": str(tmp_path / "ports")}
    return subprocess.run([sys.executable, "-m", "dockitchen", "serve", "--config", str(tmp_path / "dk.yaml"),
                           "admin", "add", *args], input=stdin, capture_output=True, text=True, env=env, timeout=180)


def test_admin_add_cli_makes_admin(tmp_path):
    from .conftest import free_port
    _write_cfg(tmp_path, free_port())
    r = _admin_add(tmp_path, "gil@example.com", "--name", "Gil", "--password-stdin")
    try:
        assert r.returncode == 0, r.stderr
        assert GOOD not in r.stdout + r.stderr
        r2 = _admin_add(tmp_path, "gil@other.example", "--password-stdin")     # same id `gil`
        assert r2.returncode == 2 and "gil-2" in r2.stderr
        r3 = _admin_add(tmp_path, "gil@other.example", "--user-id", "gil-2", "--password-stdin")
        assert r3.returncode == 0, r3.stderr
        r4 = _admin_add(tmp_path, "weak@example.com", "--password-stdin", stdin="password\n")
        assert r4.returncode == 2 and "commonly used" in r4.stderr
        from dockitchen.server import pg
        eng = db.init_engine(pg.start(tmp_path / "state" / "pgdata"))
        with Session(eng) as s:
            rows = {a.email: (a.role, a.state, a.method, a.user_id, a.approved_by) for a in s.scalars(select(Account))}
            assert rows["gil@example.com"] == ("admin", "active", "password", "gil", "cli")
            assert rows["gil@other.example"][3] == "gil-2"
            assert "weak@example.com" not in rows
            h = s.scalars(select(Account.password_hash).where(Account.user_id == "gil")).one()
            assert passwords.verify(GOOD, h)
        eng.dispose()
    finally:
        from dockitchen.server import pg
        pg.stop(tmp_path / "state" / "pgdata")


def test_password_never_logged(sess, caplog, capsys):
    import logging
    secret = "tr1cky-unique-secret-xyz"
    with caplog.at_level(logging.DEBUG):
        accounts.create(sess, "log@example.com", "Log", "password", "user", password=secret)
        with pytest.raises(accounts.IdTaken):
            accounts.create(sess, "log@other.example", "Log", "password", "user", password=secret)
        with pytest.raises(ValueError) as exc:
            accounts.create(sess, "x@example.com", "X", "password", "user", password="iloveyou")
    out = capsys.readouterr()
    assert secret not in caplog.text + out.out + out.err
    assert "iloveyou" not in str(exc.value)


# ---- Task 15 carries

def test_verify_never_raises_on_a_missing_or_bad_hash():
    for bad in (None, "", "not a hash", "$2b$12$short", 12, b"\xff"):
        assert passwords.verify(GOOD, bad) is False


def test_owner_asked_for_a_password_when_a_password_prompt_is_given(sess):
    answers = iter(["owner@example.com", "Olive Owner"])
    owner = accounts.ensure_owner(sess, lambda prompt: next(answers), ask_password=lambda prompt: GOOD)
    assert owner.method == "local" and passwords.verify(GOOD, owner.password_hash)


def test_owner_password_policy_applies(sess):
    answers = iter(["owner@example.com", "Olive Owner"])
    with pytest.raises(ValueError) as exc:
        accounts.ensure_owner(sess, lambda prompt: next(answers), ask_password=lambda prompt: "iloveyou")
    assert "iloveyou" not in str(exc.value)
    assert sess.scalars(select(Account)).all() == []


def test_create_race_on_unique_id_maps_to_id_taken(sess, monkeypatch):
    """Two creates racing past the pre-checks: the database's unique constraint answers, mapped to IdTaken (id) or the
    usual ValueError (email), and the session is rolled back and usable."""
    accounts.create(sess, "pat@a.example", "Pat", "password", "user", password=GOOD)
    monkeypatch.setattr(accounts, "_taken", lambda session, column, value: False)    # the pre-checks saw nothing
    with pytest.raises(accounts.IdTaken) as exc:
        accounts.create(sess, "pat@b.example", "Pat Two", "password", "user", password=GOOD)
    assert exc.value.user_id == "pat" and exc.value.suggestion == "pat-2"
    with pytest.raises(ValueError, match="exists"):
        accounts.create(sess, "pat@a.example", "Pat Again", "password", "user", password=GOOD, user_id="pat-9")
    assert [a.email for a in sess.scalars(select(Account))] == ["pat@a.example"]     # rolled back, still usable


def test_eof_at_owner_prompt_exits_2_and_cleans_up(tmp_path, monkeypatch, capfd):
    """Ctrl-D at the owner prompt prints the "no owner yet" message and returns 2 with no traceback; that exit path
    stops Postgres and releases serve.lock."""
    from dockitchen import server
    from dockitchen.server import pg, statedir
    from dockitchen.server.config import ServerConfig
    from .conftest import free_port
    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

    def eof(prompt=""):
        raise EOFError
    monkeypatch.setattr("builtins.input", eof)
    (tmp_path / "ws").mkdir()
    cfg = ServerConfig(state_dir=tmp_path / "state", workspace=tmp_path / "ws", instance="t15", port=free_port(),
                       single_user=True, public_url="http://127.0.0.1:1")
    assert server.run(cfg) == 2
    err = capfd.readouterr().err
    assert "no owner yet" in err and "Traceback" not in err
    pgdata = (tmp_path / "state" / "pgdata").resolve()
    assert pgdata not in pg._servers                       # this process's handle is released
    assert not (pgdata / "postmaster.pid").exists()        # ... and it was the last one: the postmaster stopped
    statedir.acquire(cfg.state_dir, instance=cfg.instance).close()     # serve.lock is free


def test_no_tty_exit_2_cleans_up(tmp_path, monkeypatch, capfd):
    from dockitchen import server
    from dockitchen.server import statedir
    from dockitchen.server.config import ServerConfig
    from .conftest import free_port
    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    (tmp_path / "ws").mkdir()
    cfg = ServerConfig(state_dir=tmp_path / "state", workspace=tmp_path / "ws", instance="t15b", port=free_port(),
                       single_user=True, public_url="http://127.0.0.1:1")
    assert server.run(cfg) == 2
    assert "no owner yet" in capfd.readouterr().err
    assert not (tmp_path / "state" / "pgdata" / "postmaster.pid").exists()
    statedir.acquire(cfg.state_dir, instance=cfg.instance).close()
