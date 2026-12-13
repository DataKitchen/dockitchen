"""`dockitchen connect model --set-role ROLE=MODEL` (Step 2.5, Task 6): a text edit of one key, nothing else moves."""
from __future__ import annotations

import pytest

from dockitchen.cli import main
from dockitchen.workspace import FILE

BASE = """# the workspace
name: demo   # keep me
org:
  name: acme
  path: org

defaults:
  # the models
  models:
    writer: claude-haiku-5-5   # cheap while testing
    reviewer: claude-opus-5-5
  meta_review:
    k: 1
zed: 1
"""


@pytest.fixture
def ws(tmp_workspace, monkeypatch):
    def make(text):
        root = tmp_workspace()
        (root / FILE).write_bytes(text.encode())
        monkeypatch.chdir(root)
        return root / FILE
    return make


def run(capsys, *args):
    capsys.readouterr()
    code = main(["connect", "model", *args])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_set_role_edits_one_key_only(ws, capsys):
    f = ws(BASE.replace("org:\n  name: acme\n  path: org\n", ""))
    code, out, _ = run(capsys, "--set-role", "writer=claude-sonnet-5-5")
    assert (code, out.strip()) == (0, "defaults.models.writer: claude-sonnet-5-5")
    old, new = BASE.replace("org:\n  name: acme\n  path: org\n", "").splitlines(True), f.read_text().splitlines(True)
    assert len(old) == len(new)
    diff = [(a, b) for a, b in zip(old, new) if a != b]
    assert diff == [("    writer: claude-haiku-5-5   # cheap while testing\n",
                     "    writer: claude-sonnet-5-5  # cheap while testing\n")]


def test_set_role_adds_a_missing_key_and_section(ws, capsys):
    f = ws(BASE.replace("org:\n  name: acme\n  path: org\n", ""))
    assert run(capsys, "--set-role", "judge=claude-opus-5-5")[:2] == (0, "defaults.models.meta-review: claude-opus-5-5\n")
    new = f.read_text()
    assert new.replace("    meta-review: claude-opus-5-5\n", "", 1) == BASE.replace("org:\n  name: acme\n  path: org\n", "")
    assert "    reviewer: claude-opus-5-5\n    meta-review: claude-opus-5-5\n  meta_review:" in new
    g = ws("name: demo\n# end")
    assert run(capsys, "--set-role", "writer=m")[0] == 0
    assert g.read_text() == "name: demo\n# end\ndefaults:\n  models:\n    writer: m\n"
    h = ws("defaults:\n  meta_review:\n    k: 1\n")
    assert run(capsys, "--set-role", "writer=m")[0] == 0
    assert h.read_text() == "defaults:\n  meta_review:\n    k: 1\n  models:\n    writer: m\n"
    e = ws("")
    assert run(capsys, "--set-role", "writer=m")[0] == 0
    assert e.read_text() == "defaults:\n  models:\n    writer: m\n"


def test_set_role_keeps_crlf_and_the_rest_of_the_file(ws, capsys):
    text = BASE.replace("\n", "\r\n")
    f = ws(text)
    assert run(capsys, "--set-role", "reviewer=claude-sonnet-5-5")[0] == 0
    assert f.read_bytes() == text.replace("reviewer: claude-opus-5-5", "reviewer: claude-sonnet-5-5").encode()


@pytest.mark.parametrize("text", [
    "defaults: {models: {writer: a}}\n",
    "defaults:\n  models: {writer: a}\n",
    "defaults:\n  models:\n",
    "defaults:\n",
    "defaults:\n  models:\n    writer: |\n      a\n",
    "defaults: 3\n",
])
def test_set_role_refuses_flow_mapping(ws, capsys, text):
    f = ws(text)
    code, out, err = run(capsys, "--set-role", "writer=claude-sonnet-5-5")
    assert code == 2 and "edit defaults.models in dockitchen.workspace.yaml by hand" in err
    assert f.read_text() == text


@pytest.mark.parametrize("arg", ["writer", "=x", "nobody=x", "writer=", "writer=a b", "writer=a\nb", "writer=x: y",
                                 "writer=#x"])
def test_set_role_bad_arguments(ws, capsys, arg):
    f = ws(BASE)
    code, out, err = run(capsys, "--set-role", arg)
    assert code == 2 and err and f.read_text() == BASE


def test_set_role_goes_alone_and_json(ws, capsys):
    ws(BASE)
    assert run(capsys, "anthropic", "--set-role", "writer=a")[0] == 2
    capsys.readouterr()
    assert main(["connect", "model", "--set-role", "writer=claude-sonnet-5-5", "--json"]) == 0
    import json
    assert json.loads(capsys.readouterr().out)["lines"] == ["defaults.models.writer: claude-sonnet-5-5"]


def _repo(ws_file, tmp_path, mode):
    import subprocess
    root = ws_file.parent
    ws_file.write_text(f"git:\n  sync: {mode}\n" + BASE.replace("org:\n  name: acme\n  path: org\n", ""))
    run = lambda *a, cwd=root: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()  # noqa: E731
    run("init", "-q", "-b", "main")
    run("-c", "user.name=T", "-c", "user.email=t@e.x", "add", "-A")
    run("-c", "user.name=T", "-c", "user.email=t@e.x", "commit", "-qm", "start")
    origin = tmp_path / "o.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    run("remote", "add", "origin", str(origin))
    run("push", "-q", "-u", "origin", "main")
    return run, origin


def test_set_role_auto_commits_and_pushes_only_the_file(ws, capsys, tmp_path, monkeypatch):
    f = ws("")
    for k in ("NAME", "EMAIL"):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", "t@e.x" if k == "EMAIL" else "T")
        monkeypatch.setenv(f"GIT_COMMITTER_{k}", "t@e.x" if k == "EMAIL" else "T")
    monkeypatch.delenv("DOCKITCHEN_SYNC", raising=False)
    run, origin = _repo(f, tmp_path, "auto")
    (f.parent / "other.txt").write_text("untracked\n")
    capsys.readouterr()
    assert main(["connect", "model", "--set-role", "writer=claude-sonnet-5-5", "--json"]) == 0
    import json
    out = json.loads(capsys.readouterr().out)
    assert out["commit"] and out["pushed"] is True
    assert run("log", "-1", "--format=%s") == "DocKitchen: set writer model"
    assert run("show", "--name-only", "--format=", "HEAD") == FILE
    assert run("status", "--porcelain") == "?? other.txt"
    assert run("rev-parse", "HEAD") == run("--git-dir", str(origin), "rev-parse", "main", cwd=f.parent)


def test_set_role_auto_refuses_a_dirty_file(ws, capsys, tmp_path, monkeypatch):
    f = ws("")
    monkeypatch.delenv("DOCKITCHEN_SYNC", raising=False)
    _repo(f, tmp_path, "auto")
    f.write_text(f.read_text() + "# edit\n")
    code, out, err = run(capsys, "--set-role", "writer=a")
    assert code == 2 and "uncommitted changes" in err


def test_set_role_manual_only_writes(ws, capsys, tmp_path, monkeypatch):
    import json
    f = ws("")
    monkeypatch.delenv("DOCKITCHEN_SYNC", raising=False)
    run, _ = _repo(f, tmp_path, "manual")
    head = run("rev-parse", "HEAD")
    capsys.readouterr()
    assert main(["connect", "model", "--set-role", "writer=claude-sonnet-5-5", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["commit"] is None
    assert run("rev-parse", "HEAD") == head and run("status", "--porcelain", "--", FILE).endswith(FILE)


def _auto(ws, tmp_path, monkeypatch):
    f = ws("")
    for k in ("NAME", "EMAIL"):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", "t@e.x" if k == "EMAIL" else "T")
        monkeypatch.setenv(f"GIT_COMMITTER_{k}", "t@e.x" if k == "EMAIL" else "T")
    monkeypatch.delenv("DOCKITCHEN_SYNC", raising=False)
    run, origin = _repo(f, tmp_path, "auto")
    return f, run, origin


def test_set_role_failed_commit_puts_the_file_back(ws, capsys, tmp_path, monkeypatch):
    f, git_, _ = _auto(ws, tmp_path, monkeypatch)
    hook = f.parent / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho refused >&2\nexit 1\n")
    hook.chmod(0o755)
    before = f.read_bytes()
    code, out, err = run(capsys, "--set-role", "writer=claude-sonnet-5-5")
    assert code == 2 and "commit failed" in err
    assert f.read_bytes() == before and git_("status", "--porcelain") == ""


def test_set_role_rejected_push_under_json_warns(ws, capsys, tmp_path, monkeypatch):
    import json
    import subprocess
    f, _git, origin = _auto(ws, tmp_path, monkeypatch)
    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    capsys.readouterr()
    code = main(["connect", "model", "--set-role", "writer=claude-sonnet-5-5", "--json"])
    obj = json.loads(capsys.readouterr().out)
    assert code == 0 and obj["commit"] and obj["pushed"] is False and obj["warnings"]
    assert subprocess.run(["git", "log", "-1", "--format=%s"], cwd=f.parent, capture_output=True, text=True).stdout.strip() \
        == "DocKitchen: set writer model"
