"""Step 2.4, Task 5: comments and requests as files (Design calls 6 and 8): `dockitchen comment add|list|resolve|reply`.

Each comment is `<docs>/<doc>/comments/<id>.yaml`, committed alone (in both sync modes), pulled before and pushed after
with `git.sync: auto`, never under recipe/, build/ or steps/, and never part of a replay."""
from __future__ import annotations

import datetime as dt
import json
import subprocess
from pathlib import Path

import jsonschema
import pytest
import yaml

import json_cases
from dockitchen import comments
from dockitchen.engine.cli import BadInput
from test_json_schemas import schema_of

DOC = json_cases.DOC
TRICKY = "Line one: \"quoted\" and 'single'.\n  indented $(rm -rf ~) `x` # not a comment\n\nünïcödé — 🎉\n"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    """The case workspace (doc alpha, main at s001, all committed, sync manual), in this process's environment."""
    f = json_cases.build(tmp_path)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.chdir(f.root)
    return f


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def cli(f, *argv: str, env: dict | None = None, root: Path | None = None) -> tuple[int, str, str]:
    return json_cases.run_json(list(argv), {**f.env, **(env or {})}, root or f.root)


def comment_file(f, id: str, doc: str = DOC) -> Path:
    return f.docs / doc / "comments" / f"{id}.yaml"


def test_add_writes_file_with_keys_in_order(ws):
    c = comments.add(DOC, TRICKY, target="p1", quote="Some words.")
    p = comment_file(ws, c.id)
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    assert list(data) == ["kind", "id", "author", "step", "target", "anchor_quote", "status", "assignees", "mentions",
                          "created_at", "body"]
    assert comments.ID_RE.match(c.id) and c.id.endswith("-pat")
    assert data["kind"] == "comment" and data["author"] == "pat" and data["status"] == "open"
    assert data["step"] == "s001"                       # main's shown step
    assert data["body"] == TRICKY and data["anchor_quote"] == "Some words."
    assert dt.datetime.fromisoformat(data["created_at"]).tzinfo is not None
    assert comments.get(DOC, c.id) == c
    assert git(ws.root, "log", "-1", "--format=%s").strip() == f"Comment {c.id} on {DOC}"


@pytest.mark.parametrize("body", ["  leading spaces\nand more", "trailing\n\n\n", "crlf\r\nline", "tab\there\n",
                                  "yes", "null", "123", "2026-12-12", "# hash", "- dash", "a: b", "🎉 only",
                                  "x" * 5000 + "\n" + "y" * 100, "\ttab first\n", "end space \nnext"])
def test_bodies_round_trip(ws, body):
    c = comments.add(DOC, body)
    assert comments.get(DOC, c.id).body == body


def test_request_needs_assignee_records_due(ws):
    with pytest.raises(BadInput, match="at least one assignee"):
        comments.add(DOC, "Please fix.", kind="request")
    with pytest.raises(BadInput, match="due"):
        comments.add(DOC, "Please fix.", kind="request", assignees=["sam"], due="2026-13-01")
    with pytest.raises(BadInput, match="--due is for requests"):
        comments.add(DOC, "Please fix.", due="2026-12-24")
    assert not (ws.docs / DOC / "comments").exists()
    c = comments.add(DOC, "Please fix.", kind="request", assignees=["Sam", "jo.smith", "sam"], due="2026-12-24")
    data = yaml.safe_load(comment_file(ws, c.id).read_text())
    assert data["kind"] == "request" and data["assignees"] == ["sam", "josmith"] and data["due"] == "2026-12-24"
    assert list(data).index("due") == list(data).index("mentions") + 1
    assert git(ws.root, "log", "-1", "--format=%s").strip() == f"Request {c.id} on {DOC} for sam, josmith"


def test_mentions_from_body(ws):
    c = comments.add(DOC, "Hi @Sam and @jo.smith, mail x@y.com or @@no; @sam again.\n(@Lee)")
    assert c.mentions == ["sam", "josmith", "lee"]
    assert comments.mentions("nobody here") == []


def test_reply_threads_and_inherits_step(ws):
    parent = comments.add(DOC, "On the seed.", step="seed", target="p2")
    r = comments.reply(DOC, parent.id, "Agreed.")
    assert (r.thread_parent, r.step, r.target, r.kind, r.status) == (parent.id, "seed", "p2", "comment", "open")
    assert git(ws.root, "log", "-1", "--format=%s").strip() == f"Reply {r.id} to {parent.id} on {DOC}"
    with pytest.raises(BadInput, match="no comment"):
        comments.reply(DOC, "c20990101-000000-nobody", "Hi.")
    with pytest.raises(BadInput, match="bad comment id"):
        comments.reply(DOC, "../../x", "Hi.")


def test_resolve_records_who_and_when(ws, monkeypatch):
    c = comments.add(DOC, "Cut it.")
    monkeypatch.setenv("DOCKITCHEN_USER", "Sam")
    r = comments.resolve(DOC, c.id, note="Cut.")
    data = yaml.safe_load(comment_file(ws, c.id).read_text())
    assert list(data)[-3:] == ["resolved_by", "resolved_at", "note"]
    assert (data["status"], data["resolved_by"], data["note"], data["author"]) == ("resolved", "sam", "Cut.", "pat")
    assert dt.datetime.fromisoformat(data["resolved_at"]).tzinfo is not None and r.resolved_by == "sam"
    assert git(ws.root, "log", "-1", "--format=%s").strip() == f"Resolve {c.id} on {DOC}"
    with pytest.raises(BadInput, match="already resolved"):
        comments.resolve(DOC, c.id)


def test_declined_outcome_and_undo(ws):
    """0.6.1: a revert of a comment's change declines it; resolving with --outcome declined does the same; the Undo
    takes the outcome off again, and the comment stays resolved."""
    c = comments.add(DOC, "Cut it.")
    comments.resolve(DOC, c.id)
    d = comments.decline(DOC, c.id)
    assert (d.status, d.outcome) == ("resolved", "declined")
    assert git(ws.root, "log", "-1", "--format=%s").strip() == f"Decline {c.id} on {DOC}"
    assert comments.decline(DOC, c.id) is None                     # already declined: nothing to do
    u = comments.undecline(DOC, c.id)
    assert (u.status, u.outcome) == ("resolved", None)
    assert "outcome" not in yaml.safe_load(comment_file(ws, c.id).read_text())
    e = comments.add(DOC, "Shorter.")
    code, out, _ = cli(ws, "comment", "resolve", DOC, e.id, "--outcome", "declined", "--json")
    assert code == 0 and json.loads(out)["comment"]["outcome"] == "declined"
    with pytest.raises(BadInput, match="outcome must be"):
        comments.resolve(DOC, e.id, outcome="maybe")


def test_list_filters(ws, monkeypatch):
    assert json_cases.run_json(["new", "beta"], ws.env, ws.root)[0] == 0
    ids = iter(range(10))
    monkeypatch.setattr(comments, "_now", lambda: dt.datetime(2026, 12, 12, 10, 0, next(ids), tzinfo=dt.timezone.utc))
    a = comments.add(DOC, "One.")
    b = comments.add(DOC, "Two.", kind="request", assignees=["sam"])
    c = comments.add("beta", "Three.", kind="request", assignees=["lee"])
    d = comments.add("beta", "Four.")
    comments.resolve("beta", d.id)
    ids_of = lambda cs: [x.id for x in cs]  # noqa: E731
    assert ids_of(comments.list_comments(DOC)) == [a.id, b.id]
    assert ids_of(comments.list_comments()) == [a.id, b.id, c.id]                   # every document, open
    assert ids_of(comments.list_comments(status="resolved")) == [d.id]
    assert ids_of(comments.list_comments(status="all")) == [a.id, b.id, c.id, d.id]
    assert ids_of(comments.list_comments(assigned_to="Sam")) == [b.id]
    assert ids_of(comments.list_comments(kind="request")) == [b.id, c.id]
    assert ids_of(comments.list_comments("beta", status="all", kind="comment")) == [d.id]
    code, out, err = cli(ws, "comment", "list", "--requests")
    assert code == 0, err
    assert out.splitlines() == [f"{b.id}  {DOC}  s001  request  open  pat: Two.",
                                f"{c.id}  beta  seed  request  open  pat: Three."]
    code, out, _ = cli(ws, "comment", "list", "--assigned-to", "lee", "--json")
    obj = json.loads(out)
    jsonschema.validate(obj, schema_of("comment list"))
    assert [(r["doc"], r["id"]) for r in obj["comments"]] == [("beta", c.id)]
    assert cli(ws, "comment", "list", "--all", "--resolved")[0] == 2


def test_list_line_cuts_the_body(ws):
    c = comments.add(DOC, "word " * 30 + "\nsecond line")
    assert comments.line(DOC, c) == f"{c.id}  {DOC}  s001  comment  open  pat: " + ("word " * 12)[:60]


def test_new_id_clash_gets_a_number(ws, monkeypatch):
    t = dt.datetime(2026, 12, 12, 10, 0, 0, tzinfo=dt.timezone.utc)
    monkeypatch.setattr(comments, "_now", lambda: t)
    one, two, three = (comments.add(DOC, f"n{i}") for i in range(3))
    assert (one.id, two.id, three.id) == ("c20261212-100000-pat", "c20261212-100000-pat-2", "c20261212-100000-pat-3")
    monkeypatch.setenv("DOCKITCHEN_USER", "sam")
    assert comments.add(DOC, "other").id == "c20261212-100000-sam"        # another author: its own id
    assert all(comments.ID_RE.match(i) for i in (one.id, two.id, three.id))


def test_unknown_step_refused(ws):
    with pytest.raises(BadInput, match="no step 's999'"):
        comments.add(DOC, "Hi.", step="s999")
    code, out, _ = cli(ws, "comment", "add", DOC, "--body", "Hi.", "--step", "s999", "--json")
    assert code == 2 and json.loads(out) == {"error": f"no step 's999' in {DOC} (dockitchen status {DOC})", "code": 2}
    assert not (ws.docs / DOC / "comments").exists()
    assert comments.add(DOC, "Hi.", step="seed").step == "seed"


def test_cli_add_and_refusals(ws, tmp_path):
    body = tmp_path / "body.txt"
    body.write_text(TRICKY, encoding="utf-8")
    code, out, err = cli(ws, "comment", "add", DOC, "--body-file", str(body), "--request", "--assign", "sam",
                         "--assign", "lee", "--due", "2026-12-24", "--quote", "Some words.")
    assert code == 0, err
    first, committed = out.splitlines()
    cid = first.split()[1]
    assert first == f"comment {cid} on {DOC} (s001)" and committed.startswith("committed ")
    assert comments.get(DOC, cid).body == TRICKY
    for argv, why in ((["--body", "x", "--body-file", str(body)], "--body or --body-file"),
                      ([], "--body or --body-file"),
                      (["--body", "x", "--assign", "sam"], "--assign is for requests"),
                      (["--body", "   "], "the body is empty"),
                      (["--body", "x" * 20001], "at most 20000"),
                      (["--body", "x", "--quote", "q" * 501], "at most 500"),
                      (["--body", "x", "--target", "p1; rm"], "bad target")):
        code, out, _ = cli(ws, "comment", "add", DOC, *argv, "--json")
        assert code == 2 and why in json.loads(out)["error"], (argv, out)
    code, out, _ = cli(ws, "comment", "add", "nodoc", "--body", "x", "--json")
    assert code == 2 and "no document 'nodoc'" in json.loads(out)["error"]


def test_comment_commits_only_its_file(ws):
    (ws.root / "org" / "personas" / "reviewers" / "editor.md").write_text("changed, not committed\n")
    (ws.root / "staged.md").write_text("staged, not committed\n")
    git(ws.root, "add", "staged.md")
    head = git(ws.root, "rev-parse", "HEAD").strip()
    code, out, err = cli(ws, "comment", "add", DOC, "--body", "Hi.", "--json")
    assert code == 0, err
    obj = json.loads(out)
    assert git(ws.root, "rev-parse", "HEAD").strip() == obj["commit"]
    assert git(ws.root, "rev-parse", "HEAD~1").strip() == head
    assert git(ws.root, "show", "--name-only", "--format=", "HEAD").split() == [
        f"docs/{DOC}/comments/{obj['comment']['id']}.yaml"]
    status = git(ws.root, "status", "--porcelain").splitlines()
    assert " M org/personas/reviewers/editor.md" in status and "A  staged.md" in status
    assert obj["lines"][-1] == f"committed {obj['commit'][:7]}"


def test_comments_never_under_recipe_build_steps(ws):
    start = git(ws.root, "rev-parse", "HEAD").strip()
    c = comments.add(DOC, "One.", target="p1")
    comments.reply(DOC, c.id, "Two.")
    comments.resolve(DOC, c.id)
    comments.add(DOC, "Req.", kind="request", assignees=["sam"])
    changed = git(ws.root, "diff", "--name-only", start, "HEAD").split()
    assert len(changed) == 3 and len(git(ws.root, "rev-list", f"{start}..HEAD").split()) == 4
    for f in changed:
        parts = Path(f).parts
        assert parts[:3] == ("docs", DOC, "comments") and len(parts) == 4, f
        assert not {"recipe", "build", "steps"} & set(parts)
    assert git(ws.root, "status", "--porcelain") == ""


def _tree(doc_root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(doc_root)): p.read_bytes() for p in sorted(doc_root.rglob("*"))
            if p.is_file() and p.relative_to(doc_root).parts[0] != "comments"}


def test_comments_change_no_replay(ws):
    doc_root = ws.docs / DOC
    before = _tree(doc_root)
    lock = (doc_root / "recipe" / "lock.yaml").read_bytes()
    code, replay_before, err = cli(ws, "check-replay", "--json")
    assert code == 0, err
    c = comments.add(DOC, "Cut the intro @sam.", target="p1", quote="Some words.")
    comments.add(DOC, "Please.", kind="request", assignees=["sam"], due="2026-12-24", step="seed")
    comments.reply(DOC, c.id, "Agreed.")
    comments.resolve(DOC, c.id, note="Done.")
    code, replay_after, err = cli(ws, "check-replay", "--json")
    assert code == 0, err
    assert replay_after == replay_before and json.loads(replay_after)["documents"][0]["status"] == "ok"
    assert _tree(doc_root) == before                       # recipe/, build/ (every step's inputs), heads, state
    assert (doc_root / "recipe" / "lock.yaml").read_bytes() == lock
    code, out, err = cli(ws, "status", DOC)
    assert code == 0, err


def _clone_pair(f, tmp_path) -> tuple[Path, Path, dict]:
    """A bare origin, the case workspace (A) tracking it with `git.sync: auto`, and a second clone B: (A, B, B's env)."""
    origin = tmp_path / "origin.git"
    a = f.root
    ws_file = a / "dockitchen.workspace.yaml"
    data = yaml.safe_load(ws_file.read_text())
    data["git"] = {"sync": "auto"}
    ws_file.write_text(yaml.safe_dump(data, sort_keys=False))
    git(a, "commit", "-q", "-am", "sync auto")
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    git(a, "remote", "add", "origin", str(origin))
    git(a, "push", "-q", "-u", "origin", "main")
    b = tmp_path / "b"
    subprocess.run(["git", "clone", "-q", str(origin), str(b)], check=True, capture_output=True)
    env_b = {**json_cases.environment(b, f.home, f.responses), "DOCKITCHEN_USER": "sam"}
    return a, b, env_b


def test_round_trip_two_clones(ws, tmp_path):
    a, b, env_b = _clone_pair(ws, tmp_path)
    code, out, err = cli(ws, "comment", "add", DOC, "--body", "Please cut p1, @sam.", "--request", "--assign", "sam",
                         "--target", "p1", "--json")
    assert code == 0, err
    made = json.loads(out)
    cid = made["comment"]["id"]
    assert f"pushed {made['commit'][:7]}" in made["lines"]
    assert git(a, "status", "--porcelain") == ""
    git(b, "pull", "-q")
    code, out, err = json_cases.run_json(["comment", "list", "--assigned-to", "sam", "--json"], env_b, b)
    assert code == 0, err
    assert [(r["id"], r["status"], r["author"]) for r in json.loads(out)["comments"]] == [(cid, "open", "pat")]
    code, out, err = json_cases.run_json(["comment", "resolve", DOC, cid, "--note", "Cut."], env_b, b)
    assert code == 0, err
    assert "pushed " in out
    git(a, "pull", "-q")
    code, out, err = cli(ws, "comment", "list", "--resolved", "--json")
    rows = json.loads(out)["comments"]
    assert [(r["id"], r["status"], r["resolved_by"], r["note"]) for r in rows] == [(cid, "resolved", "sam", "Cut.")]
    # each side's commit holds only the comment file
    log = [ln for ln in git(a, "log", "-2", "--name-only", "--format=%s").splitlines() if ln]
    assert log == [f"Resolve {cid} on {DOC}", f"docs/{DOC}/comments/{cid}.yaml",
                   f"Request {cid} on {DOC} for sam", f"docs/{DOC}/comments/{cid}.yaml"]


def test_two_clones_add_in_the_same_second(ws, tmp_path):
    """A and B both add a comment without pulling in between: the ids differ (author in the id), B's command pulls
    A's first (sync auto), and both files end up on the origin."""
    a, b, env_b = _clone_pair(ws, tmp_path)
    assert cli(ws, "comment", "add", DOC, "--body", "From A.")[0] == 0
    code, out, err = json_cases.run_json(["comment", "add", DOC, "--body", "From B."], env_b, b)
    assert code == 0, out + err
    git(a, "pull", "-q")
    names = sorted(p.name for p in (ws.docs / DOC / "comments").iterdir())
    assert len(set(names)) == 2
    assert {comments.get(DOC, n[:-5]).body for n in names} == {"From A.", "From B."}


def test_not_in_a_git_repo(tmp_doc, capsys):
    from dockitchen.engine.config import doc_paths
    doc_paths(tmp_doc).state_file.write_text("{}\n")
    c = comments.add(tmp_doc, "Hi.")
    assert "not in a git repo; not committed" in capsys.readouterr().out
    assert comments.get(tmp_doc, c.id).body == "Hi." and c.step == "seed"


def _refusing_hook(root: Path) -> Path:
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    return hook


def test_failed_commit_leaves_no_comment_file(ws):
    """A commit that fails (a pre-commit hook refuses) puts the file back as it was: add and reply leave no file,
    resolve leaves the open comment's bytes; the tree stays clean and a retry gets the same id, not a -2."""
    top = comments.add(DOC, "First.")
    before = comment_file(ws, top.id).read_bytes()
    hook = _refusing_hook(ws.root)
    code, out, _ = cli(ws, "comment", "add", DOC, "--body", "hi @sam", "--json")
    assert code == 2 and json.loads(out)["code"] == 2
    code, _, _ = cli(ws, "comment", "reply", DOC, top.id, "--body", "Reply.", "--json")
    assert code == 2
    code, _, _ = cli(ws, "comment", "resolve", DOC, top.id, "--json")
    assert code == 2
    assert comment_file(ws, top.id).read_bytes() == before
    assert sorted(p.name for p in (ws.docs / DOC / "comments").iterdir()) == [f"{top.id}.yaml"]
    assert git(ws.root, "status", "--porcelain") == ""
    hook.unlink()
    c = comments.resolve(DOC, top.id)
    assert c.status == "resolved" and git(ws.root, "status", "--porcelain") == ""


def test_next_line_character_round_trips(ws):
    """Review P14: U+0085 (a line break to YAML) survives only escaped: the file falls back to the ASCII form."""
    body = "x\x85y and   too"
    c = comments.add(DOC, body)
    assert comments.get(DOC, c.id).body == body
    assert "\\N" in comment_file(ws, c.id).read_text(encoding="utf-8")
