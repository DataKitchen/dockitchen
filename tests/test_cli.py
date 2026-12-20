import json

import pytest
import yaml

from dockitchen.engine.cli import main
from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import get_current, list_steps
from dockitchen.engine.store import latest_run
from engine_helpers import DOC, FIRST

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)


@pytest.fixture
def drafted(cli):
    """new demo; s001 draft run once."""
    assert cli("new", DOC)[0] == 0
    doc_paths(DOC).seed.write_text("Notes: a CSV arrives broken.\n")
    assert cli("add", DOC, "draft", "--body", "Draft it.")[0] == 0
    code, out = cli("run", DOC, "s001", responses_list=[FIRST])
    assert code == 0, out
    return cli


def step(id):
    return next(s for s in list_steps(DOC) if s.id == id)


# -- new ----------------------------------------------------------------------

def test_new_creates_folder_seed_and_state(cli):
    code, out = cli("new", DOC)
    p = doc_paths(DOC)
    assert code == 0 and str(p.root) in out
    assert p.seed.read_text() == "" and p.steps_dir.is_dir()
    state = yaml.safe_load(p.state_file.read_text())
    assert state["default_model"] == "claude-sonnet-5-5" and "current" not in state
    assert yaml.safe_load((p.root / "heads.yaml").read_text()) == {"main": "seed"}     # Task 8: main in heads.yaml


def test_new_existing_doc_is_bad_input(cli):
    cli("new", DOC)
    code, out = cli("new", DOC)
    assert code == 2 and "exists" in out


def test_unknown_doc_is_bad_input(cli):
    code, out = cli("status", "nope")
    assert code == 2 and "nope" in out


def test_bad_arguments_exit_2(cli):
    code, _ = cli("frobnicate")
    assert code == 2


# -- add ----------------------------------------------------------------------

def test_add_defaults_and_prints_path(cli):
    cli("new", DOC)
    code, out = cli("add", DOC, "draft", "--body", "Draft it.")
    st = step("s001")
    assert code == 0 and str(st.path) in out
    assert st.path.name == "s001-draft.md"
    assert (st.after, st.persona, st.model) == ("seed", "writers/acme-writer",
                                                "claude-sonnet-5-5")
    assert st.body == "Draft it.\n"
    assert get_current(DOC) == "s001"
    assert doc_paths(DOC).graph_md.exists() and doc_paths(DOC).current_md.exists()


def test_add_revise_after_current_with_slug_from_target(drafted, tmp_path):
    body = tmp_path / "comments.md"
    body.write_text("Start with the CSV.\n")
    code, out = drafted("add", DOC, "revise", "--scope", "paragraph", "--target", "p1",
                        "--body-file", body)
    st = step("s002")
    assert code == 0 and st.path.name == "s002-revise-p1.md"
    assert st.after == "s001" and st.target == "p1" and st.body == "Start with the CSV.\n"


def test_add_review_reviewers_list_no_persona(drafted):
    code, _ = drafted("add", DOC, "review", "--scope", "section", "--target", "h:intro",
                      "--reviewers", "skeptical-data-engineer,data-leader-buyer", "--slug", "intro")
    st = step("s002")
    assert code == 0 and st.path.name == "s002-intro.md"
    assert st.reviewers == ["skeptical-data-engineer", "data-leader-buyer"] and st.persona is None


def test_add_invalid_step_writes_nothing(drafted):
    code, out = drafted("add", DOC, "revise", "--scope", "paragraph")
    assert code == 2 and "needs a target" in out
    assert [s.id for s in list_steps(DOC)] == ["s001"]
    assert get_current(DOC) == "s001"


def test_add_after_unknown_step_is_bad_input(drafted):
    code, out = drafted("add", DOC, "rewrite", "--after", "s099")
    assert code == 2 and "s099" in out


def test_add_edit_computes_base(drafted):
    code, out = drafted("add", DOC, "edit", "--scope", "paragraph", "--target", "p2",
                        "--body", "Two, by hand.")
    assert code == 0, out
    assert step("s002").base
    code, out = drafted("run", DOC, "s002")
    assert code == 0, out


def test_add_publish_stores_settings(drafted):
    code, out = drafted("add", DOC, "publish", "--publisher", "site_draft",
                        "--set", "slug=demo-post", "--set", "description=A demo.",
                        "--set", "tags=Data Quality,TestGen", "--set", "date=2026-10-20")
    st = step("s002")
    assert code == 0, out
    assert st.extra == {"slug": "demo-post", "description": "A demo.",
                        "tags": ["Data Quality", "TestGen"], "date": "2026-10-20"}
    assert st.persona is None


def test_add_bad_set_is_bad_input(drafted):
    code, out = drafted("add", DOC, "publish", "--publisher", "site_draft", "--set", "noequals")
    assert code == 2


# -- run ----------------------------------------------------------------------

def test_run_prints_run_dir_and_calls(drafted):
    run = latest_run(DOC, "s001")
    assert run.name == "001"
    assert doc_paths(DOC).current_md.read_text() == (run / "document.md").read_text()
    drafted("add", DOC, "revise", "--scope", "paragraph", "--target", "p1", "--body", "x")
    code, out = drafted("run", DOC, "s002", responses_list=["<text>New one.</text>"])
    assert code == 0
    assert str(latest_run(DOC, "s002")) in out and "1 model call" in out


def test_run_stop_exits_1(drafted):
    drafted("add", DOC, "revise", "--scope", "paragraph", "--target", "p9", "--body", "x")
    code, out = drafted("run", DOC, "s002")
    assert code == 1 and "STOP s002 missing-target:" in out


def test_run_unknown_step_and_publish_step_are_bad_input(drafted):
    assert drafted("run", DOC, "s099")[0] == 2
    drafted("add", DOC, "publish", "--publisher", "site_draft", "--set", "slug=x",
            "--set", "description=d")
    code, out = drafted("run", DOC, "s002")
    assert code == 2 and "publish" in out


# -- replay -------------------------------------------------------------------

def test_replay_without_yes_prints_plan_and_runs_nothing(drafted):
    drafted("add", DOC, "revise", "--scope", "paragraph", "--target", "p1", "--body", "x")
    code, out = drafted("replay", DOC, "seed")
    assert code == 0
    assert "s001" in out and "s002" in out and "2 model calls" in out
    assert latest_run(DOC, "s001").name == "001" and latest_run(DOC, "s002") is None


def test_replay_yes_runs_and_reports_stops(drafted):
    drafted("add", DOC, "revise", "--scope", "paragraph", "--target", "p2", "--body", "x")
    redraft = "<text><!-- t -->\n# Title\n\n<!-- h:intro -->\n## Intro\n\n<!-- p:p1 -->\nOne.</text>"
    code, out = drafted("replay", DOC, "seed", "--yes", responses_list=[redraft])
    assert code == 1 and "STOP s002 missing-target:" in out
    assert latest_run(DOC, "s001").name == "002"


def test_replay_stale_only_skips_fresh_steps(drafted):
    drafted("add", DOC, "revise", "--scope", "paragraph", "--target", "p1", "--body", "x")
    drafted("run", DOC, "s002", responses_list=["<text>New.</text>"])
    code, out = drafted("replay", DOC, "s001", "--stale-only")
    assert code == 0 and "0 model calls" in out


def test_replay_unknown_step_is_bad_input(drafted):
    assert drafted("replay", DOC, "s099")[0] == 2


# -- status -------------------------------------------------------------------

def test_status_marks(drafted):
    drafted("add", DOC, "revise", "--scope", "paragraph", "--target", "p1", "--body", "x")
    drafted("add", DOC, "python", "--run", "x.py", "--unreproducible", "--after", "s001")
    code, out = drafted("status", DOC)
    lines = out.splitlines()
    assert code == 0
    s1 = next(l for l in lines if l.startswith("s001"))
    s2 = next(l for l in lines if l.startswith("s002"))
    s3 = next(l for l in lines if l.startswith("s003"))
    assert "draft" in s1 and "[stale]" not in s1 and "[current]" not in s1
    assert "paragraph:p1" in s2 and "[stale]" in s2 and "[no run]" in s2
    assert "[current]" in s3 and "[unreproducible]" in s3


def test_status_reports_tampered_and_placeholders(drafted):
    run = latest_run(DOC, "s001")
    (run / "document.md").write_text((run / "document.md").read_text() + "\n<!-- img:hero placeholder -->\n![a hero](x.png)\n")
    drafted("checkout", DOC, "s001")
    code, out = drafted("status", DOC)
    assert "tampered" in out and "document.md" in out
    assert "img:hero" in out


def test_status_graph_error_exits_2(drafted):
    p = step("s001").path
    p.write_text(p.read_text().replace("after: seed", "after: s077"))
    code, out = drafted("status", DOC)
    assert code == 2 and "s077" in out


def test_status_validation_errors(drafted):
    p = step("s001").path
    p.write_text(p.read_text().replace("action: draft", "action: dance"))
    code, out = drafted("status", DOC)
    assert "action 'dance'" in out


# -- diff / checkout / graph ------------------------------------------------------

def test_diff_one_and_two_steps(drafted):
    drafted("add", DOC, "revise", "--scope", "paragraph", "--target", "p1", "--body", "x")
    drafted("run", DOC, "s002", responses_list=["<text>New one.</text>"])
    code, out = drafted("diff", DOC, "s002")
    assert code == 0 and "+New one." in out
    code, out = drafted("diff", DOC, "s001", "s002@1")
    assert code == 0 and "-One." in out and "+New one." in out
    assert drafted("diff", DOC, "s002@7")[0] == 2


def test_checkout_sets_current_and_current_md(drafted):
    drafted("add", DOC, "revise", "--scope", "paragraph", "--target", "p1", "--body", "x")
    drafted("run", DOC, "s002", responses_list=["<text>New one.</text>"])
    code, _ = drafted("checkout", DOC, "s001")
    assert code == 0 and get_current(DOC) == "s001"
    assert doc_paths(DOC).current_md.read_text() == (latest_run(DOC, "s001") / "document.md").read_text()
    assert drafted("checkout", DOC, "s099")[0] == 2


def test_graph_regenerates(drafted):
    doc_paths(DOC).graph_md.unlink()
    code, out = drafted("graph", DOC)
    assert code == 0 and "s001" in doc_paths(DOC).graph_md.read_text()


# -- prune --------------------------------------------------------------------

@pytest.mark.new_ids
def test_prune_lists_then_deletes(cli):
    """With the real Step 2.1 ids: prune lists, then deletes; a pruned step's id is never given again."""
    from dockitchen.engine.ids import is_new_id, order_key
    last = lambda: list_steps(DOC)[-1].id  # noqa: E731
    assert cli("new", DOC)[0] == 0
    doc_paths(DOC).seed.write_text("Notes: a CSV arrives broken.\n")
    assert cli("add", DOC, "draft", "--body", "Draft it.")[0] == 0
    first = last()
    assert cli("run", DOC, first, responses_list=[FIRST])[0] == 0
    cli("add", DOC, "revise", "--scope", "paragraph", "--target", "p1", "--body", "x")
    second = last()
    cli("run", DOC, second, responses_list=["<text>New one.</text>"])
    cli("add", DOC, "rewrite", "--scope", "paragraph", "--target", "p2")
    third = last()
    s2, s3 = step(second).path, step(third).path
    code, out = cli("prune", DOC, second)
    assert code == 0 and str(s2) in out and str(s3) in out
    assert str(doc_paths(DOC).build / second) in out
    assert s2.exists()
    code, out = cli("prune", DOC, second, "--yes")
    assert code == 0 and not s2.exists() and not s3.exists()
    assert not (doc_paths(DOC).build / second).exists()
    assert get_current(DOC) == first
    assert cli("add", DOC, "rewrite")[0] == 0
    # a time id: after every step left; a pruned id can come back only within the same second (engine/ids.py)
    assert is_new_id(last()) and order_key(last()) > order_key(first)


def test_prune_seed_is_bad_input(drafted):
    assert drafted("prune", DOC, "seed")[0] == 2


# -- stop decisions -------------------------------------------------------------

def test_retarget_and_drop(drafted):
    drafted("add", DOC, "revise", "--scope", "paragraph", "--target", "p9", "--body", "x")
    assert drafted("run", DOC, "s002")[0] == 1
    assert drafted("retarget", DOC, "s002", "p2")[0] == 0
    assert step("s002").target == "p2"
    code, _ = drafted("run", DOC, "s002", responses_list=["<text>Two!</text>"])
    assert code == 0
    assert drafted("drop", DOC, "s002")[0] == 0
    assert [s.id for s in list_steps(DOC)] == ["s001"] and get_current(DOC) == "s001"
    assert drafted("drop", DOC, "s099")[0] == 2


def test_keep_edit_and_edit_to_revise(drafted):
    drafted("add", DOC, "edit", "--scope", "paragraph", "--target", "p2", "--body", "Two, by hand.")
    p = step("s002").path
    p.write_text(p.read_text().replace(step("s002").base, "stale0000000"))
    code, out = drafted("run", DOC, "s002")
    assert code == 1 and "edit-conflict" in out
    assert drafted("keep-edit", DOC, "s002")[0] == 0
    assert drafted("run", DOC, "s002")[0] == 0
    code, _ = drafted("edit-to-revise", DOC, "s002", "--body", "Make it punchier.")
    assert code == 0
    st = step("s002")
    assert st.action == "revise" and st.body == "Make it punchier.\n" and st.base is None


def test_backend_misconfigured_is_bad_input_not_a_stop(drafted, monkeypatch):
    drafted("add", DOC, "rewrite", "--scope", "paragraph", "--target", "p1")
    monkeypatch.setenv("WRITER_BACKEND", "nope")
    assert main(["run", DOC, "s002"]) == 2


def test_bad_backend_makes_no_run_dir(drafted, monkeypatch):
    drafted("add", DOC, "rewrite", "--scope", "paragraph", "--target", "p1")
    monkeypatch.setenv("WRITER_BACKEND", "nope")
    capture = main(["run", DOC, "s002"])
    assert capture == 2 and not (doc_paths(DOC).build / "s002").exists()
    assert main(["replay", DOC, "s001", "--yes"]) == 2
    assert latest_run(DOC, "s001").name == "001"
    assert not (doc_paths(DOC).build / "s001" / "runs" / "002").exists()


def test_replay_runtime_error_is_an_error_stop_and_refreshes(drafted):
    drafted("add", DOC, "draft", "--after", "seed", "--slug", "other")
    drafted("add", DOC, "revise", "--scope", "paragraph", "--target", "p1", "--body", "x")
    doc_paths(DOC).graph_md.unlink()
    doc_paths(DOC).current_md.unlink()
    code, out = drafted("replay", DOC, "s003", "--yes", responses_list=["<text>A.</text>"])
    assert code == 1 and "STOP s003 error: RuntimeError: parent s002 has not run" in out
    assert doc_paths(DOC).graph_md.exists() and doc_paths(DOC).current_md.exists()


# -- final review fixes ---------------------------------------------------------

def test_add_section_target_without_h_prefix_is_bad_input(drafted):
    code, out = drafted("add", DOC, "draft", "--scope", "section", "--target", "intro")
    assert code == 2 and "h:<slug>" in out
    code, out = drafted("add", DOC, "draft", "--scope", "section", "--target", "h:faq",
                        "--position", "after:intro")
    assert code == 2 and "after:h:" in out
    assert [s.id for s in list_steps(DOC)] == ["s001"]


def test_add_unknown_reviewer_is_bad_input_and_writes_nothing(drafted):
    code, out = drafted("add", DOC, "review", "--scope", "section", "--target", "h:intro",
                        "--reviewers", "engineer")
    assert code == 2 and "reviewers/engineer" in out
    code, out = drafted("add", DOC, "revise", "--scope", "paragraph", "--target", "p1",
                        "--persona", "writers/nobody")
    assert code == 2 and "writers/nobody" in out
    assert [s.id for s in list_steps(DOC)] == ["s001"]
    assert not list(doc_paths(DOC).steps_dir.glob("s002*"))


def test_call_md_names_the_real_backend(drafted):
    call = (latest_run(DOC, "s001") / "call.md").read_text()
    assert "backend fake" in call and "_LazyBackend" not in call


def test_hand_edited_current_md_is_not_overwritten(drafted):
    cur = doc_paths(DOC).current_md
    cur.write_text(cur.read_text() + "\nA line Chris added.\n")
    edited = cur.read_text()
    code, out = drafted("add", DOC, "rewrite", "--scope", "paragraph", "--target", "p1")
    assert code == 0
    code, out = drafted("run", DOC, "s002", responses_list=["<text>New one.</text>"])
    assert code == 0 and "warning: current.md was edited by hand; not overwritten" in out
    assert cur.read_text() == edited
    cur.unlink()  # once the change is dealt with, deleting current.md lets Writer write it again
    drafted("checkout", DOC, "s002")
    assert cur.read_text() == (latest_run(DOC, "s002") / "document.md").read_text()
    assert "warning: current.md" not in drafted("graph", DOC)[1]


def test_current_md_shows_nearest_ancestor_with_a_run(drafted):
    drafted("add", DOC, "rewrite", "--scope", "paragraph", "--target", "p1")
    drafted("add", DOC, "rewrite", "--scope", "paragraph", "--target", "p2")
    s001 = (latest_run(DOC, "s001") / "document.md").read_text()
    assert doc_paths(DOC).current_md.read_text() == s001
    code, out = drafted("checkout", DOC, "s003")
    assert code == 0 and "current.md shows s001" in out
    drafted("checkout", DOC, "seed")
    assert doc_paths(DOC).current_md.read_text() == ""


def test_review_panel_health_only(tmp_path, monkeypatch):
    from dockitchen.engine import cli as c
    monkeypatch.setattr("dockitchen.engine.improve.default_reviewers", lambda: ["commercial-health-reviewer", "data-leader-buyer", "writing-editor"])
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))
    for seed, want in [("# X\naudience: health\n", True), ("# X\nfor acme.io\n", False)]:
        name = "p" if want else "g"
        rec = tmp_path / name / "recipe"; rec.mkdir(parents=True); (rec / "seed.md").write_text(seed)
        assert ("commercial-health-reviewer" in c.review_panel(name)) is want


def test_review_after_draft_adds_review_and_survives_failure(drafted, monkeypatch):
    from dockitchen.engine import cli as c
    from dockitchen.engine.steps import get_current
    calls = []
    monkeypatch.setattr(c, "_meta_and_apply", lambda doc, st, backend=None: calls.append(("meta", st.id)) or 0)
    monkeypatch.setattr(c, "run_step", lambda doc, sid, backend, **k: calls.append(("run", sid)) or type("R", (), {"run_dir": "x", "stop": None})())
    assert c._review_after_draft(DOC, step("s001")) == 0
    st = step("s002")
    assert st.action == "review" and st.scope == "document" and "commercial-health-reviewer" not in st.reviewers
    assert calls == [("run", "s002"), ("meta", "s002")] and get_current(DOC) == "s002"

    def boom(*a, **k):
        raise RuntimeError("backend down")
    monkeypatch.setattr(c, "run_step", boom)
    assert c._review_after_draft(DOC, step("s002")) == 0          # the draft stays; a warning, not an error
    assert get_current(DOC) == "s002"                              # current did not move to the failed review


def test_prune_expect_and_publish_guard(drafted, tmp_path):
    cli = drafted
    from dockitchen.engine.cli import prune_plan
    assert cli("add", DOC, "rewrite", "--scope", "paragraph", "--target", "p1")[0] == 0     # s002
    assert cli("add", DOC, "rewrite", "--scope", "paragraph", "--target", "p2")[0] == 0     # s003
    plan = prune_plan(DOC, "s002")
    assert plan == {"steps": ["s002", "s003"], "becomes": "s001", "blocked": ""}
    assert prune_plan(DOC, "seed")["blocked"]
    code, out = cli("prune", DOC, "s002", "--yes", "--expect", "s002")
    assert code == 2 and "the flow changed" in out                 # the page showed fewer steps than would go
    # A Google Doc publish does not block.
    from dockitchen.engine.config import doc_paths
    pub = doc_paths(DOC).root / "published.json"
    pub.write_text(json.dumps({"gdoc": {"url": "https://docs.google.com/x"}}))
    assert prune_plan(DOC, "s003")["blocked"] == ""
    # Published to the website: no delete anywhere in the document (Chris, 2026-12-04), whether from published.json...
    pub.write_text(json.dumps({"gdoc": {}, "acme_answer": {"url": "https://acme.io/x"}}))
    assert all(prune_plan(DOC, s)["blocked"].startswith("this document is published to the website")
               for s in ("s002", "s003"))
    pub.unlink()
    # ...or from a website publish step in the flow, even on a branch the delete would not touch.
    assert cli("add", DOC, "publish", "--publisher", "site_draft", "--after", "s002")[0] == 0   # s004
    assert prune_plan(DOC, "s003")["blocked"] == \
        "this document is published to the website (s004); a published document cannot be deleted from"
    code, out = cli("prune", DOC, "s003", "--yes", "--expect", "s003")
    assert code == 2 and "cannot be deleted from" in out
    code, out = cli("prune", DOC, "s003", "--yes", "--expect", "s003", "--include-publish")
    assert code == 2                                               # no override
    from dockitchen.engine.steps import list_steps
    assert [s.id for s in list_steps(DOC)] == ["s001", "s002", "s003", "s004"]


# -- delete lock per version (Chris, 2026-12-09, option B) ------------------------------------------------------

LOCKED_A = "the Acme version is published to the website; it cannot be deleted"      # a step inside the version
LOCKED_A_SHARED = "the Acme version is published to the website; it and the steps before its branch cannot be deleted"


def two_versions(cli):
    """drafted demo plus two versions from s001: a (s002 -> s004, label Acme) and b (s003, label Health)."""
    from dockitchen.engine import branches
    for after, version in (("s001", "a"), ("s001", "b"), ("s002", "a")):
        assert cli("add", DOC, "revise", "--after", after, "--set", "branch=s001", "--set", f"version={version}",
                   "--body", f"Version {version}.")[0] == 0
    branches._write_heads(DOC, {
        "a": {"step": "s004", "label": "Acme", "destination": "acme-blog", "slug": DOC, "trail": ["s002", "s004"]},
        "b": {"step": "s003", "label": "Health", "destination": "health-blog", "slug": f"{DOC}-b",
              "trail": ["s003"]}})
    return cli


def publish_head(cli, head, after):
    """A website publish step for `head` after `after`, and its published.json entry (as cmd_publish writes it)."""
    assert cli("add", DOC, "publish", "--publisher", "site_draft", "--after", after, "--set", f"head={head}")[0] == 0
    sid = get_current(DOC)
    pub = doc_paths(DOC).root / "published.json"
    recs = json.loads(pub.read_text()) if pub.exists() else {}
    recs[f"site_draft@{head}"] = {"path": f"/x/sites/main/{head}.md", "slug": head, "step": sid, "head": head}
    pub.write_text(json.dumps(recs))
    return sid


def test_old_publish_without_head_locks_all(drafted):
    from dockitchen.engine.cli import prune_plan
    cli = two_versions(drafted)
    publish_head(cli, "a", "s004")                                   # a version published with its head...
    pub = doc_paths(DOC).root / "published.json"
    recs = json.loads(pub.read_text())
    recs["site_draft:main"] = {"path": "/x/sites/main/old.md", "step": "s001"}     # ...and an old entry without one
    pub.write_text(json.dumps(recs))
    for s in ("s001", "s002", "s003", "s004", "s005"):
        assert prune_plan(DOC, s)["blocked"].startswith("this document is published to the website"), s
    # A website publish step outside every version locks everything too, even with no published.json.
    pub.unlink()
    assert cli("add", DOC, "publish", "--publisher", "site_draft", "--after", "s001")[0] == 0     # s006
    assert prune_plan(DOC, "s003")["blocked"].startswith("this document is published to the website")


def test_unpublished_version_deletable_when_other_published(drafted):
    from dockitchen.engine import branches
    from dockitchen.engine.cli import prune_plan
    cli = two_versions(drafted)
    pub_step = publish_head(cli, "a", "s004")                       # s005
    assert prune_plan(DOC, "s003")["blocked"] == ""
    for s in ("s002", "s004", pub_step):
        assert prune_plan(DOC, s)["blocked"] == LOCKED_A, s
    code, out = cli("prune", DOC, "s004", "--yes")
    assert code == 2 and LOCKED_A in out
    code, out = cli("prune", DOC, "s003", "--yes")
    assert code == 0, out
    assert "s003" not in {s.id for s in list_steps(DOC)} and "b" not in branches.heads(DOC)
    # The entry's step is the lock; without one, the head's current step is.
    pub = doc_paths(DOC).root / "published.json"
    recs = json.loads(pub.read_text())
    del recs["site_draft@a"]["step"]
    pub.write_text(json.dumps(recs))
    assert prune_plan(DOC, "s002")["blocked"] == LOCKED_A


def test_lock_reason_inside_the_version_and_before_its_branch(drafted):
    """The reason names what is locked: the version (a step inside it), or it and the steps before its branch."""
    from dockitchen.engine.cli import prune_plan
    cli = two_versions(drafted)
    pub_step = publish_head(cli, "a", "s004")
    for s in ("s002", "s004", pub_step):
        assert prune_plan(DOC, s)["blocked"] == LOCKED_A, s
    assert prune_plan(DOC, "s001")["blocked"] == LOCKED_A_SHARED
    code, out = cli("prune", DOC, "s001", "--yes")
    assert code == 2 and LOCKED_A_SHARED in out


def test_checkout_a_version_is_a_pick_a_step_is_not(drafted):
    from dockitchen.engine import branches
    cli = two_versions(drafted)
    code, out = cli("checkout", DOC, "s003")                          # a step id: current moves, no pick
    assert code == 0 and get_current(DOC) == "s003"
    assert all("picked" not in h for h in branches.heads(DOC).values())
    code, out = cli("checkout", DOC, "b")
    assert code == 0 and "current: s003" in out and "picked: Health (the other version is marked not picked)" in out
    assert {n: h.get("picked") for n, h in branches.heads(DOC).items()} == {"a": False, "b": True}
    code, out = cli("checkout", DOC, "a")
    assert code == 0 and get_current(DOC) == "s004"
    assert {n: h.get("picked") for n, h in branches.heads(DOC).items()} == {"a": True, "b": False}


def test_shared_steps_locked(drafted):
    from dockitchen.engine.cli import prune_plan
    cli = two_versions(drafted)
    publish_head(cli, "b", "s003")
    assert prune_plan(DOC, "s001")["blocked"] == \
        "the Health version is published to the website; it and the steps before its branch cannot be deleted"
    assert prune_plan(DOC, "s002")["blocked"] == "" and prune_plan(DOC, "s004")["blocked"] == ""
    # A gdoc entry never counts.
    pub = doc_paths(DOC).root / "published.json"
    pub.write_text(json.dumps({"gdoc": {"url": "https://docs.google.com/x"}}))
    assert prune_plan(DOC, "s001")["blocked"].startswith("the Health version")     # its publish step still locks
    code, out = cli("prune", DOC, "s001", "--yes")
    assert code == 2 and "the Health version" in out


def test_drop_a_step_inside_a_trail_takes_it_out_of_the_head(drafted):
    from dockitchen.engine import branches
    cli = two_versions(drafted)
    code, out = cli("drop", DOC, "s002")                              # a's version step; s004 moves up to s001
    assert code == 0, out
    hs = branches.heads(DOC)
    assert hs["a"]["step"] == "s004" and hs["a"]["trail"] == ["s004"]
    code, out = cli("drop", DOC, "s003")                              # b's only step: the version is gone
    assert code == 0, out
    assert "b" not in branches.heads(DOC)


def test_drop_refuses_in_a_published_version(drafted):
    cli = two_versions(drafted)
    publish_head(cli, "a", "s004")                                   # s005
    for s in ("s002", "s004", "s001"):
        code, out = cli("drop", DOC, s)
        assert code == 2 and "cannot drop" in out, (s, out)
    code, out = cli("drop", DOC, "s003")                              # b is not published
    assert code == 0, out


def test_drop_refuses_in_a_whole_published_document_but_clears_a_failed_publish_step(drafted):
    cli = drafted
    pub = doc_paths(DOC).root / "published.json"
    pub.write_text(json.dumps({"site_draft:main": {"path": "/x/sites/main/demo.md", "step": "s001"}}))
    assert cli("add", DOC, "revise", "--after", "s001", "--body", "More.")[0] == 0               # s002
    assert cli("add", DOC, "revise", "--after", "s002", "--body", "Even more.")[0] == 0          # s003
    for s in ("s001", "s002"):              # a step that ran; an unrun step with a step after it
        code, out = cli("drop", DOC, s)
        assert code == 2 and f"cannot drop {s}: this document is published to the website (site_draft:main); " \
                             "a published document cannot be deleted from" in out, (s, out)
    # 0.5.1: an unrun step with nothing after it changes nothing the website shows (a refused job's added step)
    code, out = cli("drop", DOC, "s003")
    assert code == 0, out
    # ...unless published.json names it
    assert cli("add", DOC, "revise", "--after", "s002", "--body", "Again.")[0] == 0
    named = get_current(DOC)
    pub.write_text(json.dumps({"site_draft:main": {"path": "/x/sites/main/demo.md", "step": named}}))
    code, out = cli("drop", DOC, named)
    assert code == 2 and "a published document cannot be deleted from" in out
    pub.write_text(json.dumps({"site_draft:main": {"path": "/x/sites/main/demo.md", "step": "s001"}}))
    # the server drops a publish step that failed (publish_queue.process_one): it never ran, nothing names it
    assert cli("add", DOC, "publish", "--publisher", "site_draft", "--after", "s001")[0] == 0
    code, out = cli("drop", DOC, get_current(DOC))
    assert code == 0, out
    # prune keeps the whole-document lock, unrun leaf or not
    code, out = cli("prune", DOC, named, "--yes")
    assert code == 2 and f"cannot delete from {named}" in out


def test_dropped_version_publish_step_still_locks_the_version(drafted):
    from dockitchen.engine import branches, replay
    from dockitchen.engine.cli import prune_plan
    cli = two_versions(drafted)
    pub_step = publish_head(cli, "a", "s004")                       # s005, the entry's step
    code, out = cli("drop", DOC, pub_step)
    assert code == 2 and LOCKED_A in out                             # the CLI refuses
    replay.drop_step(DOC, pub_step)                                  # gone anyway (by hand, or before this fix)
    for s in ("s002", "s004"):
        assert prune_plan(DOC, s)["blocked"] == LOCKED_A, s           # the lock falls back to the head's step
    code, out = cli("prune", DOC, "s004", "--yes")
    assert code == 2 and LOCKED_A in out
    assert prune_plan(DOC, "s003")["blocked"] == ""
    # with neither the entry's step nor its head left, the whole document is locked
    hs = branches.heads(DOC)
    del hs["a"]
    branches._write_heads(DOC, hs)
    assert prune_plan(DOC, "s003")["blocked"].startswith("this document is published to the website")


def test_prune_repairs_heads(drafted):
    from dockitchen.engine import branches
    cli = two_versions(drafted)
    code, out = cli("prune", DOC, "s004", "--yes")
    assert code == 0, out
    hs = branches.heads(DOC)
    assert hs["a"]["step"] == "s002" and hs["a"]["trail"] == ["s002"] and hs["b"]["step"] == "s003"


def test_prune_inside_loop_marks_cut(drafted):
    cli = drafted
    for after in ("s001", "s002", "s003"):
        assert cli("add", DOC, "revise", "--after", after, "--set", "loop=l001", "--set", "round=1",
                   "--body", "Loop step.")[0] == 0
    rec_f = doc_paths(DOC).recipe / "loops" / "l001.yaml"
    rec_f.parent.mkdir(parents=True, exist_ok=True)
    rec_f.write_text(yaml.safe_dump({"id": "l001", "kind": "loop", "start": "s001", "best": "s003",
                                     "rounds": [{"round": 1, "review": "s002", "apply": "s003", "measure": "s004"}]}))
    other_f = rec_f.with_name("l002.yaml")      # a loop whose steps survive is not marked
    other_f.write_text(yaml.safe_dump({"id": "l002", "kind": "loop", "start": "s001", "best": "s002",
                                       "rounds": [{"round": 1, "review": "s002", "apply": None, "measure": None}]}))
    report = doc_paths(DOC).root / "loops" / "l001.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("# Loop l001\n\nThe loop ended on s003.\n")
    code, out = cli("prune", DOC, "s003", "--yes")
    assert code == 0, out
    assert yaml.safe_load(rec_f.read_text())["cut_at"] == "s003"
    assert "cut_at" not in yaml.safe_load(other_f.read_text())
    lines = report.read_text().rstrip("\n").split("\n")
    assert lines[0] == "# Loop l001" and "cut at s003" in lines[-1]
