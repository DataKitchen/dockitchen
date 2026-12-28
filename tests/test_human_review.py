"""Human review before publishing (0.7, human_review.py): a review request holds a live publish, a person other than
the one who asked answers it with a human-review step tied to the version they read, and a yes covers that version's
text, images, title and publish settings for one destination only. The gate applies on a team server only."""
from __future__ import annotations

import json

import pytest
import yaml

import json_cases
from dockitchen import comments, human_review as hr
from dockitchen import publish_queue as pq
from dockitchen.engine import heads, store
from dockitchen.engine.cli import BadInput
from dockitchen.engine.steps import list_steps

DOC = json_cases.DOC
APP = "Ana Reviewer <ana@example.org> (app)"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    """The case workspace (doc alpha, main at s001), a `page` destination with a working publisher, on a team server,
    as pat (who asks)."""
    f = json_cases.build(tmp_path)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.chdir(f.root)
    json_cases.add_page_destination(f)
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    monkeypatch.delenv("DOCKITCHEN_LAPTOP", raising=False)
    monkeypatch.delenv(hr.SINGLE_USER_ENV, raising=False)
    monkeypatch.setenv("DOCKITCHEN_NOTIFY", "off")
    monkeypatch.setenv("DOCKITCHEN_REQUESTED_BY", "Pat <pat@example.org> (app)")
    return f


def as_user(monkeypatch, user: str, via: str = "app") -> None:
    monkeypatch.setenv("DOCKITCHEN_USER", user)
    monkeypatch.setenv("GIT_AUTHOR_NAME", user.capitalize())
    monkeypatch.setenv("DOCKITCHEN_REQUESTED_BY", f"{user.capitalize()} <{user}@example.org> ({via})")


def ask(to: str = "page", reviewer: str = "ana", **settings) -> comments.Comment:
    return comments.add(DOC, "Please read it before it goes out.", kind="request", assignees=[reviewer],
                        due="2026-12-31", review={"to": to, "reviewer_name": "Ana",
                                                  **({"settings": settings} if settings else {})})


def dry(target: str = "page", **settings) -> dict:
    return pq.publish_to(DOC, target, settings, dry_run=True)


def set_requires(f, name: str = "page", on: bool = True) -> None:
    p = f.root / "org" / "destinations" / f"{name}.yaml"
    data = yaml.safe_load(p.read_text())
    data["requires_acceptance"] = on
    p.write_text(yaml.safe_dump(data, sort_keys=False))


def edit_main(f, text: str = "Changed words.") -> str:
    """A hand edit of p1 on main (as the CLI makes one); the new main step."""
    body = f.root.parent / "edit.md"
    body.write_text(text + "\n")
    out = json.loads(json_cases._must(["add", DOC, "edit", "--scope=paragraph", "--target=p1", "--body-file",
                                       str(body), "--json"], f.env | {"DOCKITCHEN_USER": "pat"}, f.root))
    json_cases._must(["run", DOC, out["step"], "--json"], f.env | {"DOCKITCHEN_USER": "pat"}, f.root)
    return heads.main(DOC)


# ---- asking

def test_ask_writes_a_review_request(ws):
    c = ask(slug="my-page")
    data = yaml.safe_load(comments.path(DOC, c.id).read_text())
    assert data["kind"] == "request" and data["assignees"] == ["ana"] and data["due"] == "2026-12-31"
    assert data["review"] == {"to": "page", "settings": {"slug": "my-page"}, "reviewer_name": "Ana",
                              "asked_by_name": "pat"}
    assert hr.open_request(DOC).id == c.id


def test_ask_refusals(ws):
    with pytest.raises(BadInput, match="ask someone else"):
        ask(reviewer="pat")
    with pytest.raises(BadInput, match="no destination"):
        ask(to="nowhere")
    with pytest.raises(BadInput, match="may not set url"):
        comments.add(DOC, "x", kind="request", assignees=["ana"], review={"to": "page", "settings": {"url": "x"}})
    with pytest.raises(BadInput, match="one reviewer"):
        comments.add(DOC, "x", kind="request", assignees=["ana", "bo"], review={"to": "page"})
    with pytest.raises(BadInput, match="for a request"):
        comments.add(DOC, "x", review={"to": "page"})
    ask()
    with pytest.raises(BadInput, match="already waiting for Ana"):
        ask(reviewer="bo")


def test_a_plain_request_holds_nothing(ws):
    comments.add(DOC, "Please add a quote.", kind="request", assignees=["ana"], due="2026-12-31")
    assert dry()["status"] == "would-publish"


def test_a_review_request_is_not_resolved_by_hand(ws):
    c = ask()
    with pytest.raises(BadInput, match="is a review request"):
        comments.resolve(DOC, c.id)


# ---- the gate

def test_without_a_request_or_the_setting_nothing_changes(ws):
    assert dry()["status"] == "would-publish"
    assert hr.state(DOC) is None


def test_an_open_request_holds_every_live_publish(ws):
    ask()
    res = dry()
    assert res["status"] == "failed" and res["error"].startswith("Waiting for Ana's review (asked by pat)")
    assert dry("blog")["status"] == "failed"            # any destination: the post waits (D10)
    # a draft needs no yes, where the destination holds drafts; `file` (this `page`) holds none, so draft: true is live
    assert hr.problem(DOC, heads.main(DOC), "page", "website", {"draft": "true"}) is None
    assert dry(draft="true")["status"] == "failed"
    res = pq.publish_to(DOC, "page", {})
    assert res["status"] == "failed" and "Waiting for Ana" in res["error"]
    assert not any(s.action == "publish" for s in list_steps(DOC))
    assert hr.state(DOC)["kind"] == "waiting" and hr.state(DOC)["word"] == "Waiting for Ana"


def test_a_laptop_is_never_held(ws, monkeypatch):
    ask()
    set_requires(ws)
    monkeypatch.setenv("DOCKITCHEN_LAPTOP", "1")
    assert dry()["status"] == "would-publish"
    monkeypatch.delenv("DOCKITCHEN_LAPTOP")
    monkeypatch.delenv("DOCKITCHEN_SERVER")
    assert dry()["status"] == "would-publish"


def test_requires_acceptance_needs_a_yes(ws):
    set_requires(ws)
    res = dry()
    assert res["status"] == "failed" and "Page needs a human review" in res["error"]
    assert dry("blog")["status"] != "failed" or "human review" not in dry("blog")["error"]
    assert hr.state(DOC, target="page")["kind"] == "needed"


# ---- answering

def test_accept_records_a_step_tied_to_the_version(ws, monkeypatch):
    c = ask()
    main = heads.main(DOC)
    as_user(monkeypatch, "pat")
    with pytest.raises(BadInput, match="cannot accept"):
        hr.accept(DOC, c.id, main)
    as_user(monkeypatch, "ana", via="mcp")
    with pytest.raises(BadInput, match="web app"):
        hr.accept(DOC, c.id, main)
    as_user(monkeypatch, "ana")
    with pytest.raises(BadInput, match="changed since you read it"):
        hr.accept(DOC, c.id, "s999")
    out = hr.accept(DOC, c.id, main)
    st = next(s for s in list_steps(DOC) if s.id == out["step"])
    assert st.action == "human-review" and st.after == main and st.extra["answer"] == "accepted"
    assert st.extra["reviewed"] == main and st.extra["reviewer"] == "ana" and st.extra["asked_by"] == "pat"
    assert st.extra["doc_sha"] == store.sha(store.latest_document(DOC, main).render())
    assert heads.main(DOC) == st.id
    assert comments.get(DOC, c.id).status == "resolved"
    assert comments.get(DOC, c.id).review["answer"] == "accepted"
    assert dry()["status"] == "would-publish"
    assert hr.state(DOC)["kind"] == "accepted" and hr.state(DOC)["word"] == "Accepted by Ana"
    res = pq.publish_to(DOC, "page", {})
    assert res["status"] == "done", res


def test_edit_while_waiting_the_reviewer_reads_the_new_version(ws, monkeypatch):
    c = ask()
    old = heads.main(DOC)
    new = edit_main(ws)
    assert hr.open_request(DOC).id == c.id          # the request stays open; the reviewer sees the new version
    as_user(monkeypatch, "ana")
    with pytest.raises(BadInput, match="changed since you read it"):
        hr.accept(DOC, c.id, old)
    out = hr.accept(DOC, c.id, new)
    assert next(s for s in list_steps(DOC) if s.id == out["step"]).extra["reviewed"] == new


def test_a_change_after_the_yes_needs_a_new_one(ws, monkeypatch):
    c = ask()
    as_user(monkeypatch, "ana")
    hr.accept(DOC, c.id, heads.main(DOC))
    as_user(monkeypatch, "pat")
    edit_main(ws)
    res = dry()
    assert res["status"] == "failed" and "changed after Ana accepted it" in res["error"]
    assert hr.state(DOC)["kind"] == "needed"
    assert dry("blog")["status"] != "failed" or "human review" not in str(dry("blog").get("error"))


def test_a_batch_edit_after_the_yes_needs_a_new_one(ws, monkeypatch):
    """0.7: a batch edit (edit_many, `add edit --scope paragraphs`) is a change like any edit."""
    c = ask()
    as_user(monkeypatch, "ana")
    hr.accept(DOC, c.id, heads.main(DOC))
    as_user(monkeypatch, "pat")
    body = ws.root.parent / "edits.yaml"
    body.write_text(yaml.safe_dump({"edits": [{"target": "p1", "text": "New one."}, {"target": "p2", "text": "New two."}]}))
    env = ws.env | {"DOCKITCHEN_USER": "pat"}
    out = json.loads(json_cases._must(["add", DOC, "edit", "--scope=paragraphs", "--body-file", str(body), "--json"],
                                      env, ws.root))
    json_cases._must(["run", DOC, out["step"], "--json"], env, ws.root)
    res = dry()
    assert res["status"] == "failed" and "changed after Ana accepted it" in res["error"]


def test_other_publish_settings_need_a_new_yes(ws, monkeypatch):
    c = ask(slug="first-slug")
    as_user(monkeypatch, "ana")
    hr.accept(DOC, c.id, heads.main(DOC))
    assert dry(slug="first-slug")["status"] == "would-publish"
    res = dry(slug="other-slug")
    assert res["status"] == "failed" and "changed after Ana accepted it" in res["error"]
    assert dry(slug="first-slug", title="Another title")["status"] == "failed"


def test_another_image_file_needs_a_new_yes(ws, monkeypatch):
    img = ws.docs / DOC / "images" / "out" / "pic.png"
    img.parent.mkdir(parents=True)
    img.write_bytes(b"\x89PNG one")
    text = store.latest_document(DOC, heads.main(DOC)).render()
    assert hr.images_sha(DOC, text) == hr.images_sha(DOC, text)
    with_img = text + "\n![a picture](images/out/pic.png)\n"
    before = hr.images_sha(DOC, with_img)
    img.write_bytes(b"\x89PNG two")
    assert hr.images_sha(DOC, with_img) != before


def test_ask_for_changes_sends_it_back_as_a_comment(ws, monkeypatch):
    c = ask()
    as_user(monkeypatch, "ana")
    with pytest.raises(BadInput, match="note is empty"):
        hr.ask_changes(DOC, c.id, heads.main(DOC), "  ")
    out = hr.ask_changes(DOC, c.id, heads.main(DOC), "Cut the second paragraph.")
    st = next(s for s in list_steps(DOC) if s.id == out["step"])
    assert st.extra["answer"] == "changes" and st.extra["note"] == "Cut the second paragraph."
    made = comments.get(DOC, out["change_comment"]["id"])
    assert made.kind == "comment" and made.status == "open" and made.author == "ana"
    assert made.body == "Cut the second paragraph." and made.step == st.extra["reviewed"]
    res = dry()
    assert res["status"] == "failed" and res["error"].startswith("Changes asked for by Ana")
    assert hr.state(DOC)["kind"] == "changes" and hr.state(DOC)["note"] == "Cut the second paragraph."
    assert not any(s.action == "publish" for s in list_steps(DOC))


def test_only_the_asker_cancels_or_moves(ws, monkeypatch):
    c = ask()
    as_user(monkeypatch, "ana")
    with pytest.raises(BadInput, match="only pat"):
        hr.cancel(DOC, c.id)
    with pytest.raises(BadInput, match="only pat"):
        hr.move(DOC, c.id, "bo")
    as_user(monkeypatch, "pat")
    with pytest.raises(BadInput, match="ask someone else"):
        hr.move(DOC, c.id, "pat")
    out = hr.move(DOC, c.id, "bo", "Bo")
    assert out["comment"]["assignees"] == ["bo"] and out["comment"]["review"]["moved_from"] == ["ana"]
    assert hr.state(DOC)["word"] == "Waiting for Bo"
    hr.cancel(DOC, c.id)
    assert comments.get(DOC, c.id).review["answer"] == "cancelled"
    assert dry()["status"] == "would-publish"       # cancelled: nothing holds it (no setting, no answer before)
    with pytest.raises(BadInput, match="no longer waiting"):
        hr.cancel(DOC, c.id)


# ---- never repeated

def test_replay_and_rebuild_never_repeat_a_yes(ws, monkeypatch):
    from dockitchen.engine.replay import plan_replay, plan_stale
    c = ask()
    as_user(monkeypatch, "ana")
    yes = hr.accept(DOC, c.id, heads.main(DOC))["step"]
    assert yes not in plan_replay(DOC, "seed").steps
    assert yes not in plan_stale(DOC, "seed").steps
    code, out, err = json_cases.run_json(["run", DOC, yes, "--json"], ws.env, ws.root)
    assert code == 2 and "never run again" in out + err
    code, out, err = json_cases.run_json(["add", DOC, "human-review", "--json"], ws.env, ws.root)
    assert code == 2 and "never added as a step" in out + err
    # a new run of the reviewed step (a replay, a redraft) is another version: the old yes no longer covers it
    ws.responses.write_text(json.dumps([f"<text>{json_cases.DRAFT}</text>"]))
    json_cases._must(["run", DOC, "s001", "--fresh", "--no-review", "--no-steps", "--json"], ws.env, ws.root)
    ws.responses.write_text("[]")
    from dockitchen.engine import heads as hd
    hd.set_main(DOC, "s001")
    res = dry()
    assert res["status"] == "failed" and "changed after Ana accepted it" in res["error"]


def _as_ana(argv: list[str], f) -> tuple[int, str, str]:
    """`dockitchen <argv>` as Ana from the web app (run_json drops DOCKITCHEN_REQUESTED_BY)."""
    import os
    import subprocess
    import sys
    env = {**os.environ, **f.env, "DOCKITCHEN_USER": "ana", "GIT_AUTHOR_NAME": "Ana", "DOCKITCHEN_REQUESTED_BY": APP,
           "DOCKITCHEN_SERVER": "1"}
    p = subprocess.run([sys.executable, "-m", "dockitchen", *argv], cwd=f.root, env=env, capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def test_the_cli_answers(ws):
    c = ask()
    code, out, err = _as_ana(["human-review", DOC, c.id, "accept", "--json"], ws)
    assert code == 2 and "needs --version" in out + err
    code, out, err = _as_ana(["human-review", DOC, c.id, "accept", "--version", heads.main(DOC), "--json"], ws)
    assert code == 0, out + err
    obj = json.loads(out)
    assert obj["answer"] == "accepted" and obj["step"] and obj["comment"]["review"]["step"] == obj["step"]
    code, out, err = json_cases.run_json(["comment", "list", DOC, "--all", "--reviews", "--json"], ws.env, ws.root)
    assert code == 0 and [x["id"] for x in json.loads(out)["comments"]] == [c.id]


# ---- what people see: the canvas and the Documents status

def test_canvas_and_status(ws, monkeypatch):
    from dockitchen import flow_canvas
    from dockitchen.app import docstate
    d = flow_canvas.build(DOC)
    assert not [n for n in d["nodes"] if n["kind"] == "human"]       # nothing asked, no setting: no box
    assert docstate.state(DOC).key not in ("review_waiting", "review_needed")
    c = ask()
    d = flow_canvas.build(DOC)
    box = next(n for n in d["nodes"] if n["id"] == "review-pending")
    assert box["kind"] == "human" and box["waiting"] == "waiting" and box["title"] == "Waiting for Ana"
    pub = next(n for n in d["nodes"] if n["kind"] == "publish")
    assert {"from": "review-pending", "to": pub["id"]} == {k: e[k] for e in d["edges"] if e["to"] == pub["id"]
                                                            for k in ("from", "to")}
    st = docstate.state(DOC)
    assert (st.key, st.word, st.tone) == ("review_waiting", "Waiting for Ana", "wait")
    assert "due 2026-12-31" in st.guide
    as_user(monkeypatch, "ana")
    yes = hr.accept(DOC, c.id, heads.main(DOC))["step"]
    d = flow_canvas.build(DOC)
    box = next(n for n in d["nodes"] if n["id"] == f"{yes}-review")
    assert box["kind"] == "human" and box["title"] == "Accepted by Ana" and not box.get("waiting")
    assert "review-pending" not in {n["id"] for n in d["nodes"]}
    pub = next(n for n in d["nodes"] if n["kind"] == "publish")
    assert any(e["from"] == box["id"] and e["to"] == pub["id"] for e in d["edges"])
    assert [r for r in d["timeline"] if r["kind"] == "human" and r["step"] == yes]
    assert docstate.state(DOC).key == "review_accepted"
    as_user(monkeypatch, "pat")
    edit_main(ws)
    assert docstate.state(DOC).key == "review_needed"
    d = flow_canvas.build(DOC)
    assert next(n for n in d["nodes"] if n["id"] == "review-pending")["waiting"] == "needed"


def test_a_laptop_shows_no_review(ws, monkeypatch):
    from dockitchen import flow_canvas
    set_requires(ws)
    monkeypatch.setenv("DOCKITCHEN_LAPTOP", "1")
    assert not [n for n in flow_canvas.build(DOC)["nodes"] if n["kind"] == "human"]
    assert hr.state(DOC) is None


# ---- notifications

def test_request_rules_hear_review_events(ws, monkeypatch):
    from dockitchen import notify
    rule = notify.Rule(on=("request",), kind="slack", secret="SLACK_HOOK")  # noqa: E501
    assert notify.listens(rule, "review_requested") and notify.listens(rule, "review_accepted")
    assert not notify.listens(notify.Rule(on=("mention",), kind="slack", secret="SLACK_HOOK"), "review_requested")


def test_review_payload_tags_by_member_id(ws):
    from dockitchen import notify
    c = ask()
    text = hr.event_text("review_requested", DOC, c, tag="Ana")
    tagged = hr.event_text("review_requested", DOC, c, tag=notify.TAG)
    out = notify.review_payload("review_requested", DOC, c, text, tagged=tagged, slack_id="U0ANA1234")
    assert "<@U0ANA1234>" in out["slack_text"] and "Ana" in out["text"]
    assert "slack_text" not in notify.review_payload("review_requested", DOC, c, text, tagged=tagged, slack_id="bad")


def test_comment_commands_get_the_notify_secrets(ws, monkeypatch):
    """The team-server Slack fix (0.7): a `comment` command run for the app or MCP gets the workspace's notify rules'
    secrets (the child's environment is an allowlist), and nothing else does."""
    from dockitchen import mcp_tools, notify
    from dockitchen import workspace
    p = ws.root / workspace.FILE
    data = (yaml.safe_load(p.read_text()) if p.is_file() else None) or {}
    data["notify"] = [{"on": ["request"], "kind": "slack", "secret": "SLACK_HOOK"}]
    p.write_text(yaml.safe_dump(data, sort_keys=False))
    workspace._load.cache_clear()
    monkeypatch.setenv("SLACK_HOOK", "https://hooks.slack.com/services/T/B/x")
    assert notify.secrets_env(ws.root) == {"SLACK_HOOK": "https://hooks.slack.com/services/T/B/x"}
    seen = {}

    def fake_popen(cmd, cwd=None, env=None, **kw):
        seen["env"] = env
        raise RuntimeError("stop here")
    monkeypatch.setattr(mcp_tools.portable, "popen_group", fake_popen)
    for argv, want in ((["comment", "list", DOC], True), (["status", DOC], False)):
        seen.clear()
        try:
            mcp_tools.run_sync(argv, ws.root, {}, None)
        except Exception:  # noqa: BLE001
            pass
        assert ("SLACK_HOOK" in (seen.get("env") or {})) is want, argv


def test_laptop_says_requires_acceptance_does_nothing_here(ws, monkeypatch):
    set_requires(ws)
    assert hr.laptop_note() is None                 # a team server: it applies
    monkeypatch.setenv("DOCKITCHEN_LAPTOP", "1")
    assert "page: requires_acceptance applies only on a team server" in hr.laptop_note()
    assert hr.laptop_note("blog") is None
    env = {k: v for k, v in ws.env.items()}
    code, out, err = json_cases.run_json(["doctor", "--json"], {**env, "DOCKITCHEN_SERVER": ""}, ws.root)
    assert "requires_acceptance applies only on a team server" in out + err


def test_a_webhook_draft_is_still_held(ws):
    """A destination that holds no drafts (a webhook) sends `draft: true` out live: a review still holds it."""
    ask()
    assert "Waiting for Ana" in hr.problem(DOC, heads.main(DOC), "page", "webhook", {"draft": "true"})
    assert hr.problem(DOC, heads.main(DOC), "page", "website", {"draft": "true"}) is None
    # a name nothing knows is no draft either (the made-up publisher this test used to pass)
    assert "Waiting for Ana" in hr.problem(DOC, heads.main(DOC), "page", "nothing-known", {"draft": "true"})


# ---- 0.7 review fixes

MAPPED = "def mine(doc, settings):\n    return {'path': 'out/mine.md'}\n"     # a publishers: function: it never drafts


def add_mapped(f, requires: bool = False) -> None:
    """A `publishers:` map destination `mapped` (how: mine) whose function never reads `draft`."""
    from dockitchen import workspace
    (f.root / "pubs").mkdir(exist_ok=True)
    (f.root / "pubs" / "mine.py").write_text(MAPPED)
    p = f.root / workspace.FILE
    data = yaml.safe_load(p.read_text()) or {}
    data["publishers"] = {"mine": "pubs/mine.py"}
    p.write_text(yaml.safe_dump(data, sort_keys=False))
    dest = {"name": "mapped", "label": "Mapped", "runs": "server-queue", "how": "mine"}
    if requires:
        dest["requires_acceptance"] = True
    (f.root / "org" / "destinations" / "mapped.yaml").write_text(yaml.safe_dump(dest, sort_keys=False))
    workspace._load.cache_clear()


def _mcp_held(monkeypatch, files: dict):
    """server.publish._refuse_held for an MCP publish of main to `page`/`mapped` with these note files: the audit
    rows it wrote, and the error it raised (or None)."""
    from types import SimpleNamespace
    from dockitchen import jobs
    from dockitchen.server import publish as sp
    rows = []
    monkeypatch.setattr(sp.audit, "record", lambda session, action, account, **kw: rows.append((action, kw)))
    monkeypatch.setattr(sp, "_account", lambda session, requester: None)
    req = jobs.JobRequest(tool="request_publish", doc=DOC, calls=[[]], files=files, backend="", estimate_calls=0,
                          requester=SimpleNamespace(key="pat", via="mcp", name="Pat"))

    def go(target: str = "page"):
        rows.clear()
        try:
            sp._refuse_held(None, req, target, heads.main(DOC))
        except Exception as e:  # noqa: BLE001
            return e, list(rows)
        return None, list(rows)
    return go


def test_a_map_function_draft_is_held(ws, monkeypatch):
    """`draft: true` to a `publishers:` function that never drafts goes out live: held by an open request and by
    requires_acceptance, in publish_to, the publish step's backstop and MCP's _refuse_held."""
    add_mapped(ws, requires=True)
    from dockitchen import live_gate
    assert not live_gate.can_draft("mine")
    res = dry("mapped", draft="true")
    assert res["status"] == "failed" and "Mapped needs a human review" in res["error"]
    err, rows = _mcp_held(monkeypatch, {"note-draft": "true"})("mapped")
    assert err is not None and "Mapped needs a human review" in str(err) and rows[0][0] == "publish_refused"
    ask()
    res = dry("mapped", draft="true")
    assert res["status"] == "failed" and "Waiting for Ana" in res["error"]
    err, rows = _mcp_held(monkeypatch, {"note-draft": "true"})("mapped")
    assert "Waiting for Ana" in str(err) and rows[0][1]["waits_for"] == "ana"
    # the backstop: a publish step made by hand, run as the server's child would run it
    added = json.loads(json_cases._must(["add", DOC, "publish", "--publisher", "mine", "--set", "draft=true",
                                         "--json"], ws.env, ws.root))
    code, out, err_ = json_cases.run_json(["publish", DOC, added["step"], "--json"],
                                          {**ws.env, "DOCKITCHEN_SERVER": "1"}, ws.root)
    assert code != 0 and "Waiting for Ana" in out + err_
    assert not (ws.root / "out" / "mine.md").exists()


def test_a_later_ask_for_changes_takes_back_the_yes(ws, monkeypatch):
    c = ask()
    as_user(monkeypatch, "ana")
    hr.accept(DOC, c.id, heads.main(DOC))
    assert dry()["status"] == "would-publish"
    as_user(monkeypatch, "pat")
    c2 = ask(reviewer="bo")
    as_user(monkeypatch, "bo")
    hr.ask_changes(DOC, c2.id, heads.main(DOC), "Not yet: check the numbers.")
    res = dry()
    assert res["status"] == "failed" and res["error"].startswith("Changes asked for by Bo")
    assert hr.covering(DOC, heads.main(DOC), "page", {}) is None


def test_nobody_answers_off_a_team_server(ws, monkeypatch):
    """Off a team server anyone can set the user id: accept and changes are refused there (a laptop has no human
    review), whatever DOCKITCHEN_REQUESTED_BY says."""
    c = ask()
    as_user(monkeypatch, "ana")
    for off in ({"DOCKITCHEN_SERVER": None}, {"DOCKITCHEN_LAPTOP": "1"}, {hr.SINGLE_USER_ENV: "1"}):
        for k, v in off.items():
            if v is None:
                monkeypatch.delenv(k, raising=False)
            else:
                monkeypatch.setenv(k, v)
        with pytest.raises(BadInput, match="needs a team server"):
            hr.accept(DOC, c.id, heads.main(DOC))
        with pytest.raises(BadInput, match="needs a team server"):
            hr.ask_changes(DOC, c.id, heads.main(DOC), "x")
        monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
        monkeypatch.delenv("DOCKITCHEN_LAPTOP", raising=False)
        monkeypatch.delenv(hr.SINGLE_USER_ENV, raising=False)
    assert comments.get(DOC, c.id).status == "open"
    assert not hr.answers(DOC)


def test_a_single_user_server_is_like_a_laptop(ws, monkeypatch):
    from types import SimpleNamespace
    from dockitchen import server as server_mod
    from dockitchen.server import human_review as srv
    ask()
    set_requires(ws)
    monkeypatch.setenv(hr.SINGLE_USER_ENV, "1")
    assert not hr.on_team_server()
    assert dry()["status"] == "would-publish"
    assert hr.state(DOC) is None
    assert "requires_acceptance applies only on a team server" in hr.laptop_note()
    assert srv.team(SimpleNamespace(laptop=False, single_user=True)) is False
    assert srv.team(SimpleNamespace(laptop=False, single_user=False)) is True
    # the server marks itself, and its children inherit the mark (env.TUNING)
    from dockitchen.backends import env as backend_env
    for k in server_mod.LAPTOP_ENV:
        monkeypatch.delenv(k, raising=False)
    server_mod._set_laptop_env(SimpleNamespace(laptop=False, single_user=False))
    assert hr.SINGLE_USER_ENV not in __import__("os").environ
    server_mod._set_laptop_env(SimpleNamespace(laptop=False, single_user=True))
    assert backend_env.tuning().get(hr.SINGLE_USER_ENV) == "1"


def test_after_a_plain_accept_anyone_publishes_with_the_yes_settings(ws, monkeypatch):
    """D4: after Accept, a publish with no settings, or only `draft: false`, goes out with the request's settings
    underneath; another slug is still refused. In publish_to and in MCP's _refuse_held."""
    c = ask(slug="the-slug")
    as_user(monkeypatch, "ana")
    hr.accept(DOC, c.id, heads.main(DOC))
    as_user(monkeypatch, "pat")
    assert dry()["status"] == "would-publish"
    res = dry(draft="false")
    assert res["status"] == "would-publish" and res["settings"]["slug"] == "the-slug", res
    assert dry(slug="other")["status"] == "failed"
    held = _mcp_held(monkeypatch, {})
    assert held()[0] is None
    held = _mcp_held(monkeypatch, {"note-draft": "false"})
    assert held()[0] is None
    held = _mcp_held(monkeypatch, {"note-slug": "other"})
    assert "changed after Ana accepted it" in str(held()[0])
    res = pq.publish_to(DOC, "page", {"draft": "false"})
    assert res["status"] == "done", res
    assert (ws.root / "out" / "the-slug.md").is_file()


def test_rebuild_and_revert_leave_review_requests_alone(ws):
    from types import SimpleNamespace
    from dockitchen import changes, mcp_tools
    plain = comments.add(DOC, "Shorter, please.", target="p1")
    c = ask()
    calls, files = mcp_tools._rebuild_plan({"doc": DOC}, ws.root, None)
    assert c.id not in json.dumps(calls) and plain.id in json.dumps(calls)
    with pytest.raises(mcp_tools.ArgError, match="not an open comment"):
        mcp_tools._rebuild_plan({"doc": DOC, "comments": [c.id]}, ws.root, None)
    st = SimpleNamespace(action="revise", extra={"comments": [c.id, plain.id]}, after="s001")
    assert [x.id for x in changes.comments_used(DOC, st)] == [plain.id]
    assert comments.decline(DOC, c.id) is None and comments.undecline(DOC, c.id) is None
    assert comments.get(DOC, c.id).status == "open"


def test_a_queue_run_honours_the_review(ws, monkeypatch):
    path = pq.request(DOC, "page", {}, by="pat")
    ask()
    monkeypatch.setattr(pq, "in_server", lambda: False)     # what a queue run on a team server would get to
    res = pq.process_one(path, dry_run=True)
    assert res["status"] == "failed" and "Waiting for Ana" in res["error"]


def test_a_broken_request_file_holds_the_publish(ws):
    c = ask()
    p = comments.path(DOC, c.id)
    p.write_text(p.read_text() + "\n  : [not yaml\n")
    res = dry()
    assert res["status"] == "failed" and "do not read" in res["error"] and p.name in res["error"]
    p.write_text("review: {to: page\n")          # what is left of one
    assert "do not read" in dry()["error"]
    p.unlink()
    assert dry()["status"] == "would-publish"


def test_answer_waits_for_a_running_job(ws, monkeypatch):
    from dockitchen import jobs
    c = ask()
    as_user(monkeypatch, "ana")
    monkeypatch.setattr(jobs, "_live_on", lambda d, doc: "j123" if doc == DOC else None)
    with pytest.raises(BadInput, match="job j123 is still running"):
        hr.accept(DOC, c.id, heads.main(DOC))
    assert comments.get(DOC, c.id).status == "open" and not hr.answers(DOC)


def test_needed_box_shows_for_a_destination_that_is_not_the_first(ws):
    """Nobody asked yet: the box and the status name the first destination that needs a yes, not the template's
    first destination (site), and the ask form starts on it."""
    from dockitchen.app import docstate
    set_requires(ws)
    assert hr.needed_target(DOC) == "page"
    assert hr.state(DOC)["kind"] == "needed" and hr.state(DOC)["to"] == "page"
    assert docstate.state(DOC).key == "review_needed"


def test_comment_secrets_only_for_rules_a_comment_sets_off(ws, monkeypatch):
    from dockitchen import notify, workspace
    p = ws.root / workspace.FILE
    data = yaml.safe_load(p.read_text()) or {}
    data["notify"] = [{"on": ["request"], "kind": "slack", "secret": "SLACK_HOOK"},
                      {"on": ["publish"], "kind": "slack", "secret": "PUBLISH_HOOK"}]
    p.write_text(yaml.safe_dump(data, sort_keys=False))
    workspace._load.cache_clear()
    monkeypatch.setenv("SLACK_HOOK", "https://hooks.slack.com/services/T/B/x")
    monkeypatch.setenv("PUBLISH_HOOK", "https://hooks.slack.com/services/T/B/y")
    assert notify.secrets_env(ws.root) == {"SLACK_HOOK": "https://hooks.slack.com/services/T/B/x"}


def test_slack_text_names_the_title(ws):
    c = ask()
    text = hr.event_text("review_requested", DOC, c, title="A title")
    assert "review A title for" in text
