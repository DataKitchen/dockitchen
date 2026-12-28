"""Paid attribution (0.6.2): one model call after a writing step matches each change to the review point or comment
that asked for it, or flags "No point or comment asked for this". Off by default per workspace; counted in replay,
loop and branch plans; runs after the step commits (a job's worker: after the job lets go of the document); kept per
run with matching / failed / off states."""
import json
import pytest
import yaml

from dockitchen import attribution, changes, flow_canvas, jobs, workspace
from dockitchen.backends.fake import FakeBackend
from dockitchen.engine.cli import main as cli_main
from dockitchen.engine.replay import plan_replay
from dockitchen.engine.runner import run_step
from dockitchen.engine.steps import Step, new_step_path, save_step, set_current
from dockitchen.engine.store import latest_run

pytestmark = pytest.mark.usefixtures("engine_env")

DOC = "demo"
FIRST = "<text># Title\n\nOne fish.\n\nTwo fish.\n\nRed fish.\n\nBlue fish.</text>"
# ids: t, p1, p2, p3, p4
REVIEW = "<text>1. [high] Say what a failure prints.\n2. [low] Name the reader.\n3. [low] Cut the colour.</text>"
# the meta-reviewer's two lines: no free cause, so the matching call has work
META_BODY = "1. [editor 1] Say what a failure prints.\n2. [editor 2, editor 3] Name the reader; cut the colour.\n"
APPLIED = ("<text><!-- t -->\n# Title\n\n<!-- p:p1 -->\nOne fish prints an error.\n\n<!-- p:p2 -->\nTwo fish, for "
           "you.\n\n<!-- p:p3 -->\nFish.\n\n<!-- p:p4 -->\nBlue fish swim.</text>")
# p1 (editor 1), p2 (editor 2), p3 (editor 3), p4 (nothing asked for it)
REPLY = "C1: P1\nC2: P2\nC3: P3\nC4: none\n"


def add(doc, id, body="", **kw):
    st = Step(id=id, body=body, path=new_step_path(doc, id, kw["action"]), **kw)
    save_step(st)
    return st


def run_ok(doc, step_id, *responses):
    r = run_step(doc, step_id, FakeBackend(list(responses)))
    assert r.stop is None, r.stop
    set_current(doc, step_id)
    return r


def set_attribution(engine_env, value):
    f = engine_env / workspace.FILE
    data = yaml.safe_load(f.read_text())
    data["defaults"]["attribution"] = value
    f.write_text(yaml.safe_dump(data, sort_keys=False))
    workspace._load.cache_clear()


@pytest.fixture
def applied(cli):
    """s001 draft, s002 review (editor 1-3), s003 the meta-reviewer's apply of two lines: p1-p4 changed."""
    assert cli("new", DOC)[0] == 0
    add(DOC, "s001", after="seed", action="draft", body="Draft it.")
    run_ok(DOC, "s001", FIRST)
    add(DOC, "s002", after="s001", action="review", reviewers=["writing-editor"])
    run_ok(DOC, "s002", REVIEW)
    add(DOC, "s003", after="s002", action="apply-review", from_review="s002", body=META_BODY)
    run_ok(DOC, "s003", APPLIED)
    return DOC


@pytest.fixture
def on(engine_env):
    set_attribution(engine_env, {"on": True, "model": "cheap-model"})
    yield engine_env


def causes(ch):
    return {e["para"]: e["causes"] for e in ch["entries"] if e["kind"] != "same"}


def test_off_by_default(applied):
    assert attribution.config() == {"on": False, "model": None}
    st = changes._steps(applied)["s003"]
    assert attribution.calls(applied, st) == 0
    ch = changes.step_changes(applied, "s003")
    assert ch["attribution"] == {"state": "off"}
    assert all(c == [] for c in causes(ch).values())         # two lines applied: no free cause, nothing matched
    assert plan_replay(applied, "s002").attribution_calls == 0
    with pytest.raises(attribution.AttributionError, match="off"):
        attribution.run(applied, "s003", FakeBackend([REPLY]))
    assert cli_main(["attribute", applied, "s003"]) == 2
    assert cli_main(["attribute", applied, "s003", "--after-job"]) == 0      # the worker's call: nothing, no error


def test_match_after_the_step(applied, on):
    st = changes._steps(applied)["s003"]
    assert attribution.wants(applied, st) and attribution.calls(applied, st) == 1
    assert changes.step_changes(applied, "s003")["attribution"] == {"state": "matching"}    # just ran, not matched
    be = FakeBackend([REPLY])
    out = attribution.run(applied, "s003", be)
    assert out["state"] == "done" and out["calls"] == 1 and out["model"] == "cheap-model"
    system, user, model = be.calls[0]
    assert model == "cheap-model"
    assert "P1. review point editor 1: Say what a failure prints." in user
    assert "C4. p4 changed" in user and "After: Blue fish swim." in user
    # kept per run, outside git
    run = latest_run(applied, "s003").name
    p = attribution.path(applied, "s003", run)
    assert p.is_file() and ".state" in p.parts
    ch = changes.step_changes(applied, "s003")
    assert ch["attribution"]["state"] == "done"
    got = causes(ch)
    assert [(c["point"], c["sev"], c["paid"]) for c in got["p1"]] == [("editor 1", "high", True)]
    assert got["p3"][0]["point"] == "editor 3" and got["p3"][0]["text"] == "Cut the colour."
    assert got["p4"] == [{"kind": "none", "paid": True}]
    assert changes.step_changes(applied, "s003", paid=False)["entries"][1]["causes"] == []
    # the MCP diff and `diff --paragraphs` show them
    assert changes.public(next(e for e in ch["entries"] if e["para"] == "p4"))["causes"][0]["kind"] == "none"


def test_diff_paragraphs_names_matched_causes(applied, on, capsys):
    attribution.run(applied, "s003", FakeBackend([REPLY]))
    capsys.readouterr()
    assert cli_main(["diff", applied, "s003", "--paragraphs"]) == 0
    out = capsys.readouterr().out
    assert "p1 changed (editor 1 of s002 (matched))" in out
    assert "p4 changed (no point or comment asked for this)" in out


def test_a_matched_point_reverts_as_a_whole_and_settles(applied, on):
    attribution.run(applied, "s003", FakeBackend(["C1: P1\nC2: P2\nC3: P2\nC4: none"]))
    out = changes.revert(applied, "s003", ["p2"])
    assert out["reverted"] == ["p2", "p3"]           # editor 2 changed both: they go back together
    assert out["settled"] == [{"review": "s002", "point": "editor 2"}]
    assert ("s002", "editor 2") in changes.settled_points(applied)


def test_failed_then_retry(applied, on, cli):
    out = attribution.run(applied, "s003", FakeBackend(["C1: P1\n"]))       # no line for C2..C4
    assert out["state"] == "failed" and "C2" in out["error"]
    ch = changes.step_changes(applied, "s003")
    assert ch["attribution"]["state"] == "failed" and all(c == [] for c in causes(ch).values())
    code, text = cli("attribute", applied, "s003", responses_list=[REPLY])
    assert code == 0, text
    assert "matched s003: 3 changes to a point or comment, 1 that nothing asked for (1 model call)" in text
    assert changes.step_changes(applied, "s003")["attribution"]["state"] == "done"


def test_a_backend_error_is_stored_as_failed(applied, on):
    out = attribution.run(applied, "s003", FakeBackend([]))       # the fake runs out: a BackendError
    assert out["state"] == "failed" and "ran out" in out["error"]


def test_stale_matching_reads_as_failed(applied, on, monkeypatch):
    attribution.mark(applied, "s003")
    assert attribution.status(applied, changes._steps(applied)["s003"])["state"] == "matching"
    monkeypatch.setattr(attribution, "STALE", -1)
    got = attribution.status(applied, changes._steps(applied)["s003"])
    assert got == {"state": "failed", "error": "the matching did not finish"}


def test_free_causes_need_no_call(cli, on):
    """An apply of one pick: every change has its point for free, so nothing is sent."""
    assert cli("new", DOC)[0] == 0
    add(DOC, "s001", after="seed", action="draft", body="Draft it.")
    run_ok(DOC, "s001", FIRST)
    add(DOC, "s002", after="s001", action="review", reviewers=["writing-editor"])
    run_ok(DOC, "s002", REVIEW)
    add(DOC, "s003", after="s002", action="apply-review", from_review="s002", body="Say it.\n",
        extra={"picks": ["editor 1"]})
    run_ok(DOC, "s003", APPLIED)
    be = FakeBackend([])
    out = attribution.run(DOC, "s003", be)
    assert out == {**out, "state": "done", "calls": 0} and be.calls == []


def test_a_revise_with_comments(cli, on):
    from dockitchen import comments
    assert cli("new", DOC)[0] == 0
    add(DOC, "s001", after="seed", action="draft", body="Draft it.")
    run_ok(DOC, "s001", FIRST)
    add(DOC, "s002", after="s001", action="revise", body="Tighten it.")     # applied no comment: no matching
    assert not attribution.wants(DOC, changes._steps(DOC)["s002"])
    c = comments.add(DOC, "Say who reads this.", step="s001", target="p1")
    add(DOC, "s003", after="s001", action="revise", body="Make the changes.", extra={"comments": [c.id]})
    run_ok(DOC, "s003", APPLIED)
    be = FakeBackend(["C1: K1\nC2: none\nC3: none"])      # p1 is the comment's own paragraph: free
    out = attribution.run(DOC, "s003", be)
    assert out["calls"] == 1 and "K1. comment (on p1): Say who reads this." in be.calls[0][1]
    got = causes(changes.step_changes(DOC, "s003"))
    assert got["p1"][0]["kind"] == "comment" and not got["p1"][0].get("paid")
    assert got["p2"][0]["kind"] == "comment" and got["p2"][0]["paid"] and got["p2"][0]["id"] == c.id
    assert got["p3"] == [{"kind": "none", "paid": True}]


def test_model_defaults_to_the_review_model(engine_env):
    set_attribution(engine_env, True)
    assert attribution.config() == {"on": True, "model": None}
    from dockitchen.backends import resolve_model
    assert attribution.model() == resolve_model("reviewer")
    set_attribution(engine_env, {"on": False, "model": "x"})
    assert not attribution.enabled()


# -- plans ----------------------------------------------------------------------------------------------------------

def test_replay_plan_counts_the_matching(applied, on, capsys):
    off = plan_replay(applied, "s002")
    assert off.attribution_calls == 1          # the apply step; the review gets none
    assert off.model_calls == 1 + 1 + 1        # review (one reviewer), apply, its matching
    capsys.readouterr()
    assert cli_main(["replay", applied, "s002"]) == 0
    out = capsys.readouterr().out
    assert "apply-review document  (1 model call, then 1 to match its changes)" in out
    assert "3 model calls (1 of them matching changes to points)" in out


def test_loop_and_branch_plans_count_the_matching(applied, on, capsys):
    from dockitchen.engine.branches import Version, plan_branch
    from dockitchen.engine.loops import plan_loop
    lp = plan_loop(applied, "s003", "no_high_points", 3, ["writing-editor"])
    assert lp.attribution_calls == 3 and lp.total == lp.ceiling + 3
    bp = plan_branch(applied, "s003", [Version(name="a", label="A", body="Shorter."),
                                        Version(name="b", label="B", body="Longer.")], {"action": "review"}, None)
    assert bp.attribution_calls == 2 and bp.total == bp.ceiling + 2
    capsys.readouterr()
    assert cli_main(["loop", applied, "s003", "--until", "no_high_points", "--max-rounds", "3",
                     "--panel", "writing-editor"]) == 0
    out = capsys.readouterr().out
    assert "matching changes to points: up to 3 model calls, after the apply steps" in out
    assert f"ceiling: {lp.total} model calls" in out


def test_plans_count_nothing_when_off(applied):
    from dockitchen.engine.loops import plan_loop
    assert plan_loop(applied, "s003", "no_high_points", 2, ["writing-editor"]).attribution_calls == 0


# -- after a step command, and after a job ---------------------------------------------------------------------------

def test_a_terminal_command_matches_after_it_commits(applied, on, cli):
    add(applied, "s004", after="s002", action="apply-review", from_review="s002", body=META_BODY)
    # the matching builds its own file-fed fake, which starts the list again: one answer serves both calls
    code, out = cli("run", applied, "s004", responses_list=[APPLIED + "\n" + REPLY])
    assert code == 0, out
    got = attribution.read(applied, "s004")
    assert got["state"] == "done" and got["calls"] == 1, got.get("error")


def test_inside_a_job_the_command_leaves_it_to_the_worker(applied, on, cli, monkeypatch):
    monkeypatch.setenv(jobs.JOB_DIR_ENV, "/nowhere")
    add(applied, "s004", after="s002", action="apply-review", from_review="s002", body=META_BODY)
    code, out = cli("run", applied, "s004", responses_list=[APPLIED])
    assert code == 0, out
    assert attribution.read(applied, "s004") is None


def test_the_worker_matches_after_the_job_lets_go(tmp_path, monkeypatch):
    """jobs._match_after runs `attribute ... --after-job` after the job's status is final, only when it is on."""
    calls = []
    monkeypatch.setattr(jobs.subprocess, "run", lambda argv, **kw: calls.append(argv))
    d = tmp_path / "job"
    d.mkdir()
    (d / "job.json").write_text(json.dumps({"id": "j", "doc": "demo", "status": "done", "ran_steps": ["s003"]}))
    monkeypatch.setattr(attribution, "worker_should_match", lambda root, ran: False)
    jobs._match_after(tmp_path, d, d / "log.txt")
    assert calls == []
    monkeypatch.setattr(attribution, "worker_should_match", lambda root, ran: bool(ran))
    jobs._match_after(tmp_path, d, d / "log.txt")
    assert calls and calls[0][-4:] == ["attribute", "demo", "s003", "--after-job"]
    assert "after the job" in (d / "log.txt").read_text()


def test_worker_should_match_reads_the_workspace(engine_env):
    assert not attribution.worker_should_match(engine_env, ["s001"])
    set_attribution(engine_env, True)
    assert attribution.worker_should_match(engine_env, ["s001"])
    assert not attribution.worker_should_match(engine_env, [])


# -- the canvas ------------------------------------------------------------------------------------------------------

def test_canvas_tab_carries_the_state(applied, on):
    def tab():
        data = flow_canvas.build(applied)
        return {n["id"]: t["changes"] for n in data["nodes"] for t in (n.get("tabs") or []) if t.get("changes")}
    assert tab()["s003-out"]["attribution"] == {"state": "matching"}
    attribution.run(applied, "s003", FakeBackend([REPLY]))
    t = tab()["s003-out"]
    assert t["attribution"]["state"] == "done"
    assert [c["kind"] for c in next(e for e in t["entries"] if e["para"] == "p4")["causes"]] == ["none"]


def test_no_backend_is_stored_as_failed(applied, on):
    def broken():
        raise RuntimeError("no model backend")
    with pytest.raises(RuntimeError):
        attribution.match_steps(applied, ["s003"], broken)
    got = attribution.status(applied, changes._steps(applied)["s003"])
    assert got == {"state": "failed", "error": "no model backend"}
    assert attribution.match_steps(applied, ["s001", "s002"], broken, quiet=True) == []    # nothing wants it


# -- budgets and usage (the server counts every call) ----------------------------------------------------------------

def test_a_priced_matching_call_is_counted_in_the_jobs_spend_and_usage(applied, on, tmp_path, monkeypatch):
    from dockitchen.backends import Completion
    from dockitchen.engine import progress
    said = []
    monkeypatch.setattr(progress.os, "write", lambda fd, data: said.append((fd, data.decode())))
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    monkeypatch.setenv(jobs.JOB_DIR_ENV, str(job_dir))
    monkeypatch.setenv("DOCKITCHEN_PROGRESS", "1")

    class Priced:
        name = "priced"

        def complete(self, system, user, model, read_dirs=None):
            return Completion(text=REPLY, model=model, input_tokens=10, output_tokens=5, duration_s=1.5,
                              cost_usd=0.0125)
    out = attribution.run(applied, "s003", Priced())
    assert out["state"] == "done" and out["cost_usd"] == 0.0125
    assert jobs._spend(tmp_path, None, 0, job_dir=job_dir) == pytest.approx(0.0125)     # the job's cost_usd, the cap
    (tmp_path / "log.txt").write_text("".join(d for fd, d in said if fd == 2))
    assert jobs.call_seconds(tmp_path / "log.txt") == [1.5]                          # the job's usage (job_spend)


def test_a_server_job_leaves_the_matching_to_the_executor(engine_env, monkeypatch):
    set_attribution(engine_env, True)
    assert attribution.worker_should_match(engine_env, ["s001"])
    monkeypatch.setenv("DOCKITCHEN_SERVER_JOB", "1")
    assert not attribution.worker_should_match(engine_env, ["s001"])


# -- estimates: with it on, a writing job counts its matching call as a maximum ---------------------------------------

def test_estimates_add_the_matching_call(applied, engine_env, monkeypatch):
    monkeypatch.setenv("WRITER_AUTO_REVIEW", "1")       # the draft's review round runs, and applies
    root = engine_env
    before = (jobs.draft_calls(applied, root), jobs.review_calls(applied, root),
              jobs.estimate_calls("apply_points", {"doc": applied}, root),
              jobs.estimate_calls("rebuild", {"doc": applied}, root))
    assert jobs.matching_calls(root) == 0
    set_attribution(engine_env, True)
    assert jobs.matching_calls(root) == 1
    after = (jobs.draft_calls(applied, root), jobs.review_calls(applied, root),
             jobs.estimate_calls("apply_points", {"doc": applied}, root),
             jobs.estimate_calls("rebuild", {"doc": applied}, root))
    assert after == tuple(n + 1 for n in before)
    assert jobs.draft_calls(applied, root, review=False) == 1       # no review round, no apply: nothing to match
    from dockitchen.app import docstate
    assert docstate._matching_calls() == 1


# -- 0.6.2 review fixes ------------------------------------------------------------------------------------------------

def test_a_revert_refuses_when_the_grouping_changed_since_the_page(applied, on):
    """The page showed p2 alone (before the matching grouped p2 and p3): the revert says look again, writes nothing."""
    from dockitchen.engine.cli import BadInput
    attribution.run(applied, "s003", FakeBackend(["C1: P1\nC2: P2\nC3: P2\nC4: none"]))
    steps = set(changes._steps(applied))
    with pytest.raises(BadInput, match="look again"):
        changes.revert(applied, "s003", ["p2"], expect=["p2"])
    assert set(changes._steps(applied)) == steps
    out = changes.revert(applied, "s003", ["p2"], expect=["p3", "p2"])     # what the page showed now: it goes
    assert out["reverted"] == ["p2", "p3"]


def test_revert_cli_takes_the_shown_paragraphs(applied, on, cli):
    attribution.run(applied, "s003", FakeBackend(["C1: P1\nC2: P2\nC3: P2\nC4: none"]))
    code, out = cli("revert", applied, "s003", "--paragraph", "p2", "--expect", "p2")
    assert code == 2 and "look again" in out


def _pull_writes(doc, step, run):
    """A stand-in for auto-sync's pull in stepcmd.before: someone else's run of `step` arrives."""
    from dockitchen.engine import stepcmd
    from dockitchen.engine.config import doc_paths
    real = stepcmd.before

    def before(name, args):
        b = doc_paths(doc).build / step
        (b / "runs" / run).mkdir(parents=True, exist_ok=True)
        (b / "latest").write_text(run)
        return real(name, args)
    return before


def test_steps_pulled_before_a_command_are_not_matched(applied, on, cli, monkeypatch):
    from dockitchen.engine import stepcmd
    monkeypatch.setattr(stepcmd, "before", _pull_writes(applied, "s003", "pulled"))
    seen = []
    monkeypatch.setattr(attribution, "match_steps", lambda doc, steps, *a, **kw: seen.append(sorted(steps)) or [])
    add(applied, "s004", after="s002", action="apply-review", from_review="s002", body=META_BODY)
    code, out = cli("run", applied, "s004", responses_list=[APPLIED])
    assert code == 0, out
    assert seen == [["s004"]]


def test_a_job_call_notes_the_runs_after_its_pull(applied, on, cli, monkeypatch, tmp_path):
    """Inside a job the command writes the runs it found after the pull, so the job's `ran` leaves pulled steps out."""
    from dockitchen.engine import stepcmd
    monkeypatch.setattr(stepcmd, "before", _pull_writes(applied, "s003", "pulled"))
    monkeypatch.setenv(jobs.JOB_DIR_ENV, str(tmp_path))
    add(applied, "s004", after="s002", action="apply-review", from_review="s002", body=META_BODY)
    code, out = cli("run", applied, "s004", responses_list=[APPLIED])
    assert code == 0, out
    noted = json.loads((tmp_path / attribution.RUNS_FILE).read_text())
    assert noted[applied]["s003"] == "pulled" and "s004" not in noted[applied]


def test_the_jobs_ran_steps_leave_out_what_its_pull_brought(applied, on, engine_env, monkeypatch):
    from dockitchen.engine.config import doc_paths
    root = engine_env
    d = jobs.ensure_dir(root) / "j20261224-100000-0a0b0c"
    d.mkdir()
    (d / "job.json").write_text(json.dumps({"id": d.name, "tool": "run_step", "doc": applied, "status": "running",
                                            "calls": [["run", applied, "s004"]]}))
    build = doc_paths(applied).build

    def fake_run(argv, **kw):
        (build / "s003" / "latest").write_text("pulled")            # the call's pull
        (d / attribution.RUNS_FILE).write_text(json.dumps({applied: attribution.latest_runs(applied)}))
        (build / "s004" / "runs" / "001").mkdir(parents=True)        # the call's own run
        (build / "s004" / "latest").write_text("001")

        class P:
            returncode, stdout = 0, "{}"
        return P()
    monkeypatch.setattr(jobs.subprocess, "run", fake_run)
    with (d / "log.txt").open("w") as log, (d / "alive").open("w") as alive:
        jobs._calls(d, root, [["run", applied, "s004"]], log, alive, applied)
    assert jobs._load(d)["ran_steps"] == ["s004"]


def _attribute_job(root, doc, step, status="queued"):
    d = jobs.ensure_dir(root) / "j20261224-110000-0a0b0c"
    d.mkdir(exist_ok=True)
    (d / "job.json").write_text(json.dumps({"id": d.name, "tool": "attribute", "doc": None, "status": status,
                                            "calls": [["attribute", doc, step, "--after-job"]]}))
    return d


def test_a_queued_matching_job_reads_as_queued_not_failed(applied, on, engine_env, monkeypatch):
    monkeypatch.setattr(attribution, "STALE", -1)
    st = changes._steps(applied)["s003"]
    assert attribution.status(applied, st)["state"] == "failed"
    d = _attribute_job(engine_env, applied, "s003")
    assert attribution.status(applied, st) == {"state": "queued"}
    assert attribution.live_job(applied, "s003") == d.name
    assert attribution.live_job(applied, "s001") is None
    jobs._update(d, status="done")
    assert attribution.status(applied, st)["state"] == "failed"


def test_each_write_of_a_match_has_its_own_temp_file(applied, on, monkeypatch):
    import os
    seen = []
    real = os.replace
    monkeypatch.setattr(attribution.os, "replace", lambda a, b: seen.append(str(a)) or real(a, b))
    attribution.mark(applied, "s003")
    attribution.mark(applied, "s003")
    assert len(seen) == 2 and seen[0] != seen[1]
    # Not the old shared `<run>.tmp`. Compare whole names: the random part of a temp name can end in `001` too.
    from pathlib import Path
    assert f"{latest_run(applied, 's003').name}.tmp" not in {Path(s).name for s in seen}


def test_on_a_server_the_admins_model_wins(engine_env, monkeypatch, tmp_path):
    set_attribution(engine_env, {"on": True, "model": "cheap-model"})
    assert attribution.model() == "cheap-model"                 # single-user: the workspace's own choice
    cfg = tmp_path / "server-config.yaml"
    cfg.write_text("models:\n  reviewer: admin-model\n")
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    monkeypatch.setenv("DOCKITCHEN_USER_CONFIG", str(cfg))
    assert attribution.model() == "admin-model"


def test_a_none_answer_stores_no_refs_and_only_leading_labels_count():
    cands = [("P1", "editor 1", ""), ("P2", "editor 2", ""), ("K1", "comment c1", "")]
    got = attribution.parse("C1: none (P2 is close)\nC2: P1, K1 because P2 says so\nC3: P2 and P1\n"
                            "C4: None of them; P1 maybe\n", 4, cands)
    assert got == [[], ["editor 1", "comment c1"], ["editor 2", "editor 1"], []]


def test_a_mapping_without_on_leaves_it_off(engine_env):
    set_attribution(engine_env, {"model": "x"})
    assert attribution.config() == {"on": False, "model": "x"}
    assert not attribution.enabled() and not attribution.on_in(engine_env)
    set_attribution(engine_env, {"on": True})
    assert attribution.enabled() and attribution.on_in(engine_env)
