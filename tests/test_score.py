import shutil

import pytest
import yaml

from dockitchen.backends.fake import FakeBackend
from dockitchen.engine.config import doc_paths
from dockitchen.engine.runner import read_scores, run_step, step_inputs
from dockitchen.engine.steps import Step, new_step_path, save_step
from dockitchen.engine.store import commit_run, new_run
from engine_helpers import PERSONAS

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)
DOC = "<!-- t -->\n# A post\n\n<!-- p:p1 -->\nOne paragraph.\n"
NAMES = ["Thesis", "Evidence", "Hook", "Ending", "Fairness", "Voice", "Craft"]


def reply(scores=None, drop=None, lower=False):
    scores = scores or {n: 3 for n in NAMES}
    lines = [f'{(n.lower() if lower else n)}: {{score: {s}, why: "quote"}}'
             for n, s in scores.items() if n != drop]
    return "<text>\n" + "\n".join(lines) + "\n</text>"


def lines_reply(scores=None, why="plain"):
    scores = scores or {n: 3 for n in NAMES}
    return "<text>\n" + "\n".join(f"{n}: {s} | {why}" for n, s in scores.items()) + "\n</text>"


def add(doc, id, body="", **kw):
    st = Step(id=id, body=body, path=new_step_path(doc, id, kw["action"]), **kw)
    save_step(st)
    return st


@pytest.fixture
def doc(tmp_doc, tmp_path):
    shutil.copytree(PERSONAS, tmp_path / "personas")
    doc_paths(tmp_doc).state_file.write_text(
        "default_model: claude-sonnet-5-5\njudge_model: claude-opus-5-5\n")
    add(tmp_doc, "s001", after="seed", action="draft")
    run = new_run(tmp_doc, "s001")
    (run / "document.md").write_text(DOC)
    commit_run(tmp_doc, "s001", run, {})
    add(tmp_doc, "s002", after="s001", action="score", extra={"rubric": "blog-post"})
    return tmp_doc


def test_score_writes_scores_yaml_with_total(doc):
    be = FakeBackend([reply({**{n: 3 for n in NAMES}, "Thesis": 5})])
    r = run_step(doc, "s002", be)
    assert r.stop is None and r.calls == 1
    s = yaml.safe_load((r.run_dir / "scores.yaml").read_text())
    assert s["total"] == 23 and s["rubric"] == "blog-post"
    assert s["criteria"]["Thesis"] == {"score": 5, "why": "quote"}
    assert (r.run_dir / "document.md").read_text() == DOC
    assert read_scores(doc, "s002")["total"] == 23
    system, user, _ = be.calls[0]
    assert "strict and fair" in system and "## Thesis" in user and "One paragraph." in user
    assert "<!--" not in user.split("<document>")[1]


def test_score_matches_names_case_insensitively(doc):
    r = run_step(doc, "s002", FakeBackend([reply(lower=True)]))
    assert r.stop is None
    assert list(read_scores(doc, "s002")["criteria"]) == NAMES


@pytest.mark.parametrize("raw,word", [
    (reply(drop="Hook"), "Hook"),
    (reply({**{n: 3 for n in NAMES}, "Voice": 6}), "Voice"),
    (reply({**{n: 3 for n in NAMES}, "Craft": 0}), "Craft"),
    ("Both are good.", "text"),
])
def test_score_missing_or_bad_criterion_is_output_error(doc, raw, word):
    r = run_step(doc, "s002", FakeBackend([raw]))
    assert r.stop and r.stop.reason == "output-error" and word in r.stop.detail
    assert (r.run_dir / "output.md").read_text() == raw
    assert read_scores(doc, "s002") is None


def test_score_uses_judge_model(doc):
    be = FakeBackend([reply()])
    run_step(doc, "s002", be)
    assert be.calls[0][2] == "claude-opus-5-5"


def test_score_falls_back_to_default_model(doc):
    doc_paths(doc).state_file.write_text("default_model: m1\n")
    be = FakeBackend([reply()])
    run_step(doc, "s002", be)
    assert be.calls[0][2] == "m1"


def test_step_model_wins(doc):
    add(doc, "s003", after="s001", action="score", model="explicit", extra={"rubric": "blog-post"})
    be = FakeBackend([reply()])
    run_step(doc, "s003", be)
    assert be.calls[0][2] == "explicit"


def test_rubric_edit_makes_score_stale(doc, tmp_path):
    run_step(doc, "s002", FakeBackend([reply()]))
    before = step_inputs(doc, "s002")
    assert "persona:rubrics/blog-post" in before and "persona:judges/scorer" in before
    f = tmp_path / "personas/rubrics/blog-post.md"
    f.write_text(f.read_text() + "\n")
    assert step_inputs(doc, "s002") != before


def test_read_scores_none_before_run(doc):
    assert read_scores(doc, "s002") is None


def test_line_format_with_quotes_colons_and_hashes_parses(doc):
    why = 'He wrote "ship it": see #3 | and more'
    r = run_step(doc, "s002", FakeBackend([lines_reply(why=why)]))
    assert r.stop is None
    s = read_scores(doc, "s002")
    assert s["total"] == 21 and s["criteria"]["Hook"]["why"] == why


def test_line_format_case_insensitive_name(doc):
    raw = lines_reply().replace("Thesis:", "THESIS:")
    assert run_step(doc, "s002", FakeBackend([raw])).stop is None


def test_line_format_score_six_fails(doc):
    raw = lines_reply({**{n: 3 for n in NAMES}, "Craft": 6})
    r = run_step(doc, "s002", FakeBackend([raw]))
    assert r.stop.reason == "output-error" and "Craft" in r.stop.detail
    assert (r.run_dir / "output.md").read_text() == raw


def test_line_format_missing_criterion_fails(doc):
    raw = lines_reply().replace("Hook: 3 | plain\n", "")
    r = run_step(doc, "s002", FakeBackend([raw]))
    assert r.stop.reason == "output-error" and "Hook" in r.stop.detail


def test_rubric_without_criteria_is_output_error(doc, tmp_path):
    (tmp_path / "personas/rubrics/empty.md").write_text("# Nothing here\n")
    add(doc, "s003", after="s001", action="score", extra={"rubric": "empty"})
    be = FakeBackend([lines_reply()])
    r = run_step(doc, "s003", be)
    assert r.stop.reason == "output-error" and "no '## ' criteria" in r.stop.detail
    assert be.calls == [] and r.calls == 0
    assert read_scores(doc, "s003") is None


def test_yaml_flow_reply_with_pipe_in_reason_still_parses(doc):
    raw = "<text>\n" + "\n".join(
        f'{n}: {{score: 3, why: "a | b"}}' for n in NAMES) + "\n</text>"
    r = run_step(doc, "s002", FakeBackend([raw]))
    assert r.stop is None and read_scores(doc, "s002")["criteria"]["Hook"]["why"] == "a | b"


def test_line_format_tolerates_leading_bullets(doc):
    raw = lines_reply().replace("Thesis:", "- Thesis:").replace("Hook:", "* Hook:")
    assert run_step(doc, "s002", FakeBackend([raw])).stop is None


# -- final review: tolerant score shapes ---------------------------------------

def test_line_format_with_bold_names(doc):
    raw = (lines_reply().replace("Thesis:", "**Thesis**:").replace("Hook:", "**Hook:**")
           .replace("Voice:", "- **Voice**:"))
    r = run_step(doc, "s002", FakeBackend([raw]))
    assert r.stop is None, r.stop
    assert list(read_scores(doc, "s002")["criteria"]) == NAMES


def test_line_format_out_of_five(doc):
    raw = lines_reply().replace("Thesis: 3 |", "Thesis: 4/5 |").replace("Hook: 3 |", "Hook: **2 / 5** |")
    r = run_step(doc, "s002", FakeBackend([raw]))
    assert r.stop is None, r.stop
    s = read_scores(doc, "s002")
    assert s["criteria"]["Thesis"]["score"] == 4 and s["criteria"]["Hook"]["score"] == 2
    assert s["total"] == 21


def test_yaml_fallback_plain_integer(doc):
    raw = "<text>\n" + "\n".join(f"{n}: 4" for n in NAMES) + "\n</text>"
    r = run_step(doc, "s002", FakeBackend([raw]))
    assert r.stop is None, r.stop
    s = read_scores(doc, "s002")
    assert s["total"] == 28 and s["criteria"]["Thesis"] == {"score": 4, "why": ""}
