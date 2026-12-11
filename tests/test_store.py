import re

from dockitchen.engine.document import Document
from dockitchen.engine.graph import Graph
from dockitchen.engine.steps import Step, new_step_path, save_step, list_steps
from dockitchen.engine.store import (commit_run, input_hashes, latest_document, latest_run,
                          new_run, stale_steps, tampered)


def _mk(doc, id, after):
    s = Step(id=id, after=after, action="draft", path=new_step_path(doc, id, "x"), body="b")
    save_step(s)
    return s


def _commit(doc, id, inputs, text="# T\n"):
    r = new_run(doc, id)
    (r / "document.md").write_text(text)
    commit_run(doc, id, r, inputs)
    return r


def test_runs_increment_and_latest_moves_only_on_commit(tmp_doc):
    r1 = new_run(tmp_doc, "s001")
    assert re.fullmatch(r"1-[a-z0-9]{1,16}-\d{12}", r1.name)          # Step 2.1: <n>-<user>-<yymmddHHMMSS>
    assert latest_run(tmp_doc, "s001") is None
    commit_run(tmp_doc, "s001", r1, {"step": "a"})
    assert latest_run(tmp_doc, "s001") == r1
    r2 = new_run(tmp_doc, "s001")
    assert r2.name.startswith("2-") and latest_run(tmp_doc, "s001") == r1


def test_failed_run_keeps_previous_latest(tmp_doc):
    r1 = _commit(tmp_doc, "s001", {"step": "a"})
    new_run(tmp_doc, "s001")  # crashes before commit
    assert latest_run(tmp_doc, "s001") == r1
    assert (r1.parent.parent / "latest").read_text().strip() == r1.name


def test_latest_document(tmp_doc):
    assert latest_document(tmp_doc, "seed").render() == Document.parse("").render()
    assert latest_document(tmp_doc, "s001") is None
    _commit(tmp_doc, "s001", {"step": "a"}, "# Hello\n")
    assert "Hello" in latest_document(tmp_doc, "s001").render(markers=False)


def test_commit_records_files_and_keeps_call_body(tmp_doc):
    r = new_run(tmp_doc, "s001")
    (r / "document.md").write_text("x")
    (r / "reviews").mkdir()
    (r / "reviews" / "a.md").write_text("rev")
    (r / "call.md").write_text("the prompt body")
    commit_run(tmp_doc, "s001", r, {"step": "a"})
    call = (r / "call.md").read_text()
    assert call.startswith("---\n") and "reviews/a.md" in call and "document.md" in call
    assert call.endswith("the prompt body")
    assert "step: a" in (r / "inputs.yaml").read_text()


def test_input_hashes_shape(tmp_doc):
    s = _mk(tmp_doc, "s001", "seed")
    h = input_hashes(tmp_doc, s, "parent", {"p": "123"}, "tpl", None)
    assert {"step", "parent", "persona:p", "template", "model"} <= set(h) and "code" not in h
    assert all(len(v) == 12 for k, v in h.items() if k in ("step", "parent"))
    assert input_hashes(tmp_doc, s, "parent2", {"p": "123"}, "tpl", "c")["parent"] != h["parent"]
    assert "code" in input_hashes(tmp_doc, s, "parent", {}, "tpl", "c")
    s.body = "changed"
    save_step(s)
    assert input_hashes(tmp_doc, s, "parent", {"p": "123"}, "tpl", None)["step"] != h["step"]


def test_stale_when_step_body_changes_and_propagates(tmp_doc):
    _mk(tmp_doc, "s001", "seed")
    _mk(tmp_doc, "s002", "s001")
    _mk(tmp_doc, "s003", "seed")
    g = Graph.from_steps(list_steps(tmp_doc))
    cur = {"s001": {"step": "a"}, "s002": {"step": "b"}, "s003": {"step": "c"}}
    for k, v in cur.items():
        _commit(tmp_doc, k, v)
    assert stale_steps(tmp_doc, g, cur) == set()
    cur["s001"] = {"step": "a2"}
    assert stale_steps(tmp_doc, g, cur) == {"s001", "s002"}
    assert stale_steps(tmp_doc, g, {"s001": cur["s001"]}) >= {"s002", "s003"}


def test_no_run_is_stale(tmp_doc):
    _mk(tmp_doc, "s001", "seed")
    g = Graph.from_steps(list_steps(tmp_doc))
    assert stale_steps(tmp_doc, g, {"s001": {"step": "a"}}) == {"s001"}


def test_tampered_build_file_is_reported_and_stale(tmp_doc):
    _mk(tmp_doc, "s001", "seed")
    _mk(tmp_doc, "s002", "s001")
    g = Graph.from_steps(list_steps(tmp_doc))
    cur = {"s001": {"step": "a"}, "s002": {"step": "b"}}
    for k, v in cur.items():
        _commit(tmp_doc, k, v)
    assert tampered(tmp_doc, "s001") == []
    r = latest_run(tmp_doc, "s001")
    (r / "document.md").write_text("hand edit")
    assert tampered(tmp_doc, "s001") == [r / "document.md"]
    assert stale_steps(tmp_doc, g, cur) == {"s001", "s002"}
    (r / "document.md").unlink()
    assert tampered(tmp_doc, "s001") == [r / "document.md"]
