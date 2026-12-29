"""What the document view does, through the API (Step 2.5, Task 10): each host action's CLI calls, the files that
carry its text and its estimate; a second job on a document refused with 409; prune previews before it deletes;
flag-like identifiers refused before anything runs; free text never in a job's calls."""
from __future__ import annotations

import json
import os
import time

import pytest
import yaml

from dockitchen import jobs
from dockitchen.app import bridge

from .http import post, running
from .workspace import _answers, _drafted, _js, build_app_ws


@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    f = build_app_ws(tmp_path_factory.mktemp("actionsapi"))
    for doc in ("prunable", "textdoc", "commented", "stopper", "handpicked", "reverting", "clashing", "clashing2",
                "clashing3", "batched"):
        _drafted(f, doc)
    _drafted(f, "applied")                       # a review whose points an apply-review step already applied
    review = _js(f, "add", "applied", "review", "--reviewers", "editor")["step"]
    _answers(f, "<text>1. [high] Cut the intro.</text>")
    _js(f, "run", "applied", review, "--no-meta")
    _js(f, "add", "applied", "apply-review", f"--from-review={review}", "--body", "Cut the intro.")
    f.applied_review = review
    _drafted(f, "moved")                         # an applied review the draft has moved on from (a revise on top)
    moved = _js(f, "add", "moved", "review", "--reviewers", "editor")["step"]
    _answers(f, "<text>1. [high] Cut the intro.</text>")
    _js(f, "run", "moved", moved, "--no-meta")
    _js(f, "add", "moved", "apply-review", f"--from-review={moved}", "--body", "Cut the intro.")
    _js(f, "add", "moved", "revise", "--body", "Shorter.")
    f.moved_review = moved
    _drafted(f, "reapplied")                     # an apply that ran and is the current version, as after Write it
    rr = _js(f, "add", "reapplied", "review", "--reviewers", "editor")["step"]
    _answers(f, "<text>1. [high] Cut the intro.\n2. [low] Name the reader.</text>")
    _js(f, "run", "reapplied", rr, "--no-meta")
    _answers(f, "## Apply\n1. [editor 1] Cut the intro.\n## Rejected\n- [editor 2]: not asked for.\n")
    _js(f, "meta-review", "reapplied", rr)
    f.reapplied_auto = _js(f, "add", "reapplied", "apply-review", f"--from-review={rr}", "--body", "Cut the intro.")["step"]
    _answers(f, "<text># reapplied\n\nThe intro, cut.\n</text>")
    _js(f, "run", "reapplied", f.reapplied_auto)
    f.reapplied_review = rr
    st = f.docs / "handpicked" / "state.yaml"          # its meta-reviewer picks; the person applies (Task 16)
    st.write_text(yaml.safe_dump({**(yaml.safe_load(st.read_text()) or {}), "auto_meta": False}))
    _drafted(f, "newer")
    lock = f.docs / "newer" / "recipe" / "lock.yaml"
    data = yaml.safe_load(lock.read_text()) if lock.is_file() else {}
    lock.write_text(yaml.safe_dump({**(data or {}), "saved_with": "dockitchen 99.0.0"}))
    return f


@pytest.fixture(scope="module")
def app(ws):
    with running(ws.root) as a:
        yield a


@pytest.fixture(autouse=True)
def _env(ws, monkeypatch):
    for k, v in ws.env.items():
        monkeypatch.setenv(k, v)
    from dockitchen import workspace
    workspace._load.cache_clear()


class Recorder:
    """Stands in for the executor's submit (where the app's jobs go on a server): records each job, runs nothing."""

    def __init__(self):
        self.jobs: list[dict] = []

    def __call__(self, req):
        assert req.stop_on == 1, "a job from the app stops at its first stop"
        assert req.backend == "fake" and req.requester.via == "app" and req.requester.account
        self.jobs.append({"tool": req.tool, "doc": req.doc, "calls": req.calls, "files": dict(req.files or {}),
                          "estimate": req.estimate_calls or None})
        return {"job": "j20261213-120000-abcdef", "status": "queued", "doc": req.doc, "position": 1}

    submit = __call__

    @staticmethod
    def busy_answer(doc):
        return None


@pytest.fixture
def started(monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(bridge, "executor", lambda: (rec, "fake"))     # the executor this request would reach, and its backend
    return rec


@pytest.fixture
def cli(monkeypatch):
    """Every synchronous command the app runs, in order (they still run)."""
    seen: list[list[str]] = []
    real = bridge.run_cli

    def spy(argv, files=None, raise_on_error=True):
        seen.append(list(argv))
        return real(argv, files, raise_on_error)
    monkeypatch.setattr(bridge, "run_cli", spy)
    return seen


def _ok(r, status=200):
    assert r.status == status, (r.status, r.text)
    return r.json()


# ---------- one test per row ----------

def test_draft(ws, app, started):
    from dockitchen.engine.batch import DRAFT_BODY
    doc = ws.docs_by_state["brief-only"]
    out = _ok(post(app, f"/api/docs/{doc}/draft"))
    assert out["job"] and out["estimate_calls"] == 1
    (job,) = started.jobs
    assert job["tool"] == "draft" and job["doc"] == doc and job["estimate"] == 1
    assert job["calls"] == [["add", doc, "draft", "--scope=document", "--body-file={file:body.md}"], ["run", doc, "{step}"]]
    assert job["files"] == {"body.md": DRAFT_BODY}


def test_rebuild_edits_and_comments(ws, app, started):
    doc = "commented"
    c = _ok(post(app, f"/api/docs/{doc}/comment.add", {"body": "Say who it is for.", "step": "s001", "target": "p1",
                                                        "quote": "Some words."}))["comment"]
    out = _ok(post(app, f"/api/docs/{doc}/rebuild", {
        "edits": [{"step": "s001", "target": "p1", "text": "First hand edit."},
                  {"step": "s001", "target": "p2", "text": "Second hand edit."}],
        "comments": [c["id"]]}))
    assert out["estimate_calls"] == 1
    (job,) = started.jobs
    assert job["tool"] == "rebuild" and job["estimate"] == 1
    assert job["calls"] == [      # two paragraphs edited: one batch edit step (0.7.1), as the MCP edit_many makes
        ["add", doc, "edit", "--scope=paragraphs", "--after=s001", "--body-file={file:edits-1.yaml}"],
        ["run", doc, "{step}"],
        ["add", doc, "revise", "--scope=document", "--after={step}", "--set", f'comments=["{c["id"]}"]',
         "--body-file={file:comments.md}"],     # the ids kept on the step (0.6.1): Changes in this step names them
        ["run", doc, "{step}"],
        ["comment", "resolve", doc, c["id"]]]          # resolved right after the revise has run
    from dockitchen.engine import edits
    assert [(e["target"], e["text"]) for e in edits.entries(job["files"]["edits-1.yaml"])] == [
        ("p1", "First hand edit."), ("p2", "Second hand edit.")]
    assert '1. On p1 ("Some words."): Say who it is for.' in job["files"]["comments.md"]


def test_rebuild_edits_all_go_on_the_current_draft(ws, app, started):
    """Step 2.6 Task 34: every hand edit goes on the current draft, never after the step it was made on (which
    branched the document without anyone asking). This replaces Step 2.5's rule that edits chain per draft. Since
    0.7.1 two or more go in one batch edit step on it. An edit on a step that never ran is refused, and nothing
    starts."""
    doc = "commented"
    _ok(post(app, f"/api/docs/{doc}/rebuild", {"edits": [
        {"step": "s001", "target": "p1", "text": "a"}, {"step": "s001", "target": "p2", "text": "b"}]}))
    (job,) = started.jobs
    afters = [next(a for a in c if a.startswith("--after=")) for c in job["calls"] if c[:3] == ["add", doc, "edit"]]
    assert afters == ["--after=s001"]
    assert job["estimate"] is None                      # hand edits only: no model call
    r = post(app, f"/api/docs/{doc}/rebuild", {"edits": [{"step": "s002", "target": "p1", "text": "c"}]})
    assert r.status == 409 and r.json()["error"].startswith("s002 is not a step of commented that has run"), r.text
    assert len(started.jobs) == 1


def test_rebuild_one_edit_stays_a_single_edit(ws, app, started):
    """One paragraph edited: the plain single edit step, exactly as before 0.7.1."""
    doc = "commented"
    _ok(post(app, f"/api/docs/{doc}/rebuild", {"edits": [{"step": "s001", "target": "p2", "text": "Only this."}]}))
    (job,) = started.jobs
    assert job["calls"] == [
        ["add", doc, "edit", "--scope=paragraph", "--target=p2", "--after=s001", "--body-file={file:edit-1.md}"],
        ["run", doc, "{step}"]]
    assert job["files"] == {"edit-1.md": "Only this."}


def test_rebuild_of_two_edits_runs_one_batch_step(ws, app):
    """The job really runs: one edit step for both paragraphs, labelled with them, each paragraph as typed. A comment
    choice in the same Rebuild is filed after it."""
    from dockitchen.app.api.new import _phrase
    from dockitchen.engine.steps import list_steps
    from dockitchen.engine.store import latest_document
    doc = "batched"
    _changed_under(ws, doc, "p2")
    out = _ok(post(app, f"/api/docs/{doc}/rebuild", {"edits": [
        {"step": "s001", "target": "p1", "text": "First, by hand."},
        {"step": "s001", "target": "p2", "text": "Second, made a comment.", "on_conflict": "comment"}]}))
    deadline = time.time() + 120
    while jobs.status(out["job"], ws.root)["status"] in ("running", "queued") and time.time() < deadline:
        time.sleep(0.3)
    st = jobs.status(out["job"], ws.root)
    assert st["status"] == "done" and len(st["added_steps"]) == 1, st
    (sid,) = st["added_steps"]
    step = next(s for s in list_steps(doc) if s.id == sid)
    assert (step.scope, step.target) == ("paragraph", "p1")              # one paragraph applied: a single edit
    assert latest_document(doc, sid).get("p1").text == "First, by hand."
    (c,) = _ok(post(app, f"/api/docs/{doc}/comment.list"))["comments"]
    assert c["target"] == "p2" and "Second, made a comment." in c["body"]
    _ok(post(app, f"/api/docs/{doc}/comment.resolve", {"id": c["id"]}))
    out = _ok(post(app, f"/api/docs/{doc}/rebuild", {"edits": [
        {"step": sid, "target": "p1", "text": "Uno."}, {"step": sid, "target": "p2", "text": "Dos."}]}))
    deadline = time.time() + 120
    while jobs.status(out["job"], ws.root)["status"] in ("running", "queued") and time.time() < deadline:
        time.sleep(0.3)
    st = jobs.status(out["job"], ws.root)
    assert st["status"] == "done" and len(st["added_steps"]) == 1, st
    (sid,) = st["added_steps"]
    step = next(s for s in list_steps(doc) if s.id == sid)
    assert (step.scope, step.target) == ("paragraphs", "p1,p2")
    d = latest_document(doc, sid)
    assert (d.get("p1").text, d.get("p2").text) == ("Uno.", "Dos.")
    assert _phrase(step) == "Edited p1, p2 by hand"


def test_rebuild_edit_groups():
    """How a Rebuild's edits become steps: batches of at most edits.MAX, a target that cannot be in a batch (or a
    paragraph named twice) on its own or in the next batch, a group of one a plain single edit."""
    from dockitchen.app.api.actions import _edit_groups
    from dockitchen.engine import edits
    many = [(f"p{i}", "x") for i in range(1, 121)]
    assert [len(g) for g in _edit_groups(many)] == [edits.MAX, edits.MAX, 20]
    assert _edit_groups([("p1", "a")]) == [[("p1", "a")]]
    assert _edit_groups([("p1", "a"), ("first-paragraph", "b"), ("p2", "c"), ("p3", "d")]) == [
        [("p1", "a")], [("first-paragraph", "b")], [("p2", "c"), ("p3", "d")]]
    assert _edit_groups([("p1", "a"), ("p2", "b"), ("p1", "c")]) == [[("p1", "a"), ("p2", "b")], [("p1", "c")]]
    assert _edit_groups([("img:x", "a"), ("img:x.caption", "b")]) == [[("img:x", "a")], [("img:x.caption", "b")]]


def _changed_under(ws, doc: str, target: str = "p1") -> None:
    """Someone else's edit of `target` after s001, so an edit based on s001 meets it."""
    step = _js(ws, "add", doc, "edit", "--scope", "paragraph", "--target", target, "--body", "Theirs.")["step"]
    _js(ws, "run", doc, step)


def test_rebuild_files_a_comment_choice_from_the_job_after_the_edit(ws, app, started, cli):
    """An edit made a comment (on_conflict: comment) is filed by the job, after the edit step has run: a Rebuild that
    does not start, or whose edit fails, files none, so sending it again cannot file it twice (as edit_many)."""
    doc = "clashing"
    _changed_under(ws, doc)
    out = _ok(post(app, f"/api/docs/{doc}/rebuild", {"edits": [
        {"step": "s001", "target": "p1", "text": "Mine.", "on_conflict": "comment"},
        {"step": "s001", "target": "p2", "text": "Mine too."}]}))
    assert out["comments"] == [{"paragraph": "p1", "target": "p1"}]
    assert not any(argv[:2] == ["comment", "add"] for argv in cli)          # nothing filed while planning
    assert _ok(post(app, f"/api/docs/{doc}/comment.list"))["comments"] == []
    (job,) = started.jobs
    head = job["calls"][0][5]
    assert head.startswith("--after=") and head != "--after=s001"
    assert job["calls"] == [
        ["add", doc, "edit", "--scope=paragraph", "--target=p2", head, "--body-file={file:edit-1.md}"],
        ["run", doc, "{step}"],
        ["comment", "add", doc, "--body-file={file:comment-1.md}", "--target=p1"]]
    assert "Mine." in job["files"]["comment-1.md"] and "Mine." not in json.dumps(job["calls"])


def test_rebuild_comment_choice_before_a_revise_keeps_the_revise_on_the_draft(ws, app, started):
    """Edits that all became comments, with open comments to apply: the comments are filed as the job's first calls,
    and the revise goes on the current draft (no {step} from a call before)."""
    doc = "clashing3"
    _changed_under(ws, doc)
    c = _ok(post(app, f"/api/docs/{doc}/comment.add", {"body": "Tighter.", "step": "s001"}))["comment"]
    _ok(post(app, f"/api/docs/{doc}/rebuild", {"comments": [c["id"]], "edits": [
        {"step": "s001", "target": "p1", "text": "Mine.", "on_conflict": "comment"}]}))
    (job,) = started.jobs
    assert [x[:3] for x in job["calls"]] == [["comment", "add", doc], ["add", doc, "revise"], ["run", doc, "{step}"],
                                             ["comment", "resolve", doc]]
    assert not any(a.startswith("--after=") for a in job["calls"][1])
    _ok(post(app, f"/api/docs/{doc}/comment.resolve", {"id": c["id"]}))


def test_rebuild_with_only_comment_choices_files_them_at_once(ws, app, started):
    """Nothing to run (every edit taken or made a comment): the comments are filed at once, no job, their ids answered
    as before."""
    doc = "clashing2"
    _changed_under(ws, doc)
    out = _ok(post(app, f"/api/docs/{doc}/rebuild", {"edits": [
        {"step": "s001", "target": "p1", "text": "Mine.", "on_conflict": "comment"}]}))
    assert out["job"] is None and not started.jobs
    (cid,) = out["comments"]
    (c,) = _ok(post(app, f"/api/docs/{doc}/comment.list"))["comments"]
    assert c["id"] == cid and c["target"] == "p1" and "Mine." in c["body"]


def test_rebuild_with_comments_and_picks_order(ws, app, started):
    doc, review = ws.docs_by_state["waiting-picks"], ws.review_step
    c = _ok(post(app, f"/api/docs/{doc}/comment.add", {"body": "Tighter.", "step": "s001"}))["comment"]
    _ok(post(app, f"/api/docs/{doc}/rebuild", {"comments": [c["id"]], "picks": {"review": review, "points": ["editor 1"]}}))
    (job,) = started.jobs
    assert [x[:3] for x in job["calls"]] == [["add", doc, "revise"], ["run", doc, "{step}"], ["comment", "resolve", doc],
                                             ["add", doc, "apply-review"], ["run", doc, "{step}"]]
    assert "--after={step}" in job["calls"][3] and job["estimate"] == 2
    _ok(post(app, f"/api/docs/{doc}/comment.resolve", {"id": c["id"]}))


def test_picks_on_an_applied_review_rerun_its_apply_from_the_review(ws, app, started):
    """D1c (2026-12-22, "allow adding points after the automatic apply"): while the review's apply step is the current
    version, the person's list makes a new apply-review after the review (beside the applied one), never on top of the
    applied draft: the same input and exactly their list, kept on the step as `picks`."""
    review = ws.applied_review
    _ok(post(app, "/api/docs/applied/rebuild", {"picks": {"review": review, "points": ["editor 1"]}}))
    (job,) = started.jobs
    assert job["calls"] == [["add", "applied", "apply-review", f"--from-review={review}", f"--after={review}", "--set",
                             'picks=["editor 1"]', "--body-file={file:points.md}"], ["run", "applied", "{step}"]]
    assert job["files"] == {"points.md": "Cut the intro.\n"} and job["estimate"] == 1


def test_a_person_picks_a_web_reviewers_point(ws, app, started):
    """A reviewer that read the web (`web: true`): its points are never applied on their own, but a person who
    switches one on gets it applied, as any other point (Chris, 2026-12-22)."""
    review = ws.applied_review
    web = next((ws.docs / "applied" / "build" / review / "runs").iterdir()) / "reviews" / "web.txt"
    web.write_text("editor\n")
    try:
        _ok(post(app, "/api/docs/applied/rebuild", {"picks": {"review": review, "points": ["editor 1"]}}))
    finally:
        web.unlink()
    (job,) = started.jobs
    assert job["files"] == {"points.md": "Cut the intro.\n"} and job["calls"][0][2] == "apply-review"


def test_picks_after_an_apply_run_from_the_review_and_become_the_current_version(ws, app):
    """The job really runs: the new apply-review goes after the review (its input is the review's draft, as the
    applied one's was), carries the person's list, and is the document's version; the applied one stays in the
    history."""
    from dockitchen.engine import heads
    from dockitchen.engine.steps import list_steps
    review, auto = ws.reapplied_review, ws.reapplied_auto
    ws.responses.write_text(json.dumps(["<text># reapplied\n\nThe intro, cut, for engineers.\n</text>"]))
    out = _ok(post(app, "/api/docs/reapplied/rebuild", {"picks": {"review": review,
                                                                  "points": ["editor 1", "editor 2"]}}))
    deadline = time.time() + 120
    while jobs.status(out["job"], ws.root)["status"] in ("running", "queued") and time.time() < deadline:
        time.sleep(0.3)
    st = jobs.status(out["job"], ws.root)
    assert st["status"] == "done" and st["code"] == 0, st
    with bridge.reads():
        steps = {s.id: s for s in list_steps("reapplied")}
        main = heads.main(ws.docs / "reapplied")
    new = steps[main]
    assert main != auto and auto in steps
    assert new.action == "apply-review" and new.after == review and new.from_review == review
    assert new.extra.get("picks") == ["editor 1", "editor 2"] and "Name the reader." in new.body
    from dockitchen.engine import store
    with bridge.reads():
        parents = [yaml.safe_load((store.latest_run("reapplied", s) / "inputs.yaml").read_text())["parent"]
                   for s in (auto, main)]
    assert parents[0] == parents[1]         # the same input as the applied one: the review's draft, never the applied
    from dockitchen import flow_canvas
    with bridge.reads():
        data = flow_canvas.build("reapplied")
    meta = next(n for n in data["nodes"] if n["id"] == f"{review}-pick")
    assert meta["apply_step"] == main and {p["key"]: p["applied"] for p in meta["points"]} == {"editor:1": True,
                                                                                               "editor:2": True}
    row = next(r for r in data["timeline"] if r["step"] == main)
    assert row["text"].startswith("Applied ") and "picks: editor 1, editor 2." in row["text"], row
    from dockitchen.app.api.actions import _applied
    assert _applied("reapplied", review) == (True, True)     # the person's own apply is current: it can change again


def test_picks_after_an_apply_with_comments_put_the_revise_on_the_new_apply(ws, app, started):
    review = ws.applied_review
    c = _ok(post(app, "/api/docs/applied/comment.add", {"body": "Tighter.", "step": "s001"}))["comment"]
    _ok(post(app, "/api/docs/applied/rebuild", {"comments": [c["id"]],
                                                "picks": {"review": review, "points": ["editor 1"]}}))
    (job,) = started.jobs
    assert [x[:3] for x in job["calls"]] == [["add", "applied", "apply-review"], ["run", "applied", "{step}"],
                                             ["add", "applied", "revise"], ["run", "applied", "{step}"],
                                             ["comment", "resolve", "applied"]]
    assert f"--after={review}" in job["calls"][0] and "--after={step}" in job["calls"][2] and job["estimate"] == 2
    _ok(post(app, "/api/docs/applied/comment.resolve", {"id": c["id"]}))


def test_picks_after_an_apply_refuse_hand_edits_in_the_same_rebuild(ws, app, started):
    r = post(app, "/api/docs/applied/rebuild", {"edits": [{"step": "s001", "target": "p1", "text": "a"}],
                                                "picks": {"review": ws.applied_review, "points": ["editor 1"]}})
    assert r.status == 409 and r.json()["error"].startswith("Switched points rebuild the draft from the review"), r.text
    assert not started.jobs


def test_picks_on_an_applied_review_the_draft_moved_on_from_refused(ws, app, started):
    """Steps built on the applied draft: rerunning its apply would drop them, so the picks are refused."""
    r = post(app, "/api/docs/moved/rebuild", {"picks": {"review": ws.moved_review, "points": ["editor 1"]}})
    assert r.status == 409 and r.json()["error"].startswith("The draft has changed since this review's points were "
                                                            "applied"), r.text
    assert not started.jobs


def test_rebuild_stops_at_a_stop(ws, app):
    """A revise that stops (the fake backend has no answer) ends the job: its comment stays open, code 1."""
    doc = "stopper"
    ws.responses.write_text("[]")
    c = _ok(post(app, f"/api/docs/{doc}/comment.add", {"body": "Shorter.", "step": "s001"}))["comment"]
    out = _ok(post(app, f"/api/docs/{doc}/rebuild", {"comments": [c["id"]]}))
    deadline = time.time() + 120
    while jobs.status(out["job"], ws.root)["status"] in ("running", "queued") and time.time() < deadline:
        time.sleep(0.3)
    st = jobs.status(out["job"], ws.root)
    assert st["status"] == "done" and st["code"] == 1, st
    listed = {x["id"]: x for x in _ok(post(app, f"/api/docs/{doc}/comment.list"))["comments"]}
    assert listed[c["id"]]["status"] == "open"


def test_rebuild_picks(ws, app, started):
    doc, review = ws.docs_by_state["waiting-picks"], ws.review_step
    _ok(post(app, f"/api/docs/{doc}/rebuild", {"edits": [], "comments": [],
                                               "picks": {"review": review, "points": ["editor 1"]}}))
    (job,) = started.jobs
    assert job["calls"] == [["add", doc, "apply-review", f"--from-review={review}", "--set", 'picks=["editor 1"]',
                             "--body-file={file:points.md}"], ["run", doc, "{step}"]]
    assert job["files"] == {"points.md": "Cut the intro.\n"} and job["estimate"] == 1
    r = post(app, f"/api/docs/{doc}/rebuild", {"picks": {"review": review, "points": ["editor 9"]}})
    assert r.status == 400 and "no point editor 9" in r.json()["error"]
    r = post(app, f"/api/docs/{doc}/rebuild", {"edits": [], "comments": []})
    assert r.status == 400 and "Nothing to rebuild" in r.json()["error"]


def test_review(ws, app, started):
    from dockitchen.engine.cli import review_panel
    doc = ws.docs_by_state["draft-ready"]
    out = _ok(post(app, f"/api/docs/{doc}/review", {"step": "s001"}))
    (job,) = started.jobs
    assert job["tool"] == "review"
    assert job["calls"] == [["add", doc, "review", "--scope=document", "--after=s001"], ["run", doc, "{step}"]]
    assert job["estimate"] == out["estimate_calls"] == len(review_panel(doc)) + 2       # + the meta-review and apply


def test_review_with_meta_auto_off_stops_at_the_meta_reviewers_picks(ws, app, started):
    """auto_meta false: the run applies nothing; the meta-reviewer picks the points, so the person has switches set to
    change before Rebuild (the review would otherwise stop at "Rebuild (0 picks)")."""
    from dockitchen.engine.cli import review_panel
    doc = "handpicked"
    out = _ok(post(app, f"/api/docs/{doc}/review", {"step": "s001"}))
    (job,) = started.jobs
    assert job["calls"] == [["add", doc, "review", "--scope=document", "--after=s001"], ["run", doc, "{step}"],
                            ["meta-review", doc, "{step}"]]
    assert job["estimate"] == out["estimate_calls"] == len(review_panel(doc)) + 1        # + the meta-review


def test_branch_plan_then_job(ws, app, started):
    doc = ws.docs_by_state["draft-ready"]
    body = {"step": "s001", "versions": [{"name": "short", "label": "Short cut", "instruction": "Shorter: cut it to half."},
                                         {"name": "warm", "instruction": "Warmer, with a story."}],
            "then": "none", "yes": False}
    plan = _ok(post(app, f"/api/docs/{doc}/branch", body))
    assert isinstance(plan["ceiling"], int) and plan["ceiling"] >= 2 and "job" not in plan and not started.jobs
    out = _ok(post(app, f"/api/docs/{doc}/branch", {**body, "yes": True}))
    (job,) = started.jobs
    assert job["tool"] == "branch" and job["estimate"] == out["estimate_calls"] == plan["ceiling"]
    assert job["calls"] == [["branch", doc, "s001", "--versions-file={file:versions.yaml}", "--then=none", "--yes"]]
    assert yaml.safe_load(job["files"]["versions.yaml"]) == {
        "short": {"instruction": "Shorter: cut it to half.", "label": "Short cut"}, "warm": "Warmer, with a story."}
    assert any("version short: Short cut" in line for line in plan["lines"]), plan["lines"]


def test_versions_file_forms(ws, tmp_path):
    """`--versions-file` takes name -> instruction, or name -> {instruction, label}: a plain string gives the same plan
    either way, and a label shows in it."""
    import json_cases as jc
    doc = ws.docs_by_state["draft-ready"]

    def plan(data):
        f = tmp_path / f"v{len(list(tmp_path.iterdir()))}.yaml"
        f.write_text(yaml.safe_dump(data))
        code, out, err = jc.run_json(["branch", doc, "s001", f"--versions-file={f}", "--then=none", "--json"], ws.env, ws.root)
        assert code == 0, (out, err)
        return json.loads(out)["lines"]
    plain = plan({"a": "Shorter.", "b": "Longer."})
    assert plain == plan({"a": {"instruction": "Shorter."}, "b": {"instruction": "Longer."}})
    labelled = plan({"a": {"instruction": "Shorter.", "label": "The short one"}, "b": "Longer."})
    assert any(line.startswith("version a: The short one;") for line in labelled), labelled
    (tmp_path / "bad.yaml").write_text(yaml.safe_dump({"a": {"label": "no instruction"}}))
    code, out, _ = jc.run_json(["branch", doc, "s001", f"--versions-file={tmp_path / 'bad.yaml'}", "--json"], ws.env, ws.root)
    assert code == 2 and "{instruction, label}" in json.loads(out)["error"]


def test_loop_plan_then_job(ws, app, started, monkeypatch):
    doc = ws.docs_by_state["draft-ready"]
    body = {"step": "s001", "until": "no_high_points", "max_rounds": 2, "panel": ["editor"], "yes": False}
    plan = _ok(post(app, f"/api/docs/{doc}/loop", body))
    assert isinstance(plan["ceiling"], int) and plan["ceiling"] > 0 and not started.jobs
    _ok(post(app, f"/api/docs/{doc}/loop", {**body, "yes": True}))
    (job,) = started.jobs
    assert job["tool"] == "loop" and job["estimate"] == plan["ceiling"]
    assert job["calls"] == [["loop", doc, "s001", "--until=no_high_points", "--max-rounds=2", "--panel=editor", "--yes"]]
    # the canvas's target text ("ai_score < 0.3") is an identifier once its spaces go (the plan needs a Sapling key)
    monkeypatch.setenv("SAPLING_API_KEY", "canary-not-a-key")
    _ok(post(app, f"/api/docs/{doc}/loop", {**body, "until": "ai_score < 0.3", "yes": True}))
    assert started.jobs[1]["calls"][0][3] == "--until=ai_score<0.3"


def test_prune_previews_first(ws, app, cli):
    out = _ok(post(app, "/api/docs/prunable/prune", {"step": "s001"}))          # no yes: the preview only
    assert cli == [["prune", "prunable", "s001"]] and out["deleted"] is False
    cli.clear()
    out = _ok(post(app, "/api/docs/prunable/prune", {"step": "s001", "yes": True}))
    assert cli == [["prune", "prunable", "s001"], ["prune", "prunable", "s001", "--yes"]]
    assert any("would delete" in line for line in out["preview"]) and out["deleted"] is True
    from dockitchen.engine.steps import list_steps
    assert [s.id for s in list_steps("prunable")] == []


def test_pick_checks_out_the_version(ws, app):
    doc = ws.docs_by_state["two-versions"]
    for name in ("b", "a"):
        out = _ok(post(app, f"/api/docs/{doc}/pick", {"version": name}))
        assert out["version"] == name
        from .http import get
        st = _ok(get(app, f"/api/docs/{doc}"))
        assert [v["name"] for v in st["versions"] if v["picked"]] == [name]


def test_comment_add_reply_resolve_list(ws, app):
    doc = ws.docs_by_state["draft-ready"]
    c = _ok(post(app, f"/api/docs/{doc}/comment.add", {"body": "Shorter, please.\nMuch shorter.", "step": "s001"}))["comment"]
    assert c["body"].startswith("Shorter, please.") and c["step"] == "s001"
    r = _ok(post(app, f"/api/docs/{doc}/comment.reply", {"id": c["id"], "body": "Done in s002."}))["comment"]
    assert r["thread_parent"] == c["id"]
    _ok(post(app, f"/api/docs/{doc}/comment.resolve", {"id": c["id"]}))
    listed = {x["id"]: x for x in _ok(post(app, f"/api/docs/{doc}/comment.list"))["comments"]}
    assert listed[c["id"]]["status"] == "resolved" and listed[r["id"]]["thread_parent"] == c["id"]


def test_comment_reopen_try_again(ws, app, started, cli):
    """0.6.2 D: "Try again…" opens a resolved comment again with the hint (in a file, never in argv); the next rebuild
    sends the comment with its hint."""
    doc = ws.docs_by_state["draft-ready"]
    c = _ok(post(app, f"/api/docs/{doc}/comment.add", {"body": "Name the reader.", "step": "s001", "target": "p1"}))["comment"]
    r = post(app, f"/api/docs/{doc}/comment.reopen", {"id": c["id"], "hint": "Developers."})
    assert r.status in (400, 409) and "is open" in r.json()["error"], r.text
    _ok(post(app, f"/api/docs/{doc}/comment.resolve", {"id": c["id"]}))
    assert post(app, f"/api/docs/{doc}/comment.reopen", {"id": c["id"], "hint": "  "}).status == 400
    hint = "Developers --yes {step}, not managers."
    got = _ok(post(app, f"/api/docs/{doc}/comment.reopen", {"id": c["id"], "hint": hint}))["comment"]
    assert got["status"] == "open" and got["hint"] == hint and got["reopened_by"]
    assert ["comment", "reopen", doc, c["id"], "--hint-file={file:hint.md}"] in cli
    assert not any(hint in " ".join(argv) for argv in cli)
    _ok(post(app, f"/api/docs/{doc}/rebuild", {"comments": [c["id"]]}))
    (job,) = started.jobs
    assert "1. On p1: Name the reader.\n   This was tried before and was not right. This time: " + hint in \
        job["files"]["comments.md"]
    _ok(post(app, f"/api/docs/{doc}/comment.resolve", {"id": c["id"]}))


def test_claim_claims_unclaim(ws, app):
    doc = ws.docs_by_state["draft-ready"]
    _ok(post(app, f"/api/docs/{doc}/claim", {"hours": 2}))
    (row,) = _ok(post(app, f"/api/docs/{doc}/claims"))["claims"]
    assert row["doc"] == doc and row["who"] and not row["expired"]
    assert _ok(post(app, f"/api/docs/{ws.docs_by_state['published']}/claims"))["claims"] == []
    _ok(post(app, f"/api/docs/{doc}/unclaim"))
    assert _ok(post(app, f"/api/docs/{doc}/claims"))["claims"] == []


# ---------- revert (0.6.1) ----------

def test_revert_route(ws, app):
    """Revert paragraph / Revert whole step: one revert step at once, no job; only on the current version."""
    doc = "reverting"
    step = _js(ws, "add", doc, "edit", "--scope", "paragraph", "--target", "p1", "--body", "Other words.")["step"]
    _js(ws, "run", doc, step)
    for body in ({"step": step}, {"step": step, "all": True, "paragraphs": ["p1"]}, {"step": step, "all": "yes"},
                 {"step": step, "paragraphs": ["--all"]}, {"step": "--all", "all": True}):
        assert post(app, f"/api/docs/{doc}/revert", body).status == 400, body
    assert post(app, f"/api/docs/{doc}/revert", {"step": "s001", "all": True}).status == 409   # not the current one
    assert post(app, f"/api/docs/{doc}/revert", {"step": step, "all": True, "version": "s001"}).status == 409
    out = _ok(post(app, f"/api/docs/{doc}/revert", {"step": step, "paragraphs": ["p1"], "version": step}))
    assert out["reverts"] == step and out["reverted"] == ["p1"] and out["step"] != step
    assert post(app, f"/api/docs/{doc}/revert", {"step": step, "all": True}).status == 409     # read only now
    undo = _ok(post(app, f"/api/docs/{doc}/revert", {"step": out["step"], "all": True}))
    assert undo["reverts"] == out["step"]
    assert post(app, f"/api/docs/{doc}/revert", {"step": undo["step"], "paragraphs": ["p1"],
                                                 "expect": "p1"}).status == 400
    # the page showed other paragraphs than the revert would take back now: look again
    r = post(app, f"/api/docs/{doc}/revert", {"step": undo["step"], "paragraphs": ["p1"], "expect": ["p1", "p2"]})
    assert r.status == 409 and "look again" in r.json()["error"]


# ---------- paid attribution's Retry (0.6.2) ----------

def test_attribution_retry_route(ws, app, started, monkeypatch):
    """Retry the matching: a job on no document (never busy), one model call; 409 while it is off."""
    from dockitchen import attribution
    doc = "applied"
    apply_step = _js(ws, "status", doc)["current"]
    r = post(app, f"/api/docs/{doc}/attribution", {"step": apply_step})
    assert r.status == 409 and "off" in r.json()["error"]
    assert post(app, f"/api/docs/{doc}/attribution", {"step": "--all"}).status == 400
    monkeypatch.setattr(attribution, "enabled", lambda: True)
    assert post(app, f"/api/docs/{doc}/attribution", {"step": "s001"}).status == 409      # a draft: nothing to match
    out = _ok(post(app, f"/api/docs/{doc}/attribution", {"step": apply_step}))
    assert out["doc"] == doc and out["job"]
    assert started.jobs[-1] == {"tool": "attribute", "doc": None, "calls": [["attribute", doc, apply_step]],
                                "files": {}, "estimate": 1}
    # a matching job already queued or running for the step: no second paid run
    d = jobs.ensure_dir(ws.root) / "j20261224-120000-0a0b0c"
    d.mkdir()
    (d / "job.json").write_text(json.dumps({"id": d.name, "tool": "attribute", "doc": None, "status": "queued",
                                            "calls": [["attribute", doc, apply_step, "--after-job"]]}))
    try:
        n = len(started.jobs)
        r = post(app, f"/api/docs/{doc}/attribution", {"step": apply_step})
        assert r.status == 409 and d.name in r.json()["error"] and len(started.jobs) == n
    finally:
        import shutil
        shutil.rmtree(d)


# ---------- refusals ----------

def test_second_job_refused_409(ws, app):
    """Review Focus 2: a job is running on the document; a second one is refused, naming the first."""
    doc = ws.docs_by_state["draft-ready"]
    d = jobs.ensure_dir(ws.root) / "j20261213-090000-0a0b0c"
    (d / "files").mkdir(parents=True)
    (d / "log.txt").write_text("")
    (d / "job.json").write_text(json.dumps({"id": d.name, "tool": "review", "doc": doc, "calls": [["status", doc]],
                                            "status": "running", "pid": None, "workspace": str(ws.root),
                                            "started_at": jobs._now(), "estimate_calls": 2}))
    try:
        r = post(app, f"/api/docs/{doc}/review", {"step": "s001"})
        assert r.status == 409 and r.json() == {"error": f"job {d.name} is still running on {doc}", "job": d.name}
        r = post(app, f"/api/docs/{doc}/rebuild", {"edits": [{"step": "s001", "target": "p1", "text": "x"}]})
        assert r.status == 409 and r.json()["job"] == d.name
        for path, body in (("prune", {"step": "s001", "yes": True}), ("prune", {"step": "s001"}),
                           ("pick", {"version": "s001"}),        # a prune or a pick would change the steps under it
                           ("revert", {"step": "s001", "all": True})):     # 0.6.1: D1a's busy gating, a revert too
            r = post(app, f"/api/docs/{doc}/{path}", body)
            assert r.status == 409 and r.json() == {"error": f"job {d.name} is still running on {doc}", "job": d.name}
    finally:
        import shutil
        shutil.rmtree(d)


@pytest.mark.parametrize("path,body", [
    ("review", {"step": "--yes"}),
    ("review", {"step": "s1; rm -rf /"}),
    ("prune", {"step": "--yes"}),
    ("pick", {"version": "--force"}),
    ("pick", {"version": "a b"}),
    ("comment.reply", {"id": "--all", "body": "x"}),
    ("comment.resolve", {"id": "c1; rm"}),
    ("comment.reopen", {"id": "--all", "hint": "x"}),
    ("comment.add", {"body": "x", "step": "--yes"}),
    ("comment.add", {"body": "x", "target": "-p1"}),
    ("rebuild", {"edits": [{"step": "s001", "target": "--yes", "text": "x"}]}),
    ("rebuild", {"comments": ["--all"]}),
    ("rebuild", {"picks": {"review": "--yes", "points": ["editor 1"]}}),
    ("branch", {"step": "s001", "versions": [{"name": "--yes", "instruction": "x"}], "yes": True}),
    ("branch", {"step": "s001", "versions": [{"name": "a", "instruction": "x", "voice": "--yes"}], "yes": True}),
    ("loop", {"step": "s001", "until": "--yes", "yes": True}),
    ("loop", {"step": "s001", "until": "no_high_points", "panel": ["-x"], "yes": True}),
    ("claim", {"hours": "--yes"}),
])
def test_flag_like_ids_refused(ws, app, started, cli, path, body):
    r = post(app, f"/api/docs/{ws.docs_by_state['draft-ready']}/{path}", body)
    assert r.status == 400, (r.status, r.text)
    assert not started.jobs and not cli


def test_unknown_document_and_read_only(ws, app, started, cli):
    assert post(app, "/api/docs/nope/draft").status == 404
    r = post(app, "/api/docs/newer/review", {"step": "s001"})
    assert r.status == 409 and "Upgrade to edit" in r.json()["error"]
    assert post(app, "/api/docs/newer/comment.add", {"body": "x"}).status == 409
    assert not started.jobs
    assert post(app, "/api/docs/newer/comment.list").status == 200      # reading still works
    assert post(app, "/api/docs/newer/claims").status == 200


def test_text_never_in_argv(ws, app):
    """job.json's calls hold identifiers and {file:...} only: the comment and the edit text are in the job's files."""
    doc = "textdoc"
    c = _ok(post(app, f"/api/docs/{doc}/comment.add", {"body": "COMMENT-TEXT-7a1 with ; and $(x)", "step": "s001"}))
    out = _ok(post(app, f"/api/docs/{doc}/rebuild", {
        "edits": [{"step": "s001", "target": "p1", "text": "EDIT-TEXT-9f2 --yes {step}"}],
        "comments": [c["comment"]["id"]]}))
    d = jobs.ensure_dir(ws.root) / out["job"]
    job = json.loads((d / "job.json").read_text())
    argv = json.dumps(job["calls"])
    assert "COMMENT-TEXT-7a1" not in argv and "EDIT-TEXT-9f2" not in argv
    files = {p.name: p.read_text() for p in (d / "files").iterdir()}
    assert "EDIT-TEXT-9f2 --yes {step}" == files["edit-1.md"] and "COMMENT-TEXT-7a1" in files["comments.md"]
    deadline = time.time() + 120
    while jobs.status(out["job"], ws.root)["status"] in ("running", "queued") and time.time() < deadline:
        time.sleep(0.3)
    st = jobs.status(out["job"], ws.root)
    assert st["status"] == "done" and len(st["added_steps"]) == 2, st      # the edit step, then the revise
    assert os.environ.get("WRITER_BACKEND") == "fake"
