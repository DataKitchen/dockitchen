"""Fix a typo while reviewing (0.7.1): the review panel's hand edit, over the normal per-paragraph edit path.

Owner asks, Bea reviews, Cal is a third person signed in. The security cases: only the one who may answer can use the
fix (the asker gets 403 and nothing is written), a fix then Accept covers and publishes exactly the fixed version, and
anyone else's change after the version the reviewer holds still makes Accept answer "changed since you read it"."""
from __future__ import annotations

import pytest
import yaml

from app.http import Live, get, post, sign_in_raw
from dockitchen import identity
from dockitchen.server import accounts
from server.test_human_review_api import BEA_PASSWORD, DOC, two, wait_jobs  # noqa: F401 - fixtures

CAL_EMAIL = "cal@example.org"


@pytest.fixture
def three(two):  # noqa: F811
    with two.s["app"].state.sessionmaker() as d:
        cal = accounts.create(d, CAL_EMAIL, "Cal", "password", "user", password=BEA_PASSWORD, approved_by="owner")
        d.commit()
        two.cal_id = identity.normalize(cal.user_id)
    cookies, csrf = sign_in_raw(two.s["port"], CAL_EMAIL, BEA_PASSWORD)
    two.cal = Live(two.s["port"], cookies, csrf, two.s["cfg"].workspace, None, two.s)
    return two


def _fix(who, cid, version, paragraph, text):
    return post(who, f"/api/docs/{DOC}/human-review/{cid}.fix",
                {"version": version, "paragraph": paragraph, "text": text})


def _edit(t, who, version, paragraph, text):
    r = post(who, f"/api/docs/{DOC}/rebuild", {"edits": [{"step": version, "target": paragraph, "text": text}]})
    assert r.status == 200, r.text
    wait_jobs(t.s)


def _step_meta(t, step) -> dict:
    folder = t.s["cfg"].workspace / "docs" / DOC / "recipe" / "steps"
    for f in folder.glob("*.md"):
        meta = yaml.safe_load(f.read_text().split("---", 2)[1])
        if meta.get("id") == step:
            return meta
    raise AssertionError(f"no step {step}")


def test_reviewer_fix_then_accept_and_publish_covers_the_fixed_version(two):  # noqa: F811
    cid = two.ask(notes="slug: fixed-page").json()["request"]["id"]
    st = two.review(two.bea)
    v1, paras = st["version"], st["paragraphs"]
    assert paras and all(p["id"] and p["text"] for p in paras)
    assert "paragraphs" not in two.review()           # the asker gets no fix list
    pid = paras[0]["id"]
    r = _fix(two.bea, cid, v1, pid, paras[0]["text"])
    assert r.status == 400 and "nothing changed" in r.json()["error"]
    r = _fix(two.bea, cid, v1, pid, "The fixed paragraph, typo gone.")
    assert r.status == 200, r.text
    assert r.json()["pinned"] is True and r.json()["base"] == v1 and r.json()["job"]
    wait_jobs(two.s)

    st = two.review(two.bea)
    (fx,) = st["fixes"]
    assert fx["after"] == v1 and fx["by"] == two.bea_id and fx["by_name"] == "Bea"
    assert st["version"] == fx["step"]                 # the fix is the current version: the panel moves to it
    assert any(p["text"] == "The fixed paragraph, typo gone." for p in st["paragraphs"])
    meta = _step_meta(two, fx["step"])
    assert meta["action"] == "edit" and meta["review_fix"] == cid and "Bea" in meta["by"]
    (row,) = two.audit("review_fixed")
    assert row.fields["request"] == cid and row.fields["paragraph"] == pid

    # the asker sees the reviewer edited: on the canvas
    data = get(two.owner, f"/docs/{DOC}/canvas/data.json").json()
    assert any(n.get("title") == "Typo fix by Bea" for n in data["nodes"])
    assert any("Typo fix by Bea (review)" in str(r.get("label")) for r in data.get("timeline") or [])

    # Accept the version read before the fix: refused; the fixed one: accepted and published, with the fix in it
    r = post(two.bea, f"/api/docs/{DOC}/human-review/{cid}.accept", {"version": v1})
    assert r.status == 400 and "changed since you read it" in r.json()["error"]
    r = post(two.bea, f"/api/docs/{DOC}/human-review/{cid}.accept", {"version": fx["step"], "publish": True})
    assert r.status == 200, r.text
    jobs = wait_jobs(two.s)
    assert jobs[-1].tool == "publish" and jobs[-1].status == "done"
    out = (two.s["cfg"].workspace / "out" / "fixed-page.md").read_text()
    assert "The fixed paragraph, typo gone." in out
    answer = _step_meta(two, r.json()["step"])
    assert answer["reviewed"] == fx["step"] and answer["fixes"] == [fx["step"]]
    data = get(two.owner, f"/docs/{DOC}/canvas/data.json").json()
    review = next(n for n in data["nodes"] if n.get("kind") == "human")
    assert "Bea fixed the text while reviewing" in review["tabs"][0]["text"]


def test_the_asker_cannot_use_the_fix(two):  # noqa: F811
    cid = two.ask().json()["request"]["id"]
    st = two.review()
    v1 = st["version"]
    pid = two.review(two.bea)["paragraphs"][0]["id"]
    r = _fix(two.owner, cid, v1, pid, "The asker's own change, marked as the reviewer's.")
    assert r.status == 403 and "you asked for this review" in r.json()["error"]
    assert two.review()["version"] == v1 and two.review()["fixes"] == []      # nothing written
    (row,) = two.audit("review_refused")
    assert row.fields["answer"] == "fix" and row.fields["status"] == 403
    assert not two.audit("review_fixed")
    # bad input, and a request no longer waiting
    assert _fix(two.bea, cid, v1, "-x", "text").status == 400
    assert _fix(two.bea, cid, v1, pid, "   ").status == 400
    assert _fix(two.bea, cid, "s999", pid, "text").status == 409
    assert post(two.owner, f"/api/docs/{DOC}/human-review/{cid}.cancel", {}).status == 200
    r = _fix(two.bea, cid, v1, pid, "Too late.")
    assert r.status == 409 and "no longer waiting" in r.json()["error"]
    late = two.audit("review_refused")[-1]       # the 409 for a closed request is audited like the other refusals
    assert late.fields["answer"] == "fix" and late.fields["status"] == 409 and "no longer waiting" in late.fields["reason"]
    assert not two.audit("review_fixed")


def test_a_third_persons_edit_still_invalidates(three):
    t = three
    cid = t.ask().json()["request"]["id"]
    st = t.review(t.bea)
    v1, paras = st["version"], st["paragraphs"]
    assert len(paras) >= 2, paras
    p1, p2 = paras[0]["id"], paras[1]["id"]

    # Bea fixes p1 (her version moves to the fix), then Cal edits p2: Accept on the fix is refused
    r = _fix(t.bea, cid, v1, p1, "Bea's typo fix.")
    assert r.status == 200 and r.json()["pinned"] is True
    wait_jobs(t.s)
    fix1 = t.review(t.bea)["fixes"][0]["step"]
    _edit(t, t.cal, fix1, p2, "Cal's change, unread by Bea.")
    assert t.review(t.bea)["version"] != fix1
    r = post(t.bea, f"/api/docs/{DOC}/human-review/{cid}.accept", {"version": fix1})
    assert r.status == 400 and "changed since you read it" in r.json()["error"]

    # Cal changes p1 after the version Bea holds: her fix of p1 is a conflict, and nothing is written
    v2 = t.review(t.bea)["version"]
    _edit(t, t.cal, v2, p1, "Cal rewrote p1.")
    r = _fix(t.bea, cid, v2, p1, "Bea's second fix.")
    assert r.status == 409 and r.json()["conflict"]["current_text"] == "Cal rewrote p1."
    assert len(t.review(t.bea)["fixes"]) == 1

    # a fix on an older version applies to the current draft (p2 unchanged since), but not straight on what Bea
    # held: her version does not move (pinned false, the fix's `after` is not her version), so Accept still refuses
    v3 = t.review(t.bea)["version"]
    r = _fix(t.bea, cid, v2, p2, "Bea fixed p2 on what she read.")
    assert r.status == 200 and r.json()["pinned"] is False and r.json()["base"] == v3
    wait_jobs(t.s)
    fx = t.review(t.bea)["fixes"][-1]
    assert fx["after"] == v3 != v2
    r = post(t.bea, f"/api/docs/{DOC}/human-review/{cid}.accept", {"version": v2})
    assert r.status == 400 and "changed since you read it" in r.json()["error"]
    assert t.review()["state"]["kind"] == "waiting"
    # Cal may review too (anyone signed in but the asker): a fix of his own is his
    r = _fix(t.cal, cid, fx["step"], p1, "Cal's fix as a reviewer.")
    assert r.status == 200, r.text
    wait_jobs(t.s)
    assert t.review(t.cal)["fixes"][-1]["by"] == t.cal_id


# 0.7.1 review: the fix's text goes through the paragraph edit, which parses it as markdown. Anything that is not
# exactly one paragraph (a heading, an image, a second block) would add structure to the post under the reviewer's
# "typo fix": refused with 400, and nothing is written.
STRUCTURE = [
    "Fixed typo.\n\n## New section\n\n![x](https://evil.example/x.png)",
    "## A new heading",
    "# A new title",
    "![x](https://evil.example/x.png)",
    "![x](https://evil.example/x.png)\n*Caption: hi*",
    "First paragraph.\n\nA second paragraph.",
    "Fixed typo.\n## A heading glued under it",
    "Fixed typo.\n![x](https://evil.example/x.png)",
    "```\ncode\n\nmore code\n```",
    "- one\n\n- two",
    "<!-- p99 -->\nFixed typo, posing as another paragraph.",
    "<!-- h:intro -->\n## Intro",
    "#### A deeper heading",
    "Fixed typo ![x](https://evil.example/x.png) inline.",
]


def test_a_fix_that_adds_structure_is_refused(two):  # noqa: F811
    cid = two.ask().json()["request"]["id"]
    st = two.review(two.bea)
    v1, pid = st["version"], st["paragraphs"][0]["id"]
    for text in STRUCTURE:
        r = _fix(two.bea, cid, v1, pid, text)
        assert r.status == 400, (text, r.text)
        assert "one paragraph" in r.json()["error"], text
    assert two.review(two.bea)["fixes"] == [] and two.review(two.bea)["version"] == v1
    assert not two.audit("review_fixed")
    # a paragraph over two lines is still one paragraph
    r = _fix(two.bea, cid, v1, pid, "A fixed paragraph\nover two lines.")
    assert r.status == 200, r.text


def _sibling_fix(t, step: str, by_name: str) -> str:
    """A copy of fix `step` on a side branch (same `after`, another id, made by `by_name`): a fix no longer in the
    version a reviewer accepts."""
    folder = t.s["cfg"].workspace / "docs" / DOC / "recipe" / "steps"
    src = next(f for f in folder.glob("*.md") if yaml.safe_load(f.read_text().split("---", 2)[1]).get("id") == step)
    head, rest = step.split("-", 1)
    sib = f"{head[:-1]}{(int(head[-1]) + 1) % 10}-{rest}"
    meta_text, body = src.read_text().split("---", 2)[1:]
    meta = yaml.safe_load(meta_text)
    meta["id"] = sib
    meta["by"] = f"{by_name.lower()} (for {by_name} <{by_name.lower()}@example.org> (app))"
    (folder / f"{sib}-edit.md").write_text("---\n" + yaml.safe_dump(meta, sort_keys=False) + "---" + body)
    return sib


def test_the_accepted_card_names_who_fixed_and_only_fixes_in_the_version(three):
    t = three
    cid = t.ask().json()["request"]["id"]
    st = t.review(t.bea)
    v1, paras = st["version"], st["paragraphs"]
    p2 = paras[1]["id"]
    # Cal fixes p2 (anyone signed in but the asker may review), and Bea accepts that version
    r = _fix(t.cal, cid, v1, p2, "Cal's typo fix.")
    assert r.status == 200, r.text
    wait_jobs(t.s)
    cal_fix = t.review(t.bea)["version"]
    assert cal_fix != v1
    aside = _sibling_fix(t, cal_fix, "Bea")         # a fix of Bea's on a side branch: not in what she accepts
    r = post(t.bea, f"/api/docs/{DOC}/human-review/{cid}.accept", {"version": cal_fix})
    assert r.status == 200, r.text
    wait_jobs(t.s)
    answer = _step_meta(t, r.json()["step"])
    assert answer["fixes"] == [cal_fix] and aside not in answer["fixes"]
    data = get(t.owner, f"/docs/{DOC}/canvas/data.json").json()
    review = next(n for n in data["nodes"] if n.get("kind") == "human")
    text = review["tabs"][0]["text"]
    assert "Cal fixed the text while reviewing" in text
    assert "Bea fixed" not in text


def test_a_stopped_fix_is_not_listed(two):  # noqa: F811
    cid = two.ask().json()["request"]["id"]
    st = two.review(two.bea)
    v1, pid = st["version"], st["paragraphs"][0]["id"]
    assert _fix(two.bea, cid, v1, pid, "A fix whose run stops.").status == 200
    wait_jobs(two.s)
    (fx,) = two.review(two.bea)["fixes"]
    # its run stopped (exit 1): the step stays, with no run to show
    build = two.s["cfg"].workspace / "docs" / DOC / "build" / fx["step"]
    found = list(build.rglob("latest"))
    assert found
    for f in found:
        f.unlink()
    assert two.review(two.bea)["fixes"] == []
