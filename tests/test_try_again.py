"""0.6.2 D: "Try again…" on a resolved comment. `dockitchen comment reopen <doc> <id> --hint|--hint-file` (the MCP's
`comment_reopen`, the app's `comment.reopen`) opens the comment again with a hint, what to do differently, records who
and when, and commits it; the next rebuild's revise step reads the hint with the comment's body."""
from __future__ import annotations

import datetime as dt
import json
import subprocess

import pytest
import yaml

import json_cases
from dockitchen import comments, mcp_tools
from dockitchen.engine.cli import BadInput

DOC = json_cases.DOC


@pytest.fixture
def ws(tmp_path, monkeypatch):
    f = json_cases.build(tmp_path)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.chdir(f.root)
    return f


def _last_commit(f) -> str:
    return subprocess.run(["git", "log", "-1", "--format=%s"], cwd=f.root, check=True, capture_output=True,
                          text=True).stdout.strip()


def test_reopen_records_hint_who_and_when(ws, monkeypatch):
    c = comments.add(DOC, "Cut the intro.", target="p1")
    comments.resolve(DOC, c.id, note="Cut.", outcome="done")
    monkeypatch.setenv("DOCKITCHEN_USER", "Sam")
    r = comments.reopen(DOC, c.id, "Keep the first sentence.\nCut the rest.")
    data = yaml.safe_load((ws.docs / DOC / "comments" / f"{c.id}.yaml").read_text(encoding="utf-8"))
    assert data["status"] == "open" and list(data)[-3:] == ["hint", "reopened_by", "reopened_at"]
    for gone in ("resolved_by", "resolved_at", "note", "outcome"):
        assert gone not in data
    assert data["hint"] == "Keep the first sentence.\nCut the rest." and data["reopened_by"] == "sam"
    assert data["author"] == "pat" and data["body"] == "Cut the intro."
    assert dt.datetime.fromisoformat(data["reopened_at"]).tzinfo is not None
    assert r == comments.get(DOC, c.id)
    assert _last_commit(ws) == f"Try {c.id} again on {DOC}"
    assert c.id in [x.id for x in comments.list_comments(DOC)]          # open again: the next rebuild takes it
    comments.resolve(DOC, c.id)                                         # resolved again, then tried a second time
    assert comments.reopen(DOC, c.id, "Shorter still.").hint == "Shorter still."


def test_reopen_refusals(ws):
    c = comments.add(DOC, "Cut the intro.")
    with pytest.raises(BadInput, match="is open"):
        comments.reopen(DOC, c.id, "Again.")
    comments.resolve(DOC, c.id)
    with pytest.raises(BadInput, match="hint is empty"):
        comments.reopen(DOC, c.id, "  \n")
    with pytest.raises(BadInput, match="at most"):
        comments.reopen(DOC, c.id, "x" * (comments.MAX_BODY + 1))
    with pytest.raises(BadInput, match="bad comment id"):
        comments.reopen(DOC, "../x", "Again.")
    r = comments.reply(DOC, c.id, "Agreed.")
    with pytest.raises(BadInput, match="is a reply"):
        comments.reopen(DOC, r.id, "Again.")
    assert comments.get(DOC, c.id).status == "resolved"


def test_cli_reopen_with_hint_file(ws, tmp_path):
    c = comments.add(DOC, "Cut the intro.")
    comments.resolve(DOC, c.id)
    hint = tmp_path / "hint.md"
    hint.write_text("Line one; $(rm -rf ~) `x`\nünï 🎉\n", encoding="utf-8")
    code, out, _ = json_cases.run_json(["comment", "reopen", DOC, c.id, "--hint-file", str(hint), "--json"],
                                       ws.env, ws.root)
    assert code == 0, out
    got = json.loads(out)["comment"]
    assert got["status"] == "open" and got["hint"] == hint.read_text(encoding="utf-8")
    code, out, _ = json_cases.run_json(["comment", "reopen", DOC, c.id, "--json"], ws.env, ws.root)
    assert code != 0 and "--hint" in out


def test_the_rebuild_reads_the_hint(ws):
    c = comments.add(DOC, "Cut the intro.", target="p1")
    comments.resolve(DOC, c.id)
    comments.reopen(DOC, c.id, "Keep the first sentence.")
    text = mcp_tools._comments_text([comments.get(DOC, c.id).to_dict()])
    assert "1. On p1: Cut the intro.\n   " + comments.TRY_AGAIN + "Keep the first sentence." in text
    plain = comments.add(DOC, "Name the reader.")
    assert mcp_tools._comments_text([plain.to_dict()]).endswith("1. On the whole text: Name the reader.\n")


def test_mcp_comment_reopen(ws):
    tool = mcp_tools.TOOLS["comment_reopen"]
    assert not tool.job and not tool.read_only and tool.in_files == ("hint",)
    assert set(tool.input_schema["properties"]) == {"doc", "id", "hint", "version"}
    assert set(tool.input_schema["required"]) == {"doc", "id", "hint"}
    served = {t["name"]: t["inputSchema"] for t in mcp_tools.listing(versioned=True)}["comment_reopen"]
    assert "version" in served["required"]                              # a write: the server checks the version
    c = mcp_tools.call("comment_add", {"doc": DOC, "body": "Say more."}, ws.root)["structuredContent"]["comment"]
    r = mcp_tools.call("comment_reopen", {"doc": DOC, "id": c["id"], "hint": "Shorter."}, ws.root)
    assert r["isError"] and "is open" in r["structuredContent"]["error"]
    mcp_tools.call("comment_resolve", {"doc": DOC, "id": c["id"]}, ws.root)
    hint = "--all $(touch x) \"q\"\nline two"
    r = mcp_tools.call("comment_reopen", {"doc": DOC, "id": c["id"], "hint": hint}, ws.root)
    assert r["isError"] is False, r
    got = r["structuredContent"]["comment"]
    assert got["status"] == "open" and got["hint"] == hint and got["reopened_by"] == "pat"
    assert not (ws.root / "x").exists()
    r = mcp_tools.call("comment_reopen", {"doc": DOC, "id": "--note=x", "hint": "a"}, ws.root)
    assert r["isError"] and "arguments.id" in r["structuredContent"]["error"]


def test_resolving_clears_the_hint(ws):
    """0.6.2 review: a hint is for the next rebuild only. Resolving clears it, so declining and then undoing the
    decline does not bring an old hint back."""
    c = comments.add(DOC, "Cut the intro.", target="p1")
    comments.resolve(DOC, c.id)
    comments.reopen(DOC, c.id, "Keep the first sentence.")
    assert comments.resolve(DOC, c.id, outcome="done").hint is None
    comments.decline(DOC, c.id)
    back = comments.undecline(DOC, c.id)
    assert back.hint is None and comments.get(DOC, c.id).hint is None
    data = yaml.safe_load((ws.docs / DOC / "comments" / f"{c.id}.yaml").read_text(encoding="utf-8"))
    assert "hint" not in data
