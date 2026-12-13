"""A brief-only document's canvas (Step 2.5 Task 4 follow-up, 2026-12-13): instead of an empty page, the plan of the
first draft as not-run boxes: the inputs, the draft, the template's steps and review round, and Publish."""
from __future__ import annotations

import json

import pytest

import json_cases as jc


@pytest.fixture(scope="module")
def f(tmp_path_factory):
    f = jc.build(tmp_path_factory.mktemp("planned"))
    for argv in (["new", "brief", "--template", "post", "--input", "title=Brief"],
                 ["new", "drafted", "--template", "post", "--input", "title=Drafted"]):
        code, out, err = jc.run_json([*argv, "--json"], f.env, f.root)
        assert code == 0, err
    jc.add_step(f, "s001", doc="drafted", after="seed", action="draft", persona="writers/house", body="Draft.\n")
    f.responses.write_text(json.dumps([f"<text>{jc.DRAFT}</text>"]))
    code, out, err = jc.run_json(["run", "drafted", "s001", "--no-review", "--no-steps", "--json"], f.env, f.root)
    assert code == 0, err
    return f


def data(f, doc: str) -> dict:
    code, out, err = jc.run_json(["canvas", doc], f.env, f.root)
    assert code == 0, err
    return json.loads((f.docs / doc / "flow" / "data.json").read_text())


def test_brief_only_shows_the_plan(f):
    d = data(f, "brief")
    by = {n["id"]: n for n in d["nodes"]}
    # the inputs, as a drafted document shows them
    assert [by[i]["kind"] for i in ("seed-brief", "seed-persona", "first-step")] == ["file"] * 3
    assert by["seed-brief"]["tabs"][0]["edit"].endswith("recipe/seed.md")
    assert by["seed-persona"]["title"] == "House"
    # the first draft, not run; nothing counts as a draft that ran (the canvas opens on the diagram)
    assert by["first-call"]["pending"] and by["first-out"]["pending"] and by["first-out"]["kind"] == "doc"
    assert by["first-out"]["title"] == "First draft (not run)" and not any(n.get("latest") for n in d["nodes"])
    # the template's steps (post: Tidy), its review round (editor) and the meta-reviewer, not run
    planned = [n["title"] for n in d["nodes"] if n["id"].startswith("planned-")]
    assert planned == ["Step 2: Tidy (not run)", "Step 3: Review (not run)", "Step 4: Meta-reviewer picks the points (not run)"]
    # Publish, with the template's destinations
    assert by["publish"]["kind"] == "publish" and [x["name"] for x in by["publish"]["destinations"]] == ["site", "blog"]
    assert [fr["title"] for fr in d["frames"]][:2] == ["Inputs", "Step 1 · Draft  ·  1 model call"]
    assert d["status"].startswith("Not run yet: ") and d["status"].endswith("model calls")
    assert d["title"] == "Brief"
    edges = {(e["from"], e["to"]) for e in d["edges"]}
    assert {("seed-brief", "first-call"), ("first-call", "first-out"), ("first-out", "planned-2")} <= edges


def test_drafted_document_unchanged(f):
    d = data(f, "drafted")
    ids = [n["id"] for n in d["nodes"]]
    assert "s001-out" in ids and not any(i.startswith(("planned-", "first-", "seed-")) for i in ids)
