"""The human review UI follow-ups (0.7.1), in a real browser (Playwright), on a served instance with Owner (asks), Bea
(reviews) and Cal (a third person):

- Fix a typo in the review panel: a hand edit of one paragraph, then the box stays on the fixed version and Accept
  covers it; a third person's edit after it still says the post changed;
- "Ask for a review…" in the top bar opens the Publish box's Ask form; hidden off a team server and while a request
  is open;
- after an Accept the canvas opens on the accepted version's draft card;
- "Waiting for you" on the Documents page: a table (post, who asked, when, where, due) or an empty state."""
from __future__ import annotations

from types import SimpleNamespace

from app.http import get, post
from server.test_human_review_api import BEA_EMAIL, BEA_PASSWORD, DOC, _page, browser, two, wait_jobs  # noqa: F401
from server.test_human_review_fix import CAL_EMAIL, three  # noqa: F401 - fixture


def _canvas(page):
    page.wait_for_function("() => [...document.querySelectorAll('iframe.cv')].length === 1")
    frame = next(f for f in page.frames if f.url.rstrip("/").endswith("/canvas"))
    frame.wait_for_function("() => !!window.DKCanvas")
    return frame


def _open_card(page, step: str) -> None:
    _canvas(page).wait_for_function("s => window.DKCanvas.current().step === s", arg=step, timeout=20000)


def test_fix_a_typo_then_accept_covers_the_fix(three, browser):  # noqa: F811
    t = three
    cid = t.ask().json()["request"]["id"]
    v1 = t.review(t.bea)["version"]
    errors: list[str] = []
    b = _page(t, browser, BEA_EMAIL, BEA_PASSWORD, f"/docs/{DOC}?review=1", errors)
    b.locator('[data-f="hr-fix-open"]').click()
    para = b.locator('[data-f="hr-fix-para"]')
    pid = para.input_value()
    assert pid and b.locator('[data-f="hr-fix-text"]').input_value()        # the paragraph's text, to change
    assert b.locator('[data-f="hr-accept"]').is_disabled()                # no Accept with an unsaved fix
    b.locator('[data-f="hr-fix-text"]').fill("Bea fixed this paragraph.")
    b.locator('[data-f="hr-fix-save"]').click()
    b.locator('[data-f="hr-fixed"]').wait_for(timeout=30000)
    assert b.locator('[data-f="hr-moved"]').count() == 0                  # her own fix: no "changed since"
    fix = t.review(t.bea)["fixes"][0]
    assert fix["after"] == v1 and fix["by"] == t.bea_id

    b.locator('[data-f="hr-accept"]').click()
    b.locator("#c-status", has_text="Accepted by Bea").wait_for()      # 0.7.1: the box closes on the yes
    b.locator(".pubpanel").wait_for(state="detached")
    (row,) = t.audit("review_accepted")
    assert row.fields["step"] and row.fields["request"] == cid
    _open_card(b, fix["step"])          # the canvas lands on the accepted version's draft card

    # the asker sees that the reviewer edited: the canvas names the fix
    from server.harness import OWNER_EMAIL, OWNER_PASSWORD
    a = _page(t, browser, OWNER_EMAIL, OWNER_PASSWORD, f"/docs/{DOC}", errors)
    _canvas(a).locator(".card", has_text="Typo fix by Bea").first.wait_for(state="attached", timeout=20000)
    data = get(t.owner, f"/docs/{DOC}/canvas/data.json").json()
    assert any(n.get("title") == "Typo fix by Bea" for n in data["nodes"])
    assert not errors, errors


def test_a_third_persons_edit_after_a_fix_still_says_changed(three, browser):  # noqa: F811
    t = three
    t.ask()
    errors: list[str] = []
    b = _page(t, browser, BEA_EMAIL, BEA_PASSWORD, f"/docs/{DOC}?review=1", errors)
    b.locator('[data-f="hr-fix-open"]').click()
    paras = t.review(t.bea)["paragraphs"]
    b.locator('[data-f="hr-fix-para"]').select_option(paras[0]["id"])
    b.locator('[data-f="hr-fix-text"]').fill("Bea's fix.")
    b.locator('[data-f="hr-fix-save"]').click()
    b.locator('[data-f="hr-fixed"]').wait_for(timeout=30000)
    fix = t.review(t.bea)["fixes"][0]["step"]
    r = post(t.cal, f"/api/docs/{DOC}/rebuild",
             {"edits": [{"step": fix, "target": paras[1]["id"], "text": "Cal's late change."}]})
    assert r.status == 200, r.text
    wait_jobs(t.s)
    b.locator('[data-f="hr-moved"]').wait_for(timeout=20000)
    assert b.locator('[data-f="hr-fix-open"]').count() == 0             # read it again before fixing more
    b.locator('[data-f="hr-accept"]').click()
    b.locator(".hr > p.err").wait_for()
    assert "changed since you read it" in b.locator(".hr > p.err").inner_text()
    assert not t.audit("review_accepted")
    assert not errors, errors


def test_ask_for_a_review_from_the_top_bar(two, browser):  # noqa: F811
    from server.harness import OWNER_EMAIL, OWNER_PASSWORD
    errors: list[str] = []
    a = _page(two, browser, OWNER_EMAIL, OWNER_PASSWORD, f"/docs/{DOC}", errors)
    ask = a.locator("#c-ask")
    ask.wait_for()
    assert ask.inner_text() == "Ask for a review…"
    ask.click()
    who = a.locator('[data-f="hr-reviewer"]')
    who.wait_for()
    a.wait_for_selector(f'[data-f="hr-reviewer"] option[value="{two.bea_id}"]', state="attached")
    a.wait_for_function("() => document.activeElement && document.activeElement.dataset.f === 'hr-reviewer'")
    who.select_option(two.bea_id)
    a.locator('[data-f="hr-to"]').select_option("page")
    a.locator('[data-f="hr-send"]').click()
    a.get_by_text("Waiting for Bea\u2019s review").wait_for()
    assert two.review()["request"]["reviewer_id"] == two.bea_id
    a.locator("#c-ask").wait_for(state="hidden")             # a request is open: nothing more to ask
    assert not errors, errors


def test_no_ask_button_off_a_team_server(served, browser):  # noqa: F811
    from server.harness import OWNER_EMAIL, OWNER_PASSWORD
    s = served()
    errors: list[str] = []
    a = _page(SimpleNamespace(s=s), browser, OWNER_EMAIL, OWNER_PASSWORD, f"/docs/{DOC}", errors)
    a.locator("#c-pub").wait_for()
    a.wait_for_function("() => window.DK && DK.docRefreshes() === 0")
    assert a.locator("#c-ask").is_hidden()
    a.goto(s["url"] + "/documents")
    a.wait_for_selector(".tablewrap")
    a.wait_for_timeout(500)
    assert a.locator(".hr-waitlist").count() == 0             # no list either
    assert not errors, errors


def test_waiting_for_you_list_and_accept_opens_the_card(two, browser):  # noqa: F811
    errors: list[str] = []
    b = _page(two, browser, BEA_EMAIL, BEA_PASSWORD, "/documents", errors)
    empty = b.locator(".hr-waitlist .hr-empty")
    empty.wait_for()
    assert "Nothing is waiting for you" in empty.inner_text()
    assert b.locator(".hr-waitlist .hr-count").count() == 0

    two.ask(note="Check the numbers, please.")
    b.reload()
    b.locator(".hr-waitlist tbody tr").wait_for()
    assert b.locator(".hr-waitlist .hr-count").inner_text() == "1"
    heads = b.locator(".hr-waitlist th").all_inner_texts()
    assert heads[:5] == ["Post", "Asked by", "Asked", "Publishes to", "Due"]
    cells = b.locator(".hr-waitlist tbody tr td").all_inner_texts()
    assert "Check the numbers, please." in cells[0]
    assert cells[1] == "Owner" and cells[2].startswith("Today, ") and cells[3] == "Page" and cells[4] == "31 Dec 2099"
    version = two.review(two.bea)["version"]
    b.locator(".hr-waitlist a", has_text="Review").click()
    b.locator('[data-f="hr-accept"]').click()
    b.locator("#c-status", has_text="Accepted by Bea").wait_for()      # 0.7.1: the box closes on the yes
    b.locator(".pubpanel").wait_for(state="detached")
    _open_card(b, version)
    b.goto(two.s["url"] + "/documents")
    b.locator(".hr-waitlist .hr-empty").wait_for()             # answered: nothing waiting
    assert not errors, errors
