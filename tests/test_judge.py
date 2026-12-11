import shutil
from pathlib import Path

import pytest

from dockitchen.backends.fake import FakeBackend
from dockitchen.engine.config import doc_paths
from dockitchen.engine.replay import model_calls
from dockitchen.engine.runner import read_verdict, run_step, step_inputs
from dockitchen.engine.steps import Step, new_step_path, save_step
from dockitchen.engine.store import commit_run, new_run
from engine_helpers import PERSONAS

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)
INC = "<!-- t -->\n# A post\n\n<!-- p:p1 -->\nIncumbent words.\n"
CAND = "<!-- t -->\n# A post\n\n<!-- p:p1 -->\nCandidate words.\n"


def add(doc, id, body="", **kw):
    st = Step(id=id, body=body, path=new_step_path(doc, id, kw["action"]), **kw)
    save_step(st)
    return st


def committed(doc, id, text):
    run = new_run(doc, id)
    (run / "document.md").write_text(text)
    commit_run(doc, id, run, {})


def rep(winner, body=""):
    return f"<text>\nWinner: {winner}\n{body}</text>"


@pytest.fixture
def doc(tmp_doc, tmp_path):
    shutil.copytree(PERSONAS, tmp_path / "personas")
    doc_paths(tmp_doc).state_file.write_text(
        "default_model: claude-sonnet-5-5\njudge_model: claude-opus-5-5\n")
    add(tmp_doc, "s001", after="seed", action="draft")
    committed(tmp_doc, "s001", INC)
    add(tmp_doc, "s002", after="s001", action="revise")
    committed(tmp_doc, "s002", CAND)
    add(tmp_doc, "s003", after="s002", action="judge", against="s001",
        extra={"rubric": "blog-post"})
    return tmp_doc


def test_judge_candidate_wins_only_when_both_orders_agree(doc):
    be = FakeBackend([rep("B", "Thesis: B | It is sharper.\nReason: Clear.\n"), rep("a")])
    r = run_step(doc, "s003", be)
    assert r.stop is None and r.calls == 2
    v = read_verdict(doc, "s003")
    assert v["candidate_wins"] is True and v["against"] == "s001" and v["candidate"] == "s002"
    assert [c["order"] for c in v["calls"]] == ["incumbent-first", "candidate-first"]
    assert v["calls"][0]["maps_to"] == "candidate" and v["calls"][0]["winner"] == "B"
    assert v["calls"][0]["criteria"] == {"Thesis": "B"} and v["calls"][0]["reasons"] == ["Clear."]
    assert (r.run_dir / "document.md").read_text() == CAND


def test_judge_disagreement_goes_to_incumbent(doc):
    run_step(doc, "s003", FakeBackend([rep("B"), rep("B")]))
    assert read_verdict(doc, "s003")["candidate_wins"] is False


def test_judge_tie_goes_to_incumbent(doc):
    run_step(doc, "s003", FakeBackend([rep("tie"), rep("A")]))
    assert read_verdict(doc, "s003")["candidate_wins"] is False
    run_step(doc, "s003", FakeBackend([rep("B"), rep("tie")]))
    assert read_verdict(doc, "s003")["candidate_wins"] is False


def test_judge_prompt_orders_are_swapped(doc):
    be = FakeBackend([rep("tie"), rep("tie")])
    run_step(doc, "s003", be)
    (s1, u1, m1), (s2, u2, m2) = be.calls
    assert "If you are unsure" in s1 and m1 == "claude-opus-5-5"
    a1 = u1.split("<version-a>")[1].split("</version-a>")[0]
    b1 = u1.split("<version-b>")[1].split("</version-b>")[0]
    a2 = u2.split("<version-a>")[1].split("</version-a>")[0]
    assert "Incumbent" in a1 and "Candidate" in b1 and "Candidate" in a2
    assert "<!--" not in u1 and "## Thesis" in u1


def test_judge_malformed_reply_is_output_error(doc):
    be = FakeBackend([rep("A"), "<text>\nBoth are good.\n</text>"])
    r = run_step(doc, "s003", be)
    assert r.stop.reason == "output-error" and "Winner" in r.stop.detail
    out = (r.run_dir / "output.md").read_text()
    assert "Winner: A" in out and "Both are good." in out
    assert read_verdict(doc, "s003") is None


def test_judge_bad_winner_value_is_output_error(doc):
    r = run_step(doc, "s003", FakeBackend([rep("maybe"), rep("A")]))
    assert r.stop.reason == "output-error"


def test_judge_line_reason_with_quotes_and_pipe(doc):
    body = 'Thesis: B | It says "the claim" | then proves it.\nReason: "Quoted" | piped.\n'
    run_step(doc, "s003", FakeBackend([rep("b", body), rep("A")]))
    c = read_verdict(doc, "s003")["calls"][0]
    assert c["winner"] == "B" and c["criteria"] == {"Thesis": "B"}
    assert c["reasons"] == ['"Quoted" | piped.']


def test_judge_yaml_fallback(doc):
    y = "<text>\nwinner: B\ncriteria: {Thesis: B}\nreasons: [sharper]\n</text>"
    y2 = "<text>\nwinner: A\n</text>"
    run_step(doc, "s003", FakeBackend([y, y2]))
    v = read_verdict(doc, "s003")
    assert v["candidate_wins"] is True and v["calls"][0]["reasons"] == ["sharper"]


def test_judge_inputs_hash_rubric_persona_and_against(doc):
    base = step_inputs(doc, "s003")
    assert {"persona:rubrics/blog-post", "persona:judges/judge", "against", "judge_model"} <= set(base)
    committed(doc, "s001", INC + "\nMore.\n")
    assert step_inputs(doc, "s003")["against"] != base["against"]


def test_judge_counts_two_calls():
    assert model_calls(Step(id="s9", after="s8", action="judge", path=Path("x"))) == 2


# -- final review: tolerant Winner lines ---------------------------------------

@pytest.mark.parametrize("line", ["**Winner:** B", "**Winner**: B", "Winner: B.",
                                  "Winner: Version B", "## Winner: B", "- Winner: **B**"])
def test_winner_line_markdown_shapes(doc, line):
    be = FakeBackend([f"<text>\n{line}\nReason: x\n</text>",
                      "<text>\n**Winner:** Version A.\n</text>"])
    r = run_step(doc, "s003", be)
    assert r.stop is None, r.stop
    v = read_verdict(doc, "s003")
    assert v["calls"][0]["winner"] == "B" and v["candidate_wins"] is True


def test_winner_a_tie_is_a_tie():
    from dockitchen.engine.runner import _side
    assert _side("a tie") == "tie" and _side("It is a tie.") == "tie"
    assert _side("Version A") == "A" and _side("Neither") is None
