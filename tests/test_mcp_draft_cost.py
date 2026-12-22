"""What the MCP `draft` tool costs, told before it runs (0.6.0): `draft` runs the template's steps and its automatic
review round after the draft, so `new_document` answers `draft_calls` and the `draft` job answers `estimate_calls`,
both counted by templates_lib.call_count, the New document page's "About N model calls". Called in process through
`mcp_tools.call`."""
from __future__ import annotations

import pytest
import yaml

import json_cases
from dockitchen import jobs, mcp_tools
from dockitchen.engine import templates_lib


@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    return json_cases.build(tmp_path_factory.mktemp("draftcost"))


@pytest.fixture(autouse=True)
def _env(ws, monkeypatch):
    from dockitchen import workspace
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in ws.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("WRITER_AUTO_REVIEW", "1")      # json_cases turns both off; `draft` runs with them on
    monkeypatch.setenv("WRITER_TEMPLATE_STEPS", "1")
    monkeypatch.chdir(ws.root)
    workspace._load.cache_clear()


def _post_total(ws) -> int:
    t = yaml.safe_load((ws.root / "org" / "templates" / "post" / "template.yaml").read_text())
    return templates_lib.call_count(t)["total"]


def test_new_document_says_what_draft_costs_reviews_included(ws):
    out = mcp_tools.call("new_document", {"doc": "costed", "template": "post", "inputs": {"title": "Costed"}},
                         ws.root)["structuredContent"]
    assert "error" not in out, out
    want = _post_total(ws)
    assert want == 5            # the draft, the template's tidy step, one reviewer, the meta-review and its apply
    assert out["draft_calls"] == want
    assert f"about {want} model calls" in out["draft_note"] and "automatic reviews" in out["draft_note"]
    assert jobs.estimate_calls("draft", {"doc": "costed"}, ws.root) == want


def test_draft_job_answers_the_same_total(ws):
    mcp_tools.call("new_document", {"doc": "costed2", "template": "post", "inputs": {"title": "Costed"}}, ws.root)
    seen = {}

    def submit(req):
        seen["estimate"] = req.estimate_calls
        return {"job": "20261222-000000-abcd", "status": "queued", "doc": req.doc, "position": 1}

    out = mcp_tools.call("draft", {"doc": "costed2", "instruction": "Write it."}, ws.root, requester=object(),
                         submit=submit)["structuredContent"]
    assert seen["estimate"] == _post_total(ws) and out["estimate_calls"] == _post_total(ws), out


def test_draft_without_auto_review_counts_the_draft_and_steps_only(ws):
    mcp_tools.call("new_document", {"doc": "quiet", "template": "post", "inputs": {"title": "Quiet"}}, ws.root)
    from dockitchen.engine.config import state_file_for
    sf = state_file_for(ws.docs / "quiet")
    state = yaml.safe_load(sf.read_text()) or {}
    sf.write_text(yaml.safe_dump({**state, "auto_review": False}))
    assert jobs.estimate_calls("draft", {"doc": "quiet"}, ws.root) == 2     # the draft and the tidy step


def test_draft_counts_what_the_environment_turns_off(ws, monkeypatch):
    mcp_tools.call("new_document", {"doc": "env-off", "template": "post", "inputs": {"title": "Off"}}, ws.root)
    monkeypatch.setenv("WRITER_TEMPLATE_STEPS", "0")
    assert jobs.estimate_calls("draft", {"doc": "env-off"}, ws.root) == 4      # draft, reviewer, meta, apply
    monkeypatch.setenv("WRITER_AUTO_REVIEW", "0")
    assert jobs.estimate_calls("draft", {"doc": "env-off"}, ws.root) == 1


def test_draft_on_an_unknown_document_is_one_call(ws):
    assert jobs.draft_calls("no-such-doc", ws.root) >= 1
