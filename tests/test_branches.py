"""Branches (engine/branches.py): named parallel versions from one step, their heads, and the pick."""
import shutil

import pytest
import yaml

from dockitchen.engine import branches
from dockitchen.engine.config import doc_paths
from dockitchen.engine.runner import read_verdict, run_step
from dockitchen.engine.steps import Step, delete_step, get_current, list_steps, new_step_path, save_step
from dockitchen.engine.store import latest_document
from engine_helpers import REVIEWERS, _between, backend, two

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)

D = "demo"
V = branches.Version
HEALTH = "commercial-health-reviewer"


def by_id():
    return {s.id: s for s in list_steps(D)}


def state():
    return yaml.safe_load(doc_paths(D).state_file.read_text())


def test_plan_rejects_bad_names(doc):
    for versions in ([V("Health cut", "P", "x"), V("dk", "DK", "y")],
                     [V("dk", "DK", "x"), V("dk", "DK again", "y")],
                     [V("dk", "DK", "x")],
                     [V(f"v{i}", f"V{i}", "x") for i in range(5)]):
        with pytest.raises(ValueError):
            branches.plan_branch(D, "s001", versions)
    with pytest.raises(ValueError):
        branches.plan_branch(D, "s001", two(), pick="vote")
    with pytest.raises(ValueError):
        branches.plan_branch(D, "s001", two(), then={"action": "dance"})
    with pytest.raises(ValueError):
        branches.plan_branch(D, "s001", [V("dk", "DK", "x"), V("ph", "P", "y", destination="nowhere")])
    p = branches.plan_branch(D, "s001", [V(f"v{i}", f"V{i}", "x") for i in range(4)])
    assert len(p.versions) == 4 and p.start == "s001" and p.pick is None


def test_branch_makes_versions_and_heads(doc, picks):
    plan = branches.plan_branch(D, "s001", two(), then="none")
    out = branches.run_branch(D, plan, backend())
    steps = by_id()
    made = [steps[out["versions"][n]] for n in ("acme", "health")]
    assert [s.action for s in made] == ["revise", "revise"]
    assert all(s.after == "s001" and s.scope == "document" for s in made)
    assert made[1].body.strip() == "Cut for health commercial leaders."
    assert made[0].persona == "writers/acme-writer"
    assert [s.extra for s in made] == [{"branch": "s001", "version": "acme", "placeholders": True, "whole_code": True},
                                       {"branch": "s001", "version": "health", "placeholders": True, "whole_code": True}]
    assert "Cut for health commercial leaders." in latest_document(D, made[1].id).render()
    h = branches.heads(D)
    assert h["acme"]["step"] == made[0].id and h["acme"]["slug"] == D
    assert h["health"]["step"] == made[1].id and h["health"]["slug"] == f"{D}-health"
    assert h["health"]["label"] == "Health" and h["health"]["destination"] is None
    assert branches.head_step(D, "health") == made[1].id
    assert state()["default_model"] == "claude-sonnet-5-5"       # other writer.yaml keys stay
    assert out["picked"] is None


def test_current_is_first_version(doc, picks):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two()), backend())
    assert get_current(D) == out["versions"]["acme"]
    assert out["versions"]["health"] != out["versions"]["acme"]


def test_then_review_runs_per_version(doc, picks):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two()), backend())
    steps = by_id()
    for name in ("acme", "health"):
        ap = steps[out["versions"][name]]
        assert ap.action == "apply-review" and ap.extra == {"branch": "s001", "version": name, "placeholders": True, "whole_code": True,
                                                     "voice_from": "workspace"}     # 0.6.2: where its voice came from
        rv = steps[ap.after]
        assert rv.action == "review" and rv.reviewers == REVIEWERS
        assert rv.extra == {"branch": "s001", "version": name}
        assert steps[rv.after].action == "revise" and steps[rv.after].after == "s001"
        assert branches.head_step(D, name) == ap.id
    assert picks["n"] == 2


def test_then_loop_per_version(doc, picks):
    then = {"action": "loop", "until": "no_high_points", "max_rounds": 1}
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then=then), backend())
    recs = sorted((doc_paths(D).recipe / "loops").glob("*.yaml"))
    assert len(recs) == 2
    steps = by_id()
    for rec_file, name in zip(recs, ("acme", "health")):
        rec = yaml.safe_load(rec_file.read_text())
        assert rec["extra"] == {"branch": "s001", "version": name}
        assert steps[rec["start"]].action == "revise" and steps[rec["start"]].extra["version"] == name
        assert out["versions"][name] == rec["best"] == branches.head_step(D, name)
        for s in steps.values():
            if s.extra.get("loop") == rec["id"]:
                assert s.extra["branch"] == "s001" and s.extra["version"] == name
    assert get_current(D) == out["versions"]["acme"]


def test_new_step_after_head_moves_head(doc, picks):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none"), backend())
    ph, dk = out["versions"]["health"], out["versions"]["acme"]
    st = Step(id="s050", after=ph, action="revise", body="Shorter.", path=new_step_path(D, "s050", "revise"))
    save_step(st)
    assert branches.head_step(D, "health") == ph            # saved, not run: the head stays on the text it has
    run_step(D, "s050", backend())
    assert branches.head_step(D, "health") == "s050"
    assert branches.head_step(D, "acme") == dk
    side = Step(id="s051", after="s001", action="revise", body="Other.", path=new_step_path(D, "s051", "revise"))
    save_step(side)
    run_step(D, "s051", backend())
    assert branches.head_step(D, "health") == "s050" and branches.head_step(D, "acme") == dk


def test_judge_pick_three_versions_two_calls(doc, picks):
    versions = [V("a", "A", "Plain cut."), V("b", "B", "Cut with WIN."), V("c", "C", "Another cut.")]
    plan = branches.plan_branch(D, "s001", versions, then="none", pick="judge")
    be = backend(winners=("WIN",))
    out = branches.run_branch(D, plan, be)
    judges = [s for s in list_steps(D) if s.action == "judge"]
    assert len(judges) == 2
    assert sum(1 for c in be.calls if c[0].startswith("# Judge")) == 4
    first, second = judges
    assert first.after == out["versions"]["b"] and first.against == out["versions"]["a"]
    assert second.after == out["versions"]["c"] and second.against == out["versions"]["b"]
    assert first.extra["rubric"] == "blog-post" and first.extra["branch"] == "s001"
    assert read_verdict(D, first.id)["candidate_wins"] is True
    assert out["picked"] == "b" and get_current(D) == out["versions"]["b"]
    # the judge steps do not move the heads; losers stay
    assert {n: branches.head_step(D, n) for n in "abc"} == out["versions"]


def test_chris_pick_runs_nothing(doc, picks):
    plan = branches.plan_branch(D, "s001", two(), then="none", pick="chris")
    out = branches.run_branch(D, plan, backend())
    assert not any(s.action == "judge" for s in list_steps(D))
    assert out["picked"] is None and get_current(D) == out["versions"]["acme"]


def picked():
    return {n: h.get("picked") for n, h in branches.heads(D).items()}


def test_no_pick_leaves_every_version_unmarked(doc, picks):
    branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none", pick="chris"), backend())
    assert picked() == {"acme": None, "health": None}
    assert all("picked" not in h for h in branches.heads(D).values())


def test_pick_head_marks_the_others_not_picked(doc, picks):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none"), backend())
    assert branches.pick_head(D, "health") == out["versions"]["health"]
    assert picked() == {"acme": False, "health": True}
    assert get_current(D) == out["versions"]["health"]                   # Task 8: a pick moves main, and you are on it
    branches.pick_head(D, "acme")                                 # a pick can change
    assert picked() == {"acme": True, "health": False}
    with pytest.raises(ValueError):
        branches.pick_head(D, "nobody")
    # a step run after the picked head moves the head and keeps the pick
    run_step(D, _add_after(out["versions"]["acme"]), backend())
    assert picked() == {"acme": True, "health": False}


def _add_after(after):
    from dockitchen.engine.steps import next_step_id
    sid = next_step_id(D)
    save_step(Step(id=sid, after=after, action="revise", scope="document", body="More.\n",
                   persona="writers/acme-writer", path=new_step_path(D, sid, "more")))
    return sid


def test_a_pick_is_per_branch(doc, picks):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none"), backend())
    more = [V("short", "Short", "Shorter."), V("long", "Long", "Longer.")]
    branches.run_branch(D, branches.plan_branch(D, out["versions"]["health"], more, then="none"), backend())
    branches.pick_head(D, "short")
    assert picked() == {"acme": None, "health": None, "short": True, "long": False}


def test_judge_pick_is_recorded(doc, picks):
    versions = [V("a", "A", "Plain cut."), V("b", "B", "Cut with WIN."), V("c", "C", "Another cut.")]
    out = branches.run_branch(D, branches.plan_branch(D, "s001", versions, then="none", pick="judge"),
                              backend(winners=("WIN",)))
    assert out["picked"] == "b" and picked() == {"a": False, "b": True, "c": False}


def test_deleting_the_picked_version_clears_not_picked(doc, picks):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none"), backend())
    branches.pick_head(D, "health")
    delete_step(D, out["versions"]["health"])
    branches.repair_heads(D)
    assert "health" not in branches.heads(D) and "picked" not in branches.heads(D)["acme"]


def test_repair_heads_after_prune(doc, picks):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two()), backend())
    steps = by_id()
    ap = out["versions"]["health"]
    review = steps[ap].after
    delete_step(D, ap)
    branches.repair_heads(D)
    assert branches.head_step(D, "health") == review
    assert branches.head_step(D, "acme") == out["versions"]["acme"]
    version = steps[review].after
    for sid in (review, version):
        delete_step(D, sid)
    branches.repair_heads(D)
    assert "health" not in branches.heads(D) and "acme" in branches.heads(D)


def test_plan_refuses_a_name_that_is_already_a_head(doc, picks):
    branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none"), backend())
    with pytest.raises(ValueError, match="health"):
        branches.plan_branch(D, "s001", [V("other", "O", "x"), V("health", "P", "y")])


def test_branch_from_a_head_leaves_that_head(doc, picks):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none"), backend())
    ph = out["versions"]["health"]
    plan = branches.plan_branch(D, ph, [V("short", "Short", "Shorter."), V("long", "Long", "Longer.")], then="none")
    again = branches.run_branch(D, plan, backend())
    assert again["error"] is None
    assert branches.head_step(D, "health") == ph
    assert branches.head_step(D, "short") == again["versions"]["short"]


def test_ceiling_stops_before_a_version(doc, picks):
    plan = branches.plan_branch(D, "s001", two())
    plan.ceiling = 6                     # one version's review round is 1 + 3 + 1 + 1 = 6; the second would pass it
    out = branches.run_branch(D, plan, backend())
    assert out["error"] == "ceiling" and list(out["versions"]) == ["acme"]
    assert set(branches.heads(D)) == {"acme"}
    assert not any(s.extra.get("version") == "health" for s in list_steps(D))
    assert get_current(D) == out["versions"]["acme"]


def test_ceiling_stops_before_the_judge(doc, picks):
    three = [V("a", "A", "x"), V("b", "B", "y WIN"), V("c", "C", "z")]
    plan = branches.plan_branch(D, "s001", three, then="none", pick="judge")
    plan.ceiling = 4                     # 3 revises spent; the knockout's 4 calls would pass it
    out = branches.run_branch(D, plan, backend(winners=("WIN",)))
    assert out["error"] == "ceiling" and out["picked"] is None and len(out["versions"]) == 3
    assert not any(s.action == "judge" for s in list_steps(D))
    assert get_current(D) == out["versions"]["a"]


@pytest.fixture
def voice(doc):
    w = doc_paths(D).root.parent / "personas" / "writers"
    shutil.copytree(w / "acme-writer", w / "health-voice")
    return "writers/health-voice"


def _voiced(voice):
    return [V("acme", "Acme", "Cut for data teams."),
            V("health", "Health", "Cut for health.", voice=voice)]


def test_voice_carries_to_the_review_rounds_apply(doc, picks, voice):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", _voiced(voice)), backend())
    steps = by_id()
    for name, want in (("health", voice), ("acme", "writers/acme-writer")):
        writing = [s for s in steps.values()
                   if s.extra.get("version") == name and s.action in ("revise", "apply-review")]
        assert len(writing) == 2 and all(s.persona == want for s in writing)
    assert steps[out["versions"]["health"]].persona == voice


def test_voice_carries_to_the_loops_applies(doc, picks, voice):
    then = {"action": "loop", "until": "no_high_points", "max_rounds": 2}
    branches.run_branch(D, branches.plan_branch(D, "s001", _voiced(voice), then=then), backend())
    applies = [s for s in list_steps(D) if s.extra.get("version") == "health" and s.action == "apply-review"]
    assert applies and all(s.persona == voice for s in applies)
    others = [s for s in list_steps(D) if s.extra.get("version") == "acme" and s.action == "apply-review"]
    assert others and all(s.persona == "writers/acme-writer" for s in others)


def test_side_steps_do_not_move_heads(doc, picks):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none"), backend())
    ph = out["versions"]["health"]
    side = [Step(id="s060", after=ph, action="judge", against=out["versions"]["acme"],
                 extra={"rubric": "blog-post"}, path=new_step_path(D, "s060", "judge")),
            Step(id="s061", after=ph, action="score", extra={"rubric": "blog-post"},
                 path=new_step_path(D, "s061", "score")),
            Step(id="s062", after=ph, action="review", reviewers=["sapling"],
                 path=new_step_path(D, "s062", "review")),
            Step(id="s064", after=ph, action="publish", publisher="site_draft", extra={"head": "health"},
                 path=new_step_path(D, "s064", "publish"))]
    for st in side:
        save_step(st)
        assert branches.head_step(D, "health") == ph
    save_step(Step(id="s063", after=ph, action="review", reviewers=REVIEWERS,
                   path=new_step_path(D, "s063", "review")))
    run_step(D, "s063", backend())
    assert branches.head_step(D, "health") == "s063"


# -- the heads invariant (final fix wave, item 2): a head is on the newest step of its version that has run ---------

def test_keep_edit_of_a_child_does_not_move_the_head(doc, picks):
    from dockitchen.engine import replay
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none"), backend())
    ph = out["versions"]["health"]
    save_step(Step(id="s050", after=ph, action="edit", scope="paragraph", target="p1", base="old text",
                   body="Hand edit.\n", path=new_step_path(D, "s050", "edit")))
    replay.keep_edit(D, "s050")                            # re-pins base and re-saves the step
    replay.retarget(D, "s050", "p1")                       # re-saves it again
    assert branches.head_step(D, "health") == ph


def test_a_step_that_stops_leaves_the_head(doc, picks):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none"), backend())
    ph = out["versions"]["health"]
    save_step(Step(id="s050", after=ph, action="revise", body="Shorter.", path=new_step_path(D, "s050", "revise")))
    from dockitchen.backends.fake import FakeBackend
    res = run_step(D, "s050", FakeBackend(lambda s, u, m: "<text>no closing tag"))
    assert res.stop is not None
    assert branches.head_step(D, "health") == ph
    run_step(D, "s050", backend())                          # the first good run moves it
    assert branches.head_step(D, "health") == "s050"
    pin = branches.pin_head
    pin(D, "health", ph)
    run_step(D, "s050", backend(), fresh=True)              # a rerun never does
    assert branches.head_step(D, "health") == ph


def test_pin_head_refuses_a_step_off_its_version(doc, picks):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none"), backend())
    with pytest.raises(ValueError, match="not"):
        branches.pin_head(D, "health", out["versions"]["acme"])
    with pytest.raises(ValueError):
        branches.pin_head(D, "health", "s001")
    assert branches.head_step(D, "health") == out["versions"]["health"]


# -- slugs (final fix wave, item 4) and names (M1) -----------------------------------------------------------------

def test_a_second_branch_from_a_head_does_not_reuse_the_doc_slug(doc, picks):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none"), backend())
    plan = branches.plan_branch(D, out["versions"]["health"],
                                [V("short", "Short", "Shorter."), V("long", "Long", "Longer.")], then="none")
    branches.run_branch(D, plan, backend())
    slugs = {n: h["slug"] for n, h in branches.heads(D).items()}
    assert slugs == {"acme": D, "health": f"{D}-health", "short": f"{D}-short", "long": f"{D}-long"}
    assert len(set(slugs.values())) == 4


def test_plan_refuses_a_version_whose_slug_is_taken(doc, picks):
    branches._write_heads(D, {"old": {"step": "s001", "label": "Old", "slug": f"{D}-health", "trail": ["s001"]}})
    with pytest.raises(ValueError, match=f"slug {D}-health"):
        branches.plan_branch(D, "s001", two())


def test_plan_refuses_a_name_that_looks_like_a_step(doc):
    for bad in ("s003", "s120", "seed"):
        with pytest.raises(ValueError, match="step"):
            branches.plan_branch(D, "s001", [V(bad, "X", "x"), V("other", "O", "y")])
    branches.plan_branch(D, "s001", [V("s3-cut", "X", "x"), V("seedling", "O", "y")])


# -- a branch that stops mid-run (final fix wave, item 5) -----------------------------------------------------------

def _stops_on(instr):
    """backend() whose writer returns broken output for the revise carrying `instr`."""
    be = backend()
    real = be._responses

    def answer(system, user, model):
        if user.startswith("Revise one part") and instr in user:
            return "<text>no closing tag"
        return real(system, user, model)

    be._responses = answer
    return be


def test_run_branch_mid_run_failure_keeps_made_versions_and_resumes(doc, picks):
    plan = branches.plan_branch(D, "s001", two(), then="none")
    out = branches.run_branch(D, plan, _stops_on("health commercial"))
    assert out["error"] and "stopped" in out["error"]
    dk = out["versions"]["acme"]
    assert list(out["versions"]) == ["acme"] and set(branches.heads(D)) == {"acme"}
    assert get_current(D) == dk
    stuck = [s for s in list_steps(D) if s.extra.get("version") == "health"]
    assert len(stuck) == 1 and latest_document(D, stuck[0].id) is None
    # a plain plan refuses the name; a resumed plan of the same branch takes it, and makes only what is missing
    with pytest.raises(ValueError, match="already a head"):
        branches.plan_branch(D, "s001", two(), then="none")
    again = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none", resume=True), backend(),
                                resume=True)
    assert again["error"] is None and again["versions"] == {"acme": dk, "health": stuck[0].id}
    assert len([s for s in list_steps(D) if s.extra.get("branch") == "s001"]) == 2     # no second version step
    hs = branches.heads(D)
    assert hs["acme"]["slug"] == D and hs["health"]["slug"] == f"{D}-health"
    assert hs["health"]["step"] == stuck[0].id and get_current(D) == dk


# -- resume finishes a made version's unfinished `then` (targeted fix round, C) --------------------------------------

def _reviewer_down_once():
    """backend() whose reviewers raise the first time they read the health version."""
    be = backend()
    real = be._responses
    hit = []

    def answer(system, user, model):
        if system.startswith("# Reviewer") and "health commercial" in user and not hit:
            hit.append(1)
            raise RuntimeError("reviewer down")
        return real(system, user, model)

    be._responses = answer
    return be


def test_resume_finishes_a_versions_review_round_that_stopped(doc, picks):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two()), _reviewer_down_once())
    assert out["error"] and "reviewer down" in out["error"]
    dk, root = out["versions"]["acme"], out["versions"]["health"]
    assert by_id()[dk].action == "apply-review" and by_id()[root].action == "revise"
    assert branches.heads(D)["health"]["step"] == root              # made, its review round not run
    again = branches.run_branch(D, branches.plan_branch(D, "s001", two(), resume=True), backend(), resume=True)
    assert again["error"] is None, again
    steps = by_id()
    ap = steps[again["versions"]["health"]]
    assert ap.action == "apply-review" and ap.extra == {"branch": "s001", "version": "health", "placeholders": True, "whole_code": True,
                                                 "voice_from": "workspace"}
    rv = steps[ap.after]
    assert rv.action == "review" and rv.after == root and latest_document(D, ap.id) is not None
    assert len([s for s in steps.values() if s.action == "review" and s.extra.get("version") == "health"]) == 1
    h = branches.heads(D)["health"]
    assert h["step"] == ap.id and h["trail"] == [root, rv.id, ap.id]
    assert again["versions"]["acme"] == dk and branches.heads(D)["acme"]["step"] == dk
    assert len([s for s in steps.values() if s.extra.get("version") == "acme"]) == 3     # nothing made twice


def test_resume_runs_the_meta_and_apply_a_stop_left_out(doc, picks, monkeypatch):
    from dockitchen import meta_review
    real = meta_review.pick
    calls = []

    def pick(d, s, backend=None):
        calls.append(s)
        if len(calls) == 2:
            raise RuntimeError("meta down")
        return real(d, s, backend=backend)

    monkeypatch.setattr(meta_review, "pick", pick)
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two()), backend())
    assert out["error"] and "meta down" in out["error"]
    root = out["versions"]["health"]
    assert branches.heads(D)["health"]["step"] == root
    again = branches.run_branch(D, branches.plan_branch(D, "s001", two(), resume=True), backend(), resume=True)
    assert again["error"] is None, again
    steps = by_id()
    ap = steps[again["versions"]["health"]]
    assert ap.action == "apply-review" and steps[ap.after].id == calls[1] == calls[2] and steps[ap.after].after == root
    assert branches.heads(D)["health"]["step"] == ap.id
    # a third run has nothing left to do: no step is added
    n = len(steps)
    third = branches.run_branch(D, branches.plan_branch(D, "s001", two(), resume=True), backend(), resume=True)
    assert third["error"] is None and third["versions"] == again["versions"] and len(by_id()) == n


def test_resume_fails_again_when_the_step_fails_again(doc, picks):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two()), _reviewer_down_once())
    assert out["error"]
    again = branches.run_branch(D, branches.plan_branch(D, "s001", two(), resume=True), _reviewer_down_once(),
                                resume=True)
    assert again["error"] and "reviewer down" in again["error"]     # never a success with the review not run
    assert branches.heads(D)["health"]["step"] == out["versions"]["health"]


def test_resume_runs_a_versions_loop_that_stopped(doc, picks):
    then = {"action": "loop", "until": "no_high_points", "max_rounds": 1}
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then=then), _reviewer_down_once())
    assert out["error"] and "loop" in out["error"]
    root = out["versions"]["health"]
    again = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then=then, resume=True), backend(),
                                resume=True)
    assert again["error"] is None, again
    recs = [yaml.safe_load(f.read_text()) for f in sorted((doc_paths(D).recipe / "loops").glob("*.yaml"))]
    mine = [r for r in recs if (r.get("extra") or {}).get("version") == "health"]
    # the loop is finished under its own id (2026-12-10): one record, no longer an error, and no review left unrun
    assert len(mine) == 1 and mine[0]["stopped"] != "error" and mine[0]["start"] == root
    assert again["versions"]["health"] == mine[0]["best"] == branches.heads(D)["health"]["step"]
    assert _unrun() == []
    n = len(by_id())
    third = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then=then, resume=True), backend(),
                                resume=True)
    assert third["error"] is None and len(by_id()) == n


# -- resume decides "finished" from a version's steps, never from where its head is (fix 2026-12-10) ----------------

def _down(nth, also=None):
    """backend() whose reviewers raise once, on the nth review pass (3 reviewer calls each) over the health version."""
    be = backend()
    real = be._responses
    n, hit = [0], []

    def answer(system, user, model):
        if system.startswith("# Reviewer") and "health commercial" in user:
            n[0] += 1
            if (n[0] - 1) // 3 + 1 == nth and not hit:
                hit.append(1)
                raise RuntimeError("reviewer down")
        return real(system, user, model)

    be._responses = answer
    return be


def _unrun(name="health"):
    from dockitchen.engine.store import latest_run
    return [(s.id, s.action) for s in by_id().values() if s.extra.get("version") == name
            and latest_run(D, s.id) is None]


def _loop_recs(name="health"):
    recs = [yaml.safe_load(f.read_text()) for f in sorted((doc_paths(D).recipe / "loops").glob("*.yaml"))]
    return [r for r in recs if (r.get("extra") or {}).get("version") == name]


def _resume(then=None, be=None, ceiling=None):
    plan = branches.plan_branch(D, "s001", two(), then=then, resume=True)
    if ceiling is not None:
        plan.ceiling = ceiling
    return branches.run_branch(D, plan, be or backend(), resume=True)


def test_resume_after_the_stopped_review_was_rerun_by_hand(doc, picks):
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two()), _down(1))
    assert out["error"]
    root = out["versions"]["health"]
    rv = next(s for s in by_id().values() if s.action == "review" and s.extra.get("version") == "health")
    run_step(D, rv.id, backend())                       # the stopped review step, rerun by hand
    assert branches.heads(D)["health"]["step"] == rv.id  # which moved the head onto it
    n = picks["n"]
    again = _resume()
    assert again["error"] is None, again
    ap = by_id()[again["versions"]["health"]]
    assert ap.action == "apply-review" and ap.after == rv.id and picks["n"] == n + 1
    h = branches.heads(D)["health"]
    assert h["step"] == ap.id and h["trail"] == [root, rv.id, ap.id]
    assert _unrun() == []


def test_a_resume_that_fails_again_never_leaves_the_head_on_a_review(doc, picks, monkeypatch):
    from dockitchen import meta_review
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two()), _down(1))
    root = out["versions"]["health"]
    rv = next(s for s in by_id().values() if s.action == "review" and s.extra.get("version") == "health")
    run_step(D, rv.id, backend())

    def boom(d, s, backend=None):
        raise RuntimeError("meta down")

    monkeypatch.setattr(meta_review, "pick", boom)
    again = _resume()
    assert again["error"] and "meta down" in again["error"]
    assert again["versions"]["health"] == root and branches.heads(D)["health"]["step"] == root


def test_resume_runs_a_loops_closing_check_that_stopped(doc, picks):
    then = {"action": "loop", "until": "no_high_points", "max_rounds": 1}
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then=then), _down(2))
    assert out["error"] and _unrun() and _loop_recs()[0].get("check") is None
    again = _resume(then)
    assert again["error"] is None, again
    assert _unrun() == []                                # the closing check ran: no step of the version is unrun
    recs = _loop_recs()
    assert len(recs) == 1 and recs[0]["stopped"] != "error" and recs[0]["error"] is None
    assert recs[0]["check"]["value"] is not None and len(recs[0]["rounds"]) == 1
    assert again["versions"]["health"] == recs[0]["best"] == branches.heads(D)["health"]["step"]
    reviews = [s for s in by_id().values() if s.action == "review" and s.extra.get("version") == "health"]
    assert len(reviews) == 2                             # the round's review and the one closing check, none twice
    n = len(by_id())
    third = _resume(then)
    assert third["error"] is None and len(by_id()) == n


def test_resume_goes_on_with_a_loops_round_that_stopped(doc, picks):
    then = {"action": "loop", "until": "no_high_points", "max_rounds": 2}
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then=then), _down(2))
    assert out["error"]
    again = _resume(then)
    assert again["error"] is None, again
    assert _unrun() == []
    recs = _loop_recs()
    assert len(recs) == 1 and recs[0]["stopped"] != "error" and len(recs[0]["rounds"]) == 2
    assert recs[0]["calls"] <= recs[0]["ceiling"]
    assert again["versions"]["health"] == recs[0]["best"] == branches.heads(D)["health"]["step"]


def test_resume_reruns_a_loops_measure_that_stopped_and_rolls_a_worse_round_back(doc, picks):
    """score target: the last round's score step errored. The resume scores that round; it is worse, so the version
    ends on the step before it."""
    be = backend(bonus={"health commercial": 2})
    real = be._responses
    scored, hit = [0], []

    def answer(system, user, model):
        if system.startswith("# Scorer") and "health" in user:
            scored[0] += 1
            if scored[0] == 2 and not hit:              # the start scored; round 1's version does not
                hit.append(1)
                raise RuntimeError("scorer down")
        if "The points the author picked" in user and "health commercial" in user:
            document = _between(user, "<document>\n", "</document>")
            return "<text>\n" + document.replace("health commercial", "health business") + "</text>\nApplied."
        return real(system, user, model)

    be._responses = answer
    then = {"action": "loop", "until": "score>=30", "max_rounds": 1}
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then=then), be)
    assert out["error"] and "scorer down" in out["error"]
    root = out["versions"]["health"]
    again = _resume(then, be)
    assert again["error"] is None, again
    assert _unrun() == []
    recs = _loop_recs()
    assert len(recs) == 1 and recs[0]["stopped"] == "worse" and recs[0]["rounds"][0]["value"] == 20
    assert recs[0]["before"] == 22 and recs[0]["rounds"][0]["measure"]
    assert again["versions"]["health"] == root == branches.heads(D)["health"]["step"]


def test_resume_measures_a_round_sapling_did_not_score_and_rolls_a_worse_round_back(doc, picks, sap, monkeypatch):
    """ai_score target: Sapling did not answer for the last round's version, so the loop errored with that measure
    step run but without a score. The resume measures it; it is worse, so the version ends on the step before it."""
    from dockitchen.engine import sapling
    sap["scores"] = [0.5, 0.7]                          # a round makes the AI score worse
    real, down = sapling._post, [True]

    def post(text, key, url, timeout=60):
        if down[0] and "health commercial" in text and "came first and the team saw it" in text:
            raise ValueError("not JSON")
        return real(text, key, url, timeout)

    monkeypatch.setattr(sapling, "_post", post)
    then = {"action": "loop", "until": "ai_score<0.1", "max_rounds": 1}
    out = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then=then), backend())
    assert out["error"] and "did not score" in out["error"]
    root = out["versions"]["health"]
    assert _resume(then)["error"]                       # Sapling still down: an error again, never a success
    down[0] = False
    again = _resume(then)
    assert again["error"] is None, again
    recs = _loop_recs()
    assert len(recs) == 1 and recs[0]["stopped"] == "worse" and recs[0]["rounds"][0]["value"] == 0.7
    assert again["versions"]["health"] == root == branches.heads(D)["health"]["step"]
    measures = [s for s in by_id().values() if s.extra.get("version") == "health" and s.reviewers == ["sapling"]]
    assert len(measures) == 2                            # the start's and round 1's: none made twice


def test_resume_counts_what_already_ran_against_the_ceiling(doc, picks):
    plan = branches.plan_branch(D, "s001", two())
    assert plan.ceiling == 12
    out = branches.run_branch(D, plan, _down(1))
    assert out["error"]                                  # 7 spent: acme 6 and health's revise
    short = _resume(ceiling=11)                          # health's review round needs 5 more
    assert short["error"] == "ceiling" and len(_unrun()) == 1
    assert branches.heads(D)["health"]["step"] == out["versions"]["health"]
    again = _resume(ceiling=12)
    assert again["error"] is None and _unrun() == []


def test_resume_reuses_a_judge_step_that_stopped(doc, picks):
    be = backend(judge_fails=True)
    plan = branches.plan_branch(D, "s001", two(), then="none", pick="judge")
    out = branches.run_branch(D, plan, be)
    assert out["error"] and out["picked"] is None
    again = branches.run_branch(D, branches.plan_branch(D, "s001", two(), then="none", pick="judge", resume=True),
                                backend(winners=("health",)), resume=True)
    assert again["error"] is None and again["picked"] == "health", again
    assert len([s for s in by_id().values() if s.action == "judge"]) == 1
    assert branches.unfinished(D, branches.plan_branch(D, "s001", two(), then="none", pick="judge",
                                                       resume=True)) is False


# -- short version names (Chris, 2026-12-10: a long label made a 90-character name and slug) -----------------------

def test_plan_refuses_a_long_version_name(doc):
    long = "the-six-seinfeld-quotes-about-data-teams-that-describe-teams-who-do-care-about-data-quality"
    with pytest.raises(ValueError, match="version names are short handles, at most 24 characters; the label can be long"):
        branches.plan_branch(D, "s001", [V(long, "The six Seinfeld quotes", "x"), V("other", "O", "y")])
    with pytest.raises(ValueError, match="at most 24"):
        branches.plan_branch(D, "s001", [V("a" * 25, "A", "x"), V("other", "O", "y")])
    p = branches.plan_branch(D, "s001", [V("a" * 24, "A long label " * 10, "x"), V("six-seinfeld-quotes", "S", "y")])
    assert p.versions[0].label.startswith("A long label")


def test_slugs_stay_short_with_short_names(doc, picks):
    plan = branches.plan_branch(D, "s001", [V("six-seinfeld-quotes", "The six Seinfeld quotes about data teams that "
                                              "describe teams who do care about data quality", "x"),
                                            V("a" * 24, "Other", "y")], then="none")
    assert plan.slugs == {"six-seinfeld-quotes": D, "a" * 24: f"{D}-{'a' * 24}"}
    assert all(len(s) <= len(D) + 1 + branches.MAX_NAME for s in plan.slugs.values())


def test_human_pick_runs_nothing_and_chris_is_the_old_name(doc, picks):
    """Task 11b: `human` is the keyword; `chris` is read forever as an alias and nothing new is written as `chris`."""
    assert branches.plan_branch(D, "s001", two(), then="none", pick="human").pick == "human"
    assert branches.plan_branch(D, "s001", two(), then="none", pick="chris").pick == "human"
    with pytest.raises(ValueError, match="pick must be human or judge"):
        branches.plan_branch(D, "s001", two(), then="none", pick="nobody")


def test_template_pick_check_accepts_human_and_the_old_alias(monkeypatch):
    from dockitchen.engine import template_cli as tc
    monkeypatch.setattr(tc.tl, "reviewer_choices", lambda: [])
    assert tc._check_step_settings({"s": {"pick": "human"}}) == []
    assert tc._check_step_settings({"s": {"pick": "chris"}}) == []
    assert tc._check_step_settings({"s": {"pick": "x"}}) == ["step s: pick must be human or judge"]


def test_branch_cli_pick_accepts_the_old_name_but_never_shows_it(capsys):
    from dockitchen.engine import cli
    assert cli._pick_arg("chris") == "human" and cli._parser().parse_args(["branch", "d", "s001", "--pick", "chris"]).pick == "human" and cli._pick_arg("human") == "human" and cli._pick_arg("judge") == "judge"
    with pytest.raises(SystemExit):
        cli._parser().parse_args(["branch", "d", "s001", "--pick", "nobody"])
    assert "chris" not in capsys.readouterr().err
