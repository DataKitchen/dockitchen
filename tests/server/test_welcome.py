"""Step 2.6 M4, Task 48d: the Welcome screen's server half. `GET /api/workspace` says `welcome` (true: show it) for the
signed-in account, `POST /api/me/welcome {dismissed}` turns it off or on again for that account only, and 0011 adds the
flag to an existing database with every account at "not dismissed". The modal itself: tests/app/test_welcome_page.py.

the test servers are configured `welcome: false` (the modal would cover every other browser test's page); these tests
start theirs with `welcome=True`."""
from __future__ import annotations

import shutil

import pytest
from sqlalchemy import create_engine, text, update

from app.http import Live, get, post, request, sign_in_raw
from dockitchen import portable
from dockitchen.server import accounts, dbupgrade
from dockitchen.server.models import Account

from .test_join import GOOD

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")


def signed_in(s, email=None, password=None) -> Live:
    cookies, csrf = sign_in_raw(s["port"], *(a for a in (email, password) if a))
    return Live(s["port"], cookies, csrf, s["cfg"].workspace, None, s)


def welcome(app) -> bool:
    r = get(app, "/api/workspace")
    assert r.status == 200, r.body
    return r.json()["welcome"]


def test_a_new_account_is_welcomed_until_it_turns_it_off(served):
    s = served(welcome=True)
    app = signed_in(s)
    assert welcome(app) is True
    r = post(app, "/api/me/welcome", {"dismissed": True})
    assert r.status == 200 and r.json() == {"welcome": False}
    assert welcome(app) is False
    assert welcome(signed_in(s)) is False            # another browser session of the same person
    assert post(app, "/api/me/welcome", {"dismissed": False}).json() == {"welcome": True}
    assert welcome(app) is True


def test_dismissing_is_per_account(served):
    s = served(welcome=True)
    with s["app"].state.sessionmaker() as d:
        accounts.create(d, "kim@example.org", "Kim", "password", "user", password=GOOD, approved_by="owner")
        d.commit()
    owner, kim = signed_in(s), signed_in(s, "kim@example.org", GOOD)
    assert post(kim, "/api/me/welcome", {"dismissed": True}).status == 200
    assert welcome(kim) is False and welcome(owner) is True


def test_welcome_post_needs_csrf_and_a_boolean(served):
    s = served(welcome=True)
    app = signed_in(s)
    r = request(s["port"], "POST", "/api/me/welcome", {"Cookie": app.cookies, "Content-Type": "application/json",
                                                       "Origin": s["url"]}, '{"dismissed": true}')
    assert r.status == 403
    for bad in ({}, {"dismissed": "yes"}, {"dismissed": 1}):
        assert post(app, "/api/me/welcome", bad).status == 400, bad
    assert welcome(app) is True


def test_welcome_not_on_signin_or_password_change(served):
    """The sign-in page (where joining and the forced password change also happen) and the consent page are not the
    app shell and load none of its page scripts; and an account that must change its password is never welcomed."""
    s = served(welcome=True)
    page = request(s["port"], "GET", "/signin")
    assert page.status == 200 and "/static/pages/" not in page.text and "welcome" not in page.text.lower()
    from dockitchen.server import signin
    consent = (signin.PAGE.parent / "consent.html").read_text()
    assert "/static/pages/" not in consent and "welcome" not in consent.lower()
    app = signed_in(s)
    assert welcome(app) is True
    with s["app"].state.sessionmaker() as d:
        d.execute(update(Account).where(Account.user_id == "owner").values(must_change_password=True))
        d.commit()
    assert welcome(app) is False


def test_welcome_false_hides_welcome(served):
    s = served(welcome=False)
    assert s["cfg"].welcome is False
    assert welcome(signed_in(s)) is False


def test_welcome_config_key_is_read(tmp_path):
    import argparse

    from dockitchen.server import config as config_mod
    f = tmp_path / "c.yaml"
    f.write_text("welcome: false\n")
    assert config_mod.load(argparse.Namespace(config=str(f)), {}).welcome is False
    f.write_text("instance: x\n")
    assert config_mod.load(argparse.Namespace(config=str(f)), {}).welcome is True


def test_no_env_switch_left():
    import subprocess
    from pathlib import Path
    src = Path(__file__).resolve().parents[2] / "src"
    assert subprocess.run(["grep", "-rl", "--include=*.py", "--include=*.js", "DOCKITCHEN_TEST_NO_WELCOME", str(src)], capture_output=True,
                          text=True).stdout == ""


def test_welcome_migration_on_existing_db(pg, tmp_path):
    """An account made at 0010 (a 0.4.0 database) survives 0011 with `welcome_dismissed` false: everyone sees it once."""
    engine = create_engine(pg)
    try:
        for f in sorted(dbupgrade.SCRIPTS.glob("*.sql")):
            if int(f.name[:4]) <= 10:
                shutil.copy(f, tmp_path / f.name)
        assert dbupgrade.upgrade(engine, tmp_path) == 10
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO account (id, user_id, email, name, method, role, state, password_hash) "
                              "VALUES (gen_random_uuid(), 'owner', 'owner@example.com', 'Owner', 'password', 'admin', "
                              "'active', 'h')"))
        assert dbupgrade.upgrade(engine) >= 11
        with engine.connect() as conn:
            row = conn.execute(text("SELECT user_id, password_hash, welcome_dismissed FROM account")).one()
        assert tuple(row) == ("owner", "h", False)
    finally:
        engine.dispose()
