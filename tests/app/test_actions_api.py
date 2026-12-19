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
    for doc in ("prunable", "textdoc", "commented", "stopper", "handpicked"):
        _drafted(f, doc)
    _drafted(f, "applied")                       # a review whose points an apply-review step already applied
    review = _js(f, "add", "applied", "review", "--reviewers", "editor")["step"]
    _answers(f, "<text>1. [high] Cut the intro.</text>")
    _js(f, "run", "applied", review, "--no-meta")
    _js(f, "add", "applied", "apply-review", f"--from-review={review}", "--body", "Cut the intro.")
    f.applied_review = review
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
    assert job["calls"] == [
        ["add", doc, "edit", "--scope=paragraph", "--target=p1", "--after=s001", "--body-file={file:edit-1.md}"],
        ["run", doc, "{step}"],
        ["add", doc, "edit", "--scope=paragraph", "--target=p2", "--after={step}", "--body-file={file:edit-2.md}"],
        ["run", doc, "{step}"],
        ["add", doc, "revise", "--scope=document", "--after={step}", "--body-file={file:comments.md}"],
        ["run", doc, "{step}"],
        ["comment", "resolve", doc, c["id"]]]          # resolved right after the revise has run
    assert job["files"]["edit-1.md"] == "First hand edit." and job["files"]["edit-2.md"] == "Second hand edit."
    assert '1. On p1 ("Some words."): Say who it is for.' in job["files"]["comments.md"]


def test_rebuild_edits_on_two_drafts(ws, app, started):
    """Edits chain only on the same draft: an edit on another draft goes after that draft."""
    doc = "commented"
    _ok(post(app, f"/api/docs/{doc}/rebuild", {"edits": [
        {"step": "s001", "target": "p1", "text": "a"}, {"step": "s001", "target": "p2", "text": "b"},
        {"step": "s002", "target": "p1", "text": "c"}, {"step": "s002", "target": "p2", "text": "d"}]}))
    (job,) = started.jobs
    afters = [next(a for a in c if a.startswith("--after=")) for c in job["calls"] if c[:3] == ["add", doc, "edit"]]
    assert afters == ["--after=s001", "--after={step}", "--after=s002", "--after={step}"]
    assert job["estimate"] is None                      # hand edits only: no model call


def test_rebuild_interleaved_edits_chain_per_draft(ws, app, started):
    """Edits A, B, A: the second A edit chains onto the first A edit (the edits run grouped by draft)."""
    doc = "commented"
    _ok(post(app, f"/api/docs/{doc}/rebuild", {"edits": [
        {"step": "s001", "target": "p1", "text": "a1"}, {"step": "s002", "target": "p1", "text": "b1"},
        {"step": "s001", "target": "p2", "text": "a2"}]}))
    (job,) = started.jobs
    adds = [c for c in job["calls"] if c[:3] == ["add", doc, "edit"]]
    afters = [next(a for a in c if a.startswith("--after=")) for c in adds]
    texts = [job["files"][next(a for a in c if a.startswith("--body-file="))[len("--body-file={file:"):-1]]
             for c in adds]
    assert list(zip(afters, texts)) == [("--after=s001", "a1"), ("--after={step}", "a2"), ("--after=s002", "b1")]


def test_rebuild_with_comments_and_picks_order(ws, app, started):
    doc, review = ws.docs_by_state["waiting-picks"], ws.review_step
    c = _ok(post(app, f"/api/docs/{doc}/comment.add", {"body": "Tighter.", "step": "s001"}))["comment"]
    _ok(post(app, f"/api/docs/{doc}/rebuild", {"comments": [c["id"]], "picks": {"review": review, "points": ["editor 1"]}}))
    (job,) = started.jobs
    assert [x[:3] for x in job["calls"]] == [["add", doc, "revise"], ["run", doc, "{step}"], ["comment", "resolve", doc],
                                             ["add", doc, "apply-review"], ["run", doc, "{step}"]]
    assert "--after={step}" in job["calls"][3] and job["estimate"] == 2
    _ok(post(app, f"/api/docs/{doc}/comment.resolve", {"id": c["id"]}))


def test_picks_on_applied_review_refused(ws, app, started):
    """No CLI command rewrites an apply step's list: picks on an applied review are refused, never a second apply."""
    r = post(app, "/api/docs/applied/rebuild", {"picks": {"review": ws.applied_review, "points": ["editor 1"]}})
    assert r.status == 409 and r.json()["error"] == "This review's picks are already applied; ask Claude to change them."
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
    assert job["calls"] == [["add", doc, "apply-review", f"--from-review={review}", "--body-file={file:points.md}"],
                            ["run", doc, "{step}"]]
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


def test_claim_claims_unclaim(ws, app):
    doc = ws.docs_by_state["draft-ready"]
    _ok(post(app, f"/api/docs/{doc}/claim", {"hours": 2}))
    (row,) = _ok(post(app, f"/api/docs/{doc}/claims"))["claims"]
    assert row["doc"] == doc and row["who"] and not row["expired"]
    assert _ok(post(app, f"/api/docs/{ws.docs_by_state['published']}/claims"))["claims"] == []
    _ok(post(app, f"/api/docs/{doc}/unclaim"))
    assert _ok(post(app, f"/api/docs/{doc}/claims"))["claims"] == []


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
                           ("pick", {"version": "s001"})):        # a prune or a pick would change the steps under it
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
