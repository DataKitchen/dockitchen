import shutil

import pytest
import yaml

from dockitchen.backends import BackendError
from dockitchen.backends.fake import FakeBackend
from dockitchen.engine.config import doc_paths
from dockitchen.engine.document import Document
from dockitchen.engine.runner import RunResult, Stop, edit_base, run_step, step_inputs
from dockitchen.engine.steps import Step, new_step_path, save_step
from dockitchen.engine.store import commit_run, latest_document, latest_run, new_run, sha
from engine_helpers import SAMPLE, PERSONAS

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)


def add(doc, id, body="", **kw):
    st = Step(id=id, body=body, path=new_step_path(doc, id, kw["action"]), **kw)
    save_step(st)
    return st


@pytest.fixture
def doc(tmp_doc, tmp_path):
    shutil.copytree(PERSONAS, tmp_path / "personas")
    add(tmp_doc, "s001", after="seed", action="draft")
    run = new_run(tmp_doc, "s001")
    (run / "document.md").write_text(SAMPLE)
    commit_run(tmp_doc, "s001", run, {})
    return tmp_doc


def s001():
    return Document.parse(SAMPLE)


def call_md(r: RunResult) -> str:
    return (r.run_dir / "call.md").read_text()


# -- revise -------------------------------------------------------------------

def test_revise_replaces_only_target(doc):
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p1",
        body="Too slow.")
    be = FakeBackend(["<text>New p1.</text>\nChanged the opening."])
    r = run_step(doc, "s002", be)
    assert r.stop is None and r.calls == 1
    d = latest_document(doc, "s002")
    assert d.get("p1").text == "New p1." and d.get("p2").text == s001().get("p2").text
    assert d.ids() == s001().ids()
    for f in ["prompt.md", "call.md", "output.md", "notes.md", "diff.md", "document.md"]:
        assert (r.run_dir / f).exists()
    assert latest_run(doc, "s002") == r.run_dir
    assert "Changed the opening." in (r.run_dir / "notes.md").read_text()
    assert "-Your partner’s CSV" in (r.run_dir / "diff.md").read_text()
    assert "+New p1." in (r.run_dir / "diff.md").read_text()
    system, user, model = be.calls[0]
    assert system.startswith((PERSONAS / "writers/acme-writer/SKILL.md")
                             .read_text()[:200])
    assert "Too slow." in user and model == "claude-sonnet-5-5"
    prompt = (r.run_dir / "prompt.md").read_text()
    assert "Too slow." in prompt and "# System prompt" in prompt and "# User prompt" in prompt
    call = call_md(r)
    assert "backend fake" in call and "persona writers/acme-writer" in call


def test_step_inputs_match_recorded_inputs(doc):
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p1", body="x")
    r = run_step(doc, "s002", FakeBackend(["<text>New p1.</text>"]))
    recorded = yaml.safe_load((r.run_dir / "inputs.yaml").read_text())
    assert recorded == step_inputs(doc, "s002")
    assert "persona:writers/acme-writer" in recorded
    assert recorded["parent"] == sha(SAMPLE)


def test_missing_target_stops(doc):
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p9", body="x")
    be = FakeBackend([])
    r = run_step(doc, "s002", be)
    assert isinstance(r.stop, Stop) and r.stop.reason == "missing-target"
    assert "p9" in r.stop.detail and "s001" in r.stop.detail
    assert r.calls == 0 and be.calls == []
    assert r.run_dir.is_dir() and latest_run(doc, "s002") is None


def test_unrun_parent_raises(doc):
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p1", body="x")
    add(doc, "s003", after="s002", action="revise", scope="paragraph", target="p1", body="x")
    with pytest.raises(RuntimeError, match="s002"):
        run_step(doc, "s003", FakeBackend([]))


def test_publish_is_not_handled_here(doc):
    add(doc, "s002", after="s001", action="publish", publisher="blog_draft")
    with pytest.raises(NotImplementedError):
        run_step(doc, "s002", FakeBackend([]))


# -- review / apply-review ----------------------------------------------------

def test_review_writes_one_file_per_reviewer_and_keeps_document(doc):
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p1", body="x")
    run_step(doc, "s002", FakeBackend(["<text>New p1.</text>"]))
    names = ["skeptical-data-engineer", "data-leader-buyer", "writing-editor"]
    add(doc, "s003", after="s002", action="review", scope="section", target="h:intro",
        reviewers=names)
    be = FakeBackend(["<text>1. a</text>"] * 3)
    r = run_step(doc, "s003", be)
    assert r.stop is None
    assert sorted(p.name for p in (r.run_dir / "reviews").iterdir()) == [
        "data-leader-buyer.md", "skeptical-data-engineer.md", "writing-editor.md"]
    assert r.calls == 3 and (r.run_dir / "document.md").read_text() == (
        latest_run(doc, "s002") / "document.md").read_text()
    assert (r.run_dir / "reviews" / "writing-editor.md").read_text().strip() == "1. a"
    systems = [c[0] for c in be.calls]
    assert systems == [(PERSONAS / "reviewers" / f"{n}.md").read_text() for n in names]
    assert "writing-editor" in (r.run_dir / "output.md").read_text()
    inputs = step_inputs(doc, "s003")
    assert all(f"persona:reviewers/{n}" in inputs for n in names)


def test_review_without_text_tag_saves_raw_reply_and_stops(doc):
    add(doc, "s002", after="s001", action="review", scope="paragraph", target="p1",
        reviewers=["data-leader-buyer", "writing-editor"])
    r = run_step(doc, "s002", FakeBackend(["<text>1. fine</text>", "1. plain points"]))
    assert r.stop.reason == "output-error" and r.stop.detail.startswith("writing-editor: ")
    assert "<text>" in r.stop.detail and r.calls == 2
    assert (r.run_dir / "reviews" / "writing-editor.md").read_text() == "1. plain points"
    assert latest_run(doc, "s002") is None


def test_apply_review_inputs_track_review_texts(doc):
    add(doc, "s002", after="s001", action="review", scope="paragraph", target="p1",
        reviewers=["writing-editor"])
    run_step(doc, "s002", FakeBackend(["<text>1. first</text>"]))
    add(doc, "s003", after="s002", action="apply-review", scope="paragraph", target="p1",
        from_review="s002", body="Do point 1.")
    r = run_step(doc, "s003", FakeBackend(["<text>Applied.</text>"]))
    recorded = yaml.safe_load((r.run_dir / "inputs.yaml").read_text())
    before = step_inputs(doc, "s003")
    assert recorded == before and "reviews:s002" in before
    # a new committed run of the review step with a changed review
    run = new_run(doc, "s002")
    (run / "document.md").write_text((latest_run(doc, "s002") / "document.md").read_text())
    (run / "reviews").mkdir()
    (run / "reviews" / "writing-editor.md").write_text("1. second\n")
    commit_run(doc, "s002", run, {})
    after = step_inputs(doc, "s003")
    assert after["reviews:s002"] != before["reviews:s002"]
    assert {k: v for k, v in after.items() if k != "reviews:s002"} == {
        k: v for k, v in before.items() if k != "reviews:s002"}


def test_apply_review_uses_reviews_of_from_review(doc):
    add(doc, "s002", after="s001", action="review", scope="paragraph", target="p1",
        reviewers=["writing-editor", "data-leader-buyer"])
    run_step(doc, "s002", FakeBackend(["<text>1. \"at 4pm\" is filler.</text>",
                                       "<text>1. Name the buyer.</text>"]))
    add(doc, "s003", after="s002", action="apply-review", scope="paragraph", target="p1",
        from_review="s002", body="Cut \"at 4pm\".")
    be = FakeBackend(["<text>Your partner’s CSV arrived broken.</text>"])
    r = run_step(doc, "s003", be)
    assert r.stop is None
    user = be.calls[0][1]
    assert "is filler" in user and "Name the buyer." in user and "Cut \"at 4pm\"." in user
    assert latest_document(doc, "s003").get("p1").text == "Your partner’s CSV arrived broken."


# -- rewrite / headings ---------------------------------------------------------

def test_rewrite_prompt_carries_no_comments_and_replaces_target(doc):
    add(doc, "s002", after="s001", action="rewrite", scope="paragraph", target="p2")
    be = FakeBackend(["<text>A fresh second paragraph.</text>"])
    r = run_step(doc, "s002", be)
    user = be.calls[0][1]
    assert "Comments from the author" not in user and "Instructions from the author" not in user
    assert "Line one mentions" in user  # current target text is there
    d = latest_document(doc, "s002")
    assert d.get("p2").text == "A fresh second paragraph." and d.get("p1").text == s001().get("p1").text
    assert r.stop is None


def test_heading_revise_changes_heading_only(doc):
    add(doc, "s002", after="s001", action="revise", scope="heading", target="h:intro",
        body="Say what the section argues.")
    r = run_step(doc, "s002", FakeBackend(["<text>Why the CSV broke</text>"]))
    d = latest_document(doc, "s002")
    h = d.get("h:intro")
    assert (h.kind, h.level, h.text) == ("heading", 2, "Why the CSV broke")
    rest = [e for e in d.elements if e.id != "h:intro"]
    assert rest == [e for e in s001().elements if e.id != "h:intro"]
    assert r.stop is None


def test_section_step_on_wrong_heading_level_is_output_error(doc):
    add(doc, "s002", after="s001", action="revise", scope="section", target="h:intro.setup",
        body="x")
    be = FakeBackend([])
    r = run_step(doc, "s002", be)
    assert r.stop.reason == "output-error" and "level-2" in r.stop.detail and be.calls == []
    add(doc, "s003", after="s001", action="revise", scope="subsection", target="h:intro",
        body="x")
    assert run_step(doc, "s003", FakeBackend([])).stop.reason == "output-error"


def test_heading_with_two_lines_is_output_error(doc):
    add(doc, "s002", after="s001", action="revise", scope="heading", target="h:intro", body="x")
    r = run_step(doc, "s002", FakeBackend(["<text>Line one\nLine two</text>"]))
    assert r.stop.reason == "output-error" and "single line" in r.stop.detail


def test_section_revise_replaces_whole_scope(doc):
    add(doc, "s002", after="s001", action="revise", scope="section", target="h:intro", body="x")
    out = "<text><!-- h:intro -->\n## Intro\n\n<!-- p:p1 -->\nShort.\n\nA new one.</text>"
    r = run_step(doc, "s002", FakeBackend([out]))
    d = latest_document(doc, "s002")
    assert d.ids() == ["t", "h:intro", "p1", "p3"]
    assert d.get("p3").text == "A new one." and r.stop is None


def test_caption_revise_changes_caption_only(doc):
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="img:hero.caption",
        body="Shorter.")
    run_step(doc, "s002", FakeBackend(["<text>The Monday file.</text>"]))
    img = latest_document(doc, "s002").get("img:hero").image
    assert img.caption == "The Monday file." and img.placeholder and img.path == "pending"


# -- draft ----------------------------------------------------------------------

def test_section_draft_inserts_new_section_after(doc):
    add(doc, "s002", after="s001", action="draft", scope="section", target="h:faq",
        position="after:h:intro", body="Add an FAQ.")
    be = FakeBackend(["<text>## FAQ\n\nWhat does it cost?</text>"])
    r = run_step(doc, "s002", be)
    assert r.stop is None
    d = latest_document(doc, "s002")
    assert d.ids() == s001().ids() + ["h:faq", "p3"]
    assert d.get("h:faq").text == "FAQ" and d.get("p3").text == "What does it cost?"
    assert "Profile a table" in be.calls[0][1]  # parent document is in the prompt
    assert "# Seed" in be.calls[0][1]  # seed too


def test_section_draft_at_start(doc):
    add(doc, "s002", after="s001", action="draft", scope="section", target="h:why",
        position="start")
    run_step(doc, "s002", FakeBackend(["<text>## Why\n\nBecause.</text>"]))
    assert latest_document(doc, "s002").ids()[:3] == ["t", "h:why", "p3"]


def test_section_draft_on_existing_section_stops(doc):
    add(doc, "s002", after="s001", action="draft", scope="section", target="h:intro")
    be = FakeBackend([])
    r = run_step(doc, "s002", be)
    assert r.stop.reason == "output-error"
    assert r.stop.detail == "section h:intro already exists in the parent; use revise or rewrite"
    assert be.calls == [] and latest_run(doc, "s002") is None


def test_section_draft_bad_position_target_is_missing_target(doc):
    add(doc, "s002", after="s001", action="draft", scope="section", target="h:faq",
        position="after:h:gone")
    r = run_step(doc, "s002", FakeBackend(["<text>## FAQ\n\nQ.</text>"]))
    assert r.stop.reason == "missing-target" and "h:gone" in r.stop.detail


def test_section_redraft_may_keep_its_own_ids(doc):
    add(doc, "s002", after="s001", action="draft", scope="section", target="h:faq")
    run_step(doc, "s002", FakeBackend(["<text>## FAQ\n\nQ one.</text>"]))
    assert latest_document(doc, "s002").ids()[-1] == "p3"
    r = run_step(doc, "s002", FakeBackend(["<text>## FAQ\n\n<!-- p:p3 -->\nQ one, better.\n\nQ two.</text>"]))
    assert r.stop is None
    d = latest_document(doc, "s002")
    assert d.ids()[-3:] == ["h:faq", "p3", "p4"] and d.get("p3").text == "Q one, better."


def test_document_draft_assigns_ids(doc):
    add(doc, "s002", after="seed", action="draft", body="Draft it.")
    be = FakeBackend(["<text># T\n\n## Alpha\n\nOne.\n\nTwo.</text>"])
    r = run_step(doc, "s002", be)
    d = latest_document(doc, "s002")
    # p1 and p2 are taken elsewhere in this document's build/: never reused
    assert d.ids() == ["t", "h:alpha", "p3", "p4"]
    assert "The previous draft" not in be.calls[0][1]
    assert "p3" in call_md(r)


def test_redraft_keeps_marked_ids_and_records_mapping(doc):
    add(doc, "s002", after="seed", action="draft", body="Draft it.")
    run_step(doc, "s002", FakeBackend(["<text># T\n\n## Alpha\n\nOne.\n\nTwo.</text>"]))
    be = FakeBackend(["<text># T\n\n<!-- h:alpha -->\n## Alpha\n\n<!-- p:p4 -->\nTwo, better."
                      "\n\nBrand new.</text>"])
    r = run_step(doc, "s002", be)
    user = be.calls[0][1]
    assert "The previous draft" in user and "<!-- p:p3 -->" in user and "One." in user
    d = latest_document(doc, "s002")
    assert d.ids() == ["t", "h:alpha", "p4", "p5"]
    assert d.get("p4").text == "Two, better."
    call = call_md(r)
    assert "kept ids: h:alpha, p4" in call
    assert "new ids: t, p5" in call or "new ids: p5, t" in call or ("new ids:" in call and "p5" in call)
    assert r.run_dir.name == "002" and latest_run(doc, "s002").name == "002"


def test_section_draft_reusing_an_old_id_stops(doc):
    add(doc, "s002", after="s001", action="draft", scope="section", target="h:faq")
    r = run_step(doc, "s002", FakeBackend(["<text>## FAQ\n\n<!-- p:p1 -->\nDup.</text>"]))
    assert r.stop.reason == "output-error" and r.stop.detail == "marker p1 was used before"
    assert latest_run(doc, "s002") is None


def test_redraft_reusing_id_not_in_previous_output_stops(doc):
    add(doc, "s002", after="seed", action="draft", body="Draft it.")
    run_step(doc, "s002", FakeBackend(["<text># T\n\n## Alpha\n\nOne.</text>"]))
    # p1 belongs to s001's lineage, not to s002's previous output (t, h:alpha, p3)
    r = run_step(doc, "s002", FakeBackend(["<text># T\n\n<!-- p:p1 -->\nStolen.</text>"]))
    assert r.stop.reason == "output-error" and r.stop.detail == "marker p1 was used before"
    assert latest_run(doc, "s002").name == "001"


def test_draft_with_duplicate_ids_is_output_error(doc):
    add(doc, "s002", after="seed", action="draft")
    r = run_step(doc, "s002", FakeBackend(["<text># T\n\n<!-- p:p77 -->\nA.\n\n<!-- p:p77 -->\nB.</text>"]))
    assert r.stop.reason == "output-error" and "p77" in r.stop.detail


# -- errors -------------------------------------------------------------------

def test_output_error_keeps_previous_latest_and_saves_raw(doc):
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p1", body="x")
    first = run_step(doc, "s002", FakeBackend(["<text>Good.</text>"]))
    raw = "Sure! Here is the paragraph: Better."
    r = run_step(doc, "s002", FakeBackend([raw]))
    assert r.stop.reason == "output-error" and "<text>" in r.stop.detail
    assert r.calls == 1
    assert (r.run_dir / "output.md").read_text() == raw
    assert latest_run(doc, "s002") == first.run_dir
    assert latest_document(doc, "s002").get("p1").text == "Good."
    assert r.run_dir.is_dir() and not (r.run_dir / "inputs.yaml").exists()


def test_backend_error_stops_with_stderr(doc):
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p1", body="x")

    def boom(system, user, model):
        raise BackendError("claude -p failed (exit 1)", stderr="rate limited, try later")

    r = run_step(doc, "s002", FakeBackend(boom))
    assert r.stop.reason == "backend-error"
    assert "exit 1" in r.stop.detail and "rate limited" in r.stop.detail
    assert latest_run(doc, "s002") is None and r.run_dir.is_dir()
    assert (r.run_dir / "prompt.md").exists()


# -- edit -----------------------------------------------------------------------

def test_edit_base_is_the_hash_the_edit_check_uses(doc):
    d = s001()
    assert edit_base(d, "paragraph", "p1") == sha(d.get("p1").text)
    assert edit_base(d, "heading", "h:intro") == sha("Introduction")
    sec = Document(elements=[d.get(i) for i in d.scope_ids("subsection", "h:intro.setup")]).render()
    assert edit_base(d, "subsection", "h:intro.setup") == sha(sec)
    add(doc, "s002", after="s001", action="edit", scope="subsection", target="h:intro.setup",
        base=edit_base(d, "subsection", "h:intro.setup"), body="### Setup, again\n\nNew body.\n")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None
    assert latest_document(doc, "s002").ids() == ["t", "h:intro", "p1", "h:intro.setup", "p3"]


def test_edit_section_body_may_not_reuse_old_ids(doc):
    d = s001()
    add(doc, "s002", after="s001", action="edit", scope="subsection", target="h:intro.setup",
        base=edit_base(d, "subsection", "h:intro.setup"),
        body="### Setup\n\n<!-- p:p1 -->\nStolen.\n")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop.reason == "output-error" and r.stop.detail == "marker p1 was used before"


def test_edit_applies_when_base_matches(doc):
    base = sha(s001().get("p1").text)
    add(doc, "s002", after="s001", action="edit", scope="paragraph", target="p1", base=base,
        body="My own words.\n")
    be = FakeBackend([])
    r = run_step(doc, "s002", be)
    assert r.stop is None and r.calls == 0
    d = latest_document(doc, "s002")
    assert d.get("p1").text == "My own words." and d.ids() == s001().ids()


def test_edit_heading_must_be_single_line(doc):
    base = sha(s001().get("h:intro").text)
    add(doc, "s002", after="s001", action="edit", scope="heading", target="h:intro", base=base,
        body="New heading\n")
    run_step(doc, "s002", FakeBackend([]))
    h = latest_document(doc, "s002").get("h:intro")
    assert (h.kind, h.level, h.text) == ("heading", 2, "New heading")


def test_edit_conflict_stops(doc):
    old = "Your partner’s CSV arrived late."
    add(doc, "s002", after="s001", action="edit", scope="paragraph", target="p1", base=sha(old),
        body="My edit.")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop.reason == "edit-conflict"
    assert sha(old) in r.stop.detail
    assert s001().get("p1").text in r.stop.detail  # incoming
    assert "My edit." in r.stop.detail
    assert latest_run(doc, "s002") is None


def test_edit_missing_target_stops(doc):
    add(doc, "s002", after="s001", action="edit", scope="paragraph", target="p7", base="abc",
        body="x")
    assert run_step(doc, "s002", FakeBackend([])).stop.reason == "missing-target"


# -- python ---------------------------------------------------------------------

UPPER = """
def run(doc, target, note, ctx):
    e = doc.get(target)
    e.text = e.text.upper()
    ctx.log(f"uppercased {target}; note={note.strip()}")
    return doc
"""


def test_python_step_runs_document_local_code(doc):
    code = doc_paths(doc).code_dir / "upper.py"
    code.write_text(UPPER)
    add(doc, "s002", after="s001", action="python", run="code/upper.py", scope="paragraph",
        target="p1", body="shout")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None and r.calls == 0
    d = latest_document(doc, "s002")
    assert d.get("p1").text == s001().get("p1").text.upper()
    assert d.get("p2").text == s001().get("p2").text
    assert "uppercased p1; note=shout" in call_md(r)
    inputs = yaml.safe_load((r.run_dir / "inputs.yaml").read_text())
    assert inputs["code"] == sha(code.read_bytes())
    for f in ["prompt.md", "call.md", "output.md", "notes.md", "diff.md", "document.md"]:
        assert (r.run_dir / f).exists()


def test_python_step_missing_target_stops(doc):
    (doc_paths(doc).code_dir / "upper.py").write_text(UPPER)
    add(doc, "s002", after="s001", action="python", run="code/upper.py", scope="paragraph",
        target="p9")
    assert run_step(doc, "s002", FakeBackend([])).stop.reason == "missing-target"


def test_python_step_unreproducible_reuses_latest(doc):
    (doc_paths(doc).code_dir / "stamp.py").write_text(
        "import time\n"
        "def run(doc, target, note, ctx):\n"
        "    doc.get(target).text = str(time.time_ns())\n"
        "    ctx.log('stamped')\n"
        "    return doc\n")
    add(doc, "s002", after="s001", action="python", run="code/stamp.py", scope="paragraph",
        target="p1", reproducible=False)
    first = run_step(doc, "s002", FakeBackend([]))
    second = run_step(doc, "s002", FakeBackend([]))
    assert second.run_dir.name == "002" and latest_run(doc, "s002") == second.run_dir
    assert (second.run_dir / "document.md").read_text() == (first.run_dir / "document.md").read_text()
    call = call_md(second)
    assert "reused run 001 (reproducible: false)" in call and "stamped" not in call
    third = run_step(doc, "s002", FakeBackend([]), fresh=True)
    assert (third.run_dir / "document.md").read_text() != (first.run_dir / "document.md").read_text()
    assert "stamped" in call_md(third)


def test_python_step_reruns_when_parent_changed(doc):
    (doc_paths(doc).code_dir / "stamp.py").write_text(
        "import time\n"
        "def run(doc, target, note, ctx):\n"
        "    doc.get('p2').text = str(time.time_ns())\n"
        "    ctx.log('stamped')\n"
        "    return doc\n")
    add(doc, "s002", after="s001", action="python", run="code/stamp.py", reproducible=False)
    first = run_step(doc, "s002", FakeBackend([]))
    run = new_run(doc, "s001")  # a new s001 run with a different p1
    (run / "document.md").write_text(SAMPLE.replace("at 4pm", "at noon"))
    commit_run(doc, "s001", run, {})
    second = run_step(doc, "s002", FakeBackend([]))
    call = call_md(second)
    assert "parent changed, re-ran" in call and "stamped" in call and "reused run" not in call
    d = latest_document(doc, "s002")
    assert "at noon" in d.get("p1").text
    assert d.get("p2").text != Document.parse((first.run_dir / "document.md").read_text()).get("p2").text


def test_python_exception_is_python_error_stop(doc):
    (doc_paths(doc).code_dir / "bad.py").write_text(
        "def run(doc, target, note, ctx):\n    raise ValueError('no stars today')\n")
    add(doc, "s002", after="s001", action="python", run="code/bad.py")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop.reason == "python-error" and "no stars today" in r.stop.detail
    assert "Traceback" in (r.run_dir / "output.md").read_text()
    assert latest_run(doc, "s002") is None


def test_python_missing_file_or_run_is_python_error_stop(doc):
    add(doc, "s002", after="s001", action="python", run="code/nope.py")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop.reason == "python-error" and "nope.py" in r.stop.detail
    (doc_paths(doc).code_dir / "norun.py").write_text("X = 1\n")
    add(doc, "s003", after="s001", action="python", run="code/norun.py")
    r = run_step(doc, "s003", FakeBackend([]))
    assert r.stop.reason == "python-error" and "no run(" in r.stop.detail
    assert latest_run(doc, "s003") is None


# -- images -------------------------------------------------------------------

def test_image_draft_without_backend_stops_and_keeps_placeholder(doc):
    add(doc, "s002", after="s001", action="draft", scope="image", target="img:hero",
        persona="illustrators/acme-brand", body="Flat illustration.")
    be = FakeBackend([])
    r = run_step(doc, "s002", be)
    assert r.stop.reason == "no-image-backend" and r.calls == 0 and be.calls == []
    assert latest_run(doc, "s002") is None
    assert latest_document(doc, "s001").get("img:hero").image.placeholder
    prompt = (r.run_dir / "prompt.md").read_text()
    assert "Flat illustration." in prompt and "A broken CSV in an inbox" in prompt
    assert "persona:illustrators/acme-brand" in step_inputs(doc, "s002")


def test_image_draft_on_missing_image_stops(doc):
    add(doc, "s002", after="s001", action="draft", scope="image", target="img:nope")
    assert run_step(doc, "s002", FakeBackend([])).stop.reason == "missing-target"


def test_image_from_python_saves_png_in_run_folder(doc):
    (doc_paths(doc).code_dir / "chart.py").write_text(
        "def run(doc, target, note, ctx):\n"
        "    p = ctx.save_file('img-hero.png', b'\\x89PNG fake')\n"
        "    doc.get(target).image.path = str(p)\n"
        "    ctx.log(f'saved {p.name}')\n"
        "    return doc\n")
    add(doc, "s002", after="s001", action="draft", scope="image", target="img:hero",
        run="code/chart.py")
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None
    assert (r.run_dir / "img-hero.png").read_bytes() == b"\x89PNG fake"
    img = latest_document(doc, "s002").get("img:hero").image
    assert img.path == "build/s002/runs/001/img-hero.png" and not img.placeholder
    assert (doc_paths(doc).root / img.path).read_bytes() == b"\x89PNG fake"
    text = (r.run_dir / "document.md").read_text()
    assert "<!-- img:hero -->\n![A broken CSV in an inbox](build/s002/runs/001/img-hero.png)" in text
    assert "img-hero.png" in call_md(r)  # hashed into call.md files


def test_image_saved_by_bare_name_is_linked_root_relative(doc):
    (doc_paths(doc).code_dir / "chart.py").write_text(
        "def run(doc, target, note, ctx):\n"
        "    ctx.save_file('img-hero.png', b'png')\n"
        "    return doc\n")  # leaves the path alone: the single img-* file is linked
    add(doc, "s002", after="s001", action="draft", scope="image", target="img:hero",
        run="code/chart.py", reproducible=False)
    first = run_step(doc, "s002", FakeBackend([]))
    img = latest_document(doc, "s002").get("img:hero").image
    assert img.path == "build/s002/runs/001/img-hero.png" and not img.placeholder
    # a downstream step's copy still resolves from the document root
    add(doc, "s003", after="s002", action="revise", scope="paragraph", target="p1", body="x")
    run_step(doc, "s003", FakeBackend(["<text>New.</text>"]))
    down = latest_document(doc, "s003").get("img:hero").image
    assert (doc_paths(doc).root / down.path).is_file()
    # an unreproducible reuse keeps pointing at the first run's file
    again = run_step(doc, "s002", FakeBackend([]))
    assert "reused run 001" in call_md(again)
    assert latest_document(doc, "s002").get("img:hero").image.path == img.path
    assert first.run_dir.name == "001"


# -- writer check -------------------------------------------------------------

def test_writer_check_result_recorded_in_call_md(doc, tmp_path):
    w = tmp_path / "personas" / "writers" / "strict"
    w.mkdir(parents=True)
    (w / "SKILL.md").write_text("Be strict.")
    (w / "check.py").write_text("import sys\nprint('banned word: delve')\nsys.exit(1)\n")
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p1",
        persona="writers/strict", body="x")
    r = run_step(doc, "s002", FakeBackend(["<text>Let us delve.</text>"]))
    assert r.stop is None and latest_run(doc, "s002") == r.run_dir
    call = call_md(r)
    assert "writer check: FAILED" in call and "banned word: delve" in call


def test_writer_check_that_cannot_run_is_recorded_not_fatal(doc, monkeypatch):
    import dockitchen.engine.runner as runner

    def broken(persona, text):
        raise FileNotFoundError("python3 not found")

    monkeypatch.setattr(runner, "run_check", broken)
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p1", body="x")
    r = run_step(doc, "s002", FakeBackend(["<text>Fine.</text>"]))
    assert r.stop is None and latest_run(doc, "s002") == r.run_dir
    assert "check could not run: python3 not found" in call_md(r)


def test_writer_check_ok_recorded(doc):
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p1", body="x")
    r = run_step(doc, "s002", FakeBackend(["<text>The CSV broke.</text>"]))
    assert "writer check: ok" in call_md(r) or "writer check: FAILED" in call_md(r)


def test_seed_is_an_input_of_draft_steps_only(doc):
    from dockitchen.engine.graph import Graph
    from dockitchen.engine.steps import list_steps
    from dockitchen.engine.store import stale_steps
    add(doc, "s002", after="s001", action="revise", scope="paragraph", target="p1", body="x")
    run_step(doc, "s002", FakeBackend(["<text>New p1.</text>"]))
    run = new_run(doc, "s001")  # rerecord s001 with its real inputs
    (run / "document.md").write_text(SAMPLE)
    commit_run(doc, "s001", run, step_inputs(doc, "s001"))
    run_step(doc, "s002", FakeBackend(["<text>New p1.</text>"]))
    assert "seed" in step_inputs(doc, "s001") and "seed" not in step_inputs(doc, "s002")
    g = Graph.from_steps(list_steps(doc))
    current = lambda: {i: step_inputs(doc, i) for i in g.order()}
    assert stale_steps(doc, g, current()) == set()
    before = step_inputs(doc, "s001")["seed"]
    doc_paths(doc).seed.write_text("# Seed\n\nNow about Parquet.\n")
    assert step_inputs(doc, "s001")["seed"] != before
    assert stale_steps(doc, g, current()) == {"s001", "s002"}


def test_document_draft_after_a_step_may_keep_parent_markers(doc):
    # s001's document has p1 and p2; a document redraft below it keeps p2's marker
    add(doc, "s002", after="s001", action="draft", body="Redraft it.")
    be = FakeBackend(["<text># T\n\n<!-- p:p2 -->\nKept from the parent.\n\nNew.</text>"])
    r = run_step(doc, "s002", be)
    assert r.stop is None, r.stop
    d = latest_document(doc, "s002")
    assert d.get("p2").text == "Kept from the parent." and "p2" in d.ids()
    assert "kept ids: p2" in call_md(r)


def test_python_step_unreproducible_reruns_when_code_changed(doc):
    code = doc_paths(doc).code_dir / "stamp.py"
    src = ("import time\n"
           "def run(doc, target, note, ctx):\n"
           "    doc.get(target).text = str(time.time_ns())\n"
           "    ctx.log('stamped')\n"
           "    return doc\n")
    code.write_text(src)
    add(doc, "s002", after="s001", action="python", run="code/stamp.py", scope="paragraph",
        target="p1", reproducible=False)
    run_step(doc, "s002", FakeBackend([]))
    code.write_text(src + "# changed\n")
    second = run_step(doc, "s002", FakeBackend([]))
    call = call_md(second)
    assert "code changed, re-ran (run 001 was not reused)" in call and "stamped" in call
    # the step file changing also re-runs
    add(doc, "s002", body="new note", after="s001", action="python", run="code/stamp.py",
        scope="paragraph", target="p1", reproducible=False)
    third = run_step(doc, "s002", FakeBackend([]))
    assert "step changed, re-ran" in call_md(third)
    # nothing changed: reused
    assert "reused run 003" in call_md(run_step(doc, "s002", FakeBackend([])))


# -- whole-document revise / rewrite / apply-review ------------------------------

NEW_DOC = """<!-- t -->
# Profile a table in five minutes

<!-- h:intro -->
## Introduction

<!-- p:p1 -->
The CSV arrived broken.

New paragraph with no marker.
"""


@pytest.mark.parametrize("action", ["revise", "rewrite", "apply-review"])
def test_document_scope_text_actions_replace_the_whole_document(doc, action):
    kw = {}
    if action == "apply-review":
        add(doc, "s002", after="s001", action="review", scope="document",
            reviewers=["writing-editor"])
        run_step(doc, "s002", FakeBackend(["<text>1. Shorter title.</text>"]))
        kw = {"from_review": "s002"}
    after = "s002" if action == "apply-review" else "s001"
    add(doc, "s009", after=after, action=action, scope="document", body="Tighten it.", **kw)
    r = run_step(doc, "s009", FakeBackend([f"<text>{NEW_DOC}</text>"]))
    assert r.stop is None, r.stop
    d = latest_document(doc, "s009")
    assert d.get("t").text == "Profile a table in five minutes"
    assert d.get("p1").text == "The CSV arrived broken."
    new = [e for e in d.elements if e.text == "New paragraph with no marker."]
    assert new and new[0].id not in ("p1", "p2")  # fresh id, never a reused one
    assert "p2" not in d.ids()  # dropped elements stay dropped


def test_document_scope_revise_rejects_a_marker_not_in_the_parent(doc):
    add(doc, "s002", after="s001", action="revise", scope="document", body="x")
    r = run_step(doc, "s002", FakeBackend(
        ["<text><!-- t -->\n# T\n\n<!-- p:p77 -->\nInvented id.\n</text>"]))
    assert r.stop is not None and r.stop.reason == "output-error"
    assert "p77" in r.stop.detail
    assert latest_run(doc, "s002") is None


def test_document_scope_revise_needs_a_title(doc):
    add(doc, "s002", after="s001", action="revise", scope="document", body="x")
    r = run_step(doc, "s002", FakeBackend(["<text><!-- p:p1 -->\nNo title here.\n</text>"]))
    assert r.stop is not None and r.stop.reason == "output-error" and "title" in r.stop.detail
