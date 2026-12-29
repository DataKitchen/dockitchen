"""Step 2.6 M2, Task 28: password accounts and request to join, on a team server.

`POST /signin/join` answers the same, after the same work, whether or not the email or username exists: one bcrypt hash
either way, one message, and only a new email makes a `pending` account. At 20 pending requests joining closes; a
client address may ask 5 times an hour; requests nobody answered go after 30 days. A company email (the configured
`signin.google_domain`) is told to use Google. Sign-in takes an email or a username."""
from __future__ import annotations

import datetime as dt
import re
import time

import pytest
from sqlalchemy import func, select

from app.browser import _skip_if_no_browser       # imported first: it pins Playwright's browser cache before HOME moves
from dockitchen import notify, portable
from dockitchen.server import accounts, housekeeping, join, passwords
from dockitchen.server.models import Account, AuditRecord

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

CSRF = "X-DocKitchen-CSRF"
GOOD = "plover tangerine kettle"


def page_token(c) -> str:
    r = c.get("/signin")
    assert r.status_code == 200, r.text
    m = re.search(r'<meta name="dk-csrf" content="([^"]+)">', r.text)
    assert m, r.text
    return m.group(1)


def ask(c, srv, *, name="Jo Example", email="jo@example.org", username="jo", password=GOOD, reason="I write docs",
        headers=None):
    token = page_token(c)
    h = {"Origin": srv["url"], CSRF: token, **(headers or {})}
    return c.post("/signin/join", json={"name": name, "email": email, "username": username, "password": password,
                                        "reason": reason}, headers=h)


def sign_in(c, srv, email, password):
    token = page_token(c)
    return c.post("/signin", json={"email": email, "password": password},
                  headers={"Origin": srv["url"], CSRF: token})


def db(srv):
    return srv["app"].state.sessionmaker()


def accounts_count(srv) -> int:
    with db(srv) as d:
        return d.scalar(select(func.count()).select_from(Account))


def account(srv, email):
    with db(srv) as d:
        return d.scalar(select(Account).where(Account.email == email))


def session_set(r, srv) -> bool:
    return any(h.startswith(srv["cfg"].session_cookie + "=") and not h.startswith(srv["cfg"].session_cookie + "=;")
               for h in r.headers.get_list("set-cookie"))


def seed_pending(srv, n: int) -> None:
    with db(srv) as d:
        for i in range(n):
            d.add(Account(user_id=f"seed{i}", email=f"seed{i}@example.org", name=f"Seed {i}", method="password",
                          role="user", state="pending", password_hash="x", username=f"seed{i}",
                          requested_at=dt.datetime.now(dt.UTC)))
        d.commit()


@pytest.fixture
def hashes(monkeypatch):
    calls = []
    real = passwords.hash_password

    def spy(pw):
        calls.append(1)
        return real(pw)
    monkeypatch.setattr(passwords, "hash_password", spy)
    return calls


@pytest.fixture
def sent(monkeypatch):
    """Every `notify.send_to` call, as (event, text)."""
    out = []

    def record(rules, event, payload):
        out.append((event, payload.get("text")))
        return []
    monkeypatch.setattr(notify, "send_to", record)
    return out


def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def test_join_answer_same_for_existing_email(served_team, hashes):
    srv = served_team()
    hashes.clear()              # the owner's and the dummy hash, made at start
    with srv["client"]() as c:
        before = accounts_count(srv)
        first = ask(c, srv, email="new@example.org", username="newbie")
        n_first = len(hashes)
        again = ask(c, srv, email="NEW@example.org", username="someone-else")      # the email exists
        n_again = len(hashes) - n_first
        clash = ask(c, srv, email="other@example.org", username="newbie")          # the username exists
        n_clash = len(hashes) - n_first - n_again
    assert first.status_code == again.status_code == clash.status_code == 200, (first.text, again.text, clash.text)
    assert first.content == again.content == clash.content
    assert first.json() == {"message": join.ANSWER}
    assert first.headers["content-type"] == again.headers["content-type"] == clash.headers["content-type"]
    assert accounts_count(srv) == before + 1
    assert (n_first, n_again, n_clash) == (1, 1, 1)
    acct = account(srv, "new@example.org")
    assert acct.state == "pending" and acct.method == "password" and acct.username == "newbie"
    assert acct.join_reason == "I write docs" and acct.requested_at is not None and acct.approved_by is None
    assert account(srv, "other@example.org") is None
    with db(srv) as d:
        rows = list(d.scalars(select(AuditRecord).where(AuditRecord.action == "join_requested")))
    assert len(rows) == 1 and rows[0].user_id == acct.user_id
    assert GOOD not in str(rows[0].fields) and "password" not in rows[0].fields


def test_join_user_id_is_username_or_suggestion(served_team):
    srv = served_team()
    with srv["client"]() as c:
        assert ask(c, srv, email="ann@example.org", username="ann").status_code == 200
        assert ask(c, srv, email="o2@example.org", username="owner").status_code == 200   # the owner's user_id
    assert account(srv, "ann@example.org").user_id == "ann"
    other = account(srv, "o2@example.org")
    assert other.user_id == "owner-2" and other.username == "owner"


def test_join_closes_at_20_and_alerts(served_team, sent):
    srv = served_team()
    seed_pending(srv, join.PENDING_CAP - 1)
    with srv["client"]() as c:
        r20 = ask(c, srv, name="Pat Twenty", email="pat20@example.org", username="pat20")
        r21 = ask(c, srv, name="Pat More", email="pat21@example.org", username="pat21")
    assert r20.json() == {"message": join.ANSWER}
    assert r21.status_code == 200 and r21.json() == {"message": join.CLOSED}
    assert account(srv, "pat20@example.org") is not None and account(srv, "pat21@example.org") is None
    with db(srv) as d:
        assert join.pending_count(d) == join.PENDING_CAP
    assert wait_for(lambda: len(sent) >= 2)
    time.sleep(0.2)
    events = [e for e, _ in sent]
    assert events.count("join_requests_closed") == 1
    assert events.count("join_request") == 1
    (text,) = [t for e, t in sent if e == "join_request"]
    assert text == f"Pat Twenty pat20@example.org asked to join DocKitchen ({srv['cfg'].instance})"


def test_pending_cannot_sign_in(served_team, monkeypatch):
    """Fix round 1 ruling: a pending account's right password answers exactly as a wrong one (401 WRONG, counted by
    the backoff), so join-then-sign-in cannot tell whether an email was free. Overrides the brief's 403."""
    srv = served_team()
    b = srv["app"].state.backoff
    now = b.clock()
    monkeypatch.setattr(b, "clock", lambda: now)        # a first failure waits 1 s: on a slow runner the sign-in's
                                                        # bcrypt alone could outlast it before the check below
    with srv["client"]() as c:
        assert ask(c, srv, email="wait@example.org", username="waiter").status_code == 200
    with srv["client"]() as c:
        right = sign_in(c, srv, "wait@example.org", GOOD)
    assert not session_set(right, srv)
    assert srv["app"].state.backoff.delay("acct:wait@example.org") > 0      # counted like a wrong password
    srv["app"].state.backoff.reset()
    with srv["client"]() as c:
        wrong = sign_in(c, srv, "wait@example.org", GOOD + "x")
    srv["app"].state.backoff.reset()
    with srv["client"]() as c:
        unknown = sign_in(c, srv, "nobody@example.org", GOOD)
    assert right.status_code == wrong.status_code == unknown.status_code == 401
    assert right.content == wrong.content == unknown.content
    assert right.json() == {"error": "the email or password is wrong"}


def test_join_then_signin_probe_same_answer(served_team):
    """The probe: join with X and P, then sign in with X and P. The same answers whether X existed or not."""
    srv = served_team()
    with db(srv) as d:
        accounts.create(d, "taken@example.org", "Taken", "password", "user", password="another fine passphrase",
                        approved_by="owner", username="takenname")
    answers = []
    for email, username in (("free@example.org", "freename"), ("taken@example.org", "probe1"),
                            ("free2@example.org", "takenname")):
        srv["app"].state.backoff.reset()
        with srv["client"]() as c:
            joined = ask(c, srv, email=email, username=username)
            by_email = sign_in(c, srv, email, GOOD)
            by_name = sign_in(c, srv, username, GOOD) if username != "takenname" else by_email
        answers.append((joined.status_code, joined.content, by_email.status_code, by_email.content))
        assert not session_set(by_email, srv) and not session_set(by_name, srv)
    assert answers[0] == answers[1] == answers[2]
    assert answers[0][2] == 401


def test_join_answer_says_wait_for_approval():
    assert "approved" in join.ANSWER


def test_company_domain_password_refused(served_team):
    srv = served_team()
    with srv["client"]() as c:
        a = ask(c, srv, email="jo@example.com", username="jo1")
        b = ask(c, srv, email="jo@EXAMPLE.com", username="jo2")
        ok = ask(c, srv, email="jo@example.org", username="jo3")
    assert a.status_code == b.status_code == 400
    assert "Google" in a.json()["error"] and a.json() == b.json()
    assert ok.status_code == 200
    assert account(srv, "jo@example.com") is None and account(srv, "jo@example.org") is not None


def test_company_email_helper(served_team):
    srv = served_team()
    cfg = srv["cfg"]
    assert join.company_email("a@Example.COM", cfg) and not join.company_email("a@example.com.evil", cfg)
    assert not join.company_email("a@sub.example.com", cfg)


def test_join_password_policy(served_team):
    srv = served_team()
    with srv["client"]() as c:
        common = ask(c, srv, email="c1@example.org", username="cee1", password="qwertyuiop")
        short = ask(c, srv, email="c2@example.org", username="cee2", password="abc1234")
    assert common.status_code == short.status_code == 400
    assert "password" in common.json()["error"] and "password" in short.json()["error"]
    assert account(srv, "c1@example.org") is None and account(srv, "c2@example.org") is None


def test_join_name_with_newline_refused(served_team, sent):
    srv = served_team()
    with srv["client"]() as c:
        r = ask(c, srv, name="Eve\nRequested-by: Chris", email="eve@example.org", username="eve")
        bad_user = ask(c, srv, email="u@example.org", username="No Spaces")
        bad_email = ask(c, srv, email="not-an-email", username="nomail")
    assert r.status_code == 400 and "name" in r.json()["error"]
    assert bad_user.status_code == 400 and bad_email.status_code == 400
    assert account(srv, "eve@example.org") is None and account(srv, "u@example.org") is None
    time.sleep(0.2)
    assert sent == []


def test_join_rate_limited_per_address(served_team):
    srv = served_team(trusted_proxies=("127.0.0.1",))
    host = f"127.0.0.1:{srv['port']}"

    def from_(c, ip, i):
        return ask(c, srv, email=f"r{ip[-1]}{i}@example.org", username=f"r{ip[-1]}x{i}",
                   headers={"X-Forwarded-For": ip, "X-Forwarded-Proto": "https", "Host": host})
    with srv["client"]() as c:
        first = [from_(c, "203.0.113.1", i).status_code for i in range(6)]
        other = from_(c, "203.0.113.2", 0)
    assert first == [200] * 5 + [429]
    assert other.status_code == 200 and other.json() == {"message": join.ANSWER}


def test_join_requests_expire_after_30_days(served_team):
    srv = served_team()
    with srv["client"]() as c:
        assert ask(c, srv, email="old@example.org", username="oldie").status_code == 200
    asked = account(srv, "old@example.org").requested_at
    with db(srv) as d:
        housekeeping.expire_join_requests(d, asked + dt.timedelta(days=29), srv["cfg"])
        d.commit()
    assert account(srv, "old@example.org") is not None
    with db(srv) as d:
        housekeeping.expire_join_requests(d, asked + dt.timedelta(days=31), srv["cfg"])
        d.commit()
    assert account(srv, "old@example.org") is None
    assert account(srv, "owner@example.com") is not None        # active accounts never expire
    assert housekeeping.expire_join_requests in housekeeping.JOBS


def test_join_off_answers_404(served_team):
    srv = served_team(join=False)
    with srv["client"]() as c:
        assert ask(c, srv).status_code == 404
        assert '<form id="dk-join"' not in c.get("/signin").text


def test_join_form_on_team_page(served_team):
    srv = served_team()
    with srv["client"]() as c:
        page = c.get("/signin").text
    assert '<form id="dk-join"' in page and "<summary>Request access" in page


def test_join_absent_in_single_user(served):
    import httpx
    srv = served()
    with httpx.Client(base_url=srv["url"], follow_redirects=False, timeout=30) as c:
        r = ask(c, srv)
        page = c.get("/signin").text
    assert r.status_code == 404
    assert '<form id="dk-join"' not in page and "<summary>Request access" not in page


def test_signin_by_username(served_team):
    srv = served_team()
    with db(srv) as d:
        accounts.create(d, "lee@example.org", "Lee", "password", "user", password=GOOD, approved_by="owner",
                        username="lee.writer")
    with srv["client"]() as c:
        by_name = sign_in(c, srv, "Lee.Writer", GOOD)
    with srv["client"]() as c:
        by_email = sign_in(c, srv, "LEE@example.org", GOOD)
    assert by_name.status_code == 200 and session_set(by_name, srv), by_name.text
    assert by_email.status_code == 200 and session_set(by_email, srv), by_email.text


def test_create_username_shape(served_team):
    srv = served_team()
    with db(srv) as d:
        for bad in ("ab", "-lead", "a" * 33, "has space", "a@b.c"):
            with pytest.raises(ValueError):
                accounts.create(d, f"x{len(bad)}@example.org", "X", "password", "user", password=GOOD,
                                approved_by="owner", username=bad)


def test_signin_field_takes_username():
    from dockitchen.server import signin as signin_mod
    page = signin_mod.PAGE.read_text()
    field = re.search(r'<input name="email"[^>]*>', page).group(0)
    assert 'type="text"' in field and 'type="email"' not in field and 'autocomplete="username"' in field
    assert "Email or username" in page


def test_signin_by_username_from_page_browser(served_team):
    pw_mod = pytest.importorskip("playwright.sync_api")
    srv = served_team()
    with db(srv) as d:
        accounts.create(d, "kim@example.org", "Kim", "password", "user", password=GOOD, approved_by="owner",
                        username="kim.page")
    pw = pw_mod.sync_playwright().start()
    try:
        try:
            browser = pw.chromium.launch()
        except Exception as e:      # noqa: BLE001 - skip only when the binary is missing (B7)
            _skip_if_no_browser(e)
            raise
        context = browser.new_context(ignore_https_errors=True)
        page = context.new_page()
        page.goto(srv["url"] + "/signin")
        page.fill("#dk-signin input[name=email]", "kim.page")
        page.fill("#dk-signin input[name=password]", GOOD)
        page.click("#dk-signin button[type=submit]")
        page.wait_for_url(lambda u: u.rstrip("/") == srv["url"])
        assert srv["cfg"].session_cookie in {c["name"] for c in context.cookies()}
        assert page.request.get(srv["url"] + "/api/workspace").status == 200
        browser.close()
    finally:
        pw.stop()
