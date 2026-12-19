"""Step 2.6, Task 35: team documents refuse local steps; `check-writer` warns (never blocks) on commits that changed a
team document's server-only files without a good SSH signature."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest
import yaml

import json_cases
from dockitchen import onlywriter, workspace

DOC = json_cases.DOC
STEP = ["add", DOC, "revise", "--after", "s001", "--body", "Tighten it."]


@pytest.fixture
def ws(tmp_path):
    return json_cases.build(tmp_path)


def set_team(f, value) -> None:
    p = f.root / workspace.FILE
    data = yaml.safe_load(p.read_text())
    data["team_documents"] = value
    p.write_text(yaml.safe_dump(data))


def cli(f, *argv: str, env: dict | None = None) -> tuple[int, str, str]:
    full = {**os.environ, **f.env}
    for k in (*json_cases.UNSET, "DOCKITCHEN_SERVER"):
        full.pop(k, None)
    p = subprocess.run([sys.executable, "-m", "dockitchen", *argv], cwd=f.root, env={**full, **(env or {})},
                       capture_output=True, text=True, encoding="utf-8")
    return p.returncode, p.stdout, p.stderr


def git(f, *args: str, env: dict | None = None) -> str:
    return subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, text=True,
                          env={**os.environ, **f.env, **(env or {})}).stdout.strip()


def steps(f) -> list[str]:
    return sorted(p.name for p in (f.docs / DOC / "build").iterdir())


def commit_file(f, rel: str, text: str = "x\n", *signed: str) -> str:
    p = f.root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    git(f, "add", "-A")
    git(f, *signed, "commit", "-q", "-m", f"change {rel}")
    return git(f, "rev-parse", "HEAD")


STEP_FILE = f"docs/{DOC}/recipe/steps/s099-revise.md"


def test_local_step_on_team_doc_refused(ws):
    set_team(ws, [DOC])
    before = steps(ws)
    code, out, err = cli(ws, *STEP)
    assert code == 2
    assert onlywriter.REFUSAL.format(doc=DOC) in out + err
    assert steps(ws) == before
    set_team(ws, ["other"])
    assert cli(ws, *STEP)[0] == 0
    set_team(ws, [DOC])
    code, out, err = cli(ws, *STEP, env={"DOCKITCHEN_SERVER": "1"})
    assert code == 0, out + err


def test_team_documents_default_none(ws):
    assert workspace.settings(ws.root).team_documents == ()
    assert not onlywriter.is_team(workspace.settings(ws.root), DOC)
    assert cli(ws, *STEP)[0] == 0


def test_team_documents_all(ws):
    set_team(ws, "all")
    code, out, err = cli(ws, *STEP)
    assert code == 2 and onlywriter.REFUSAL.format(doc=DOC) in out + err


def test_unsigned_step_commit_warns(ws):
    set_team(ws, [DOC])
    base = git(ws, "rev-parse", "HEAD")
    sha = commit_file(ws, STEP_FILE)
    code, out, err = cli(ws, "check-writer", "--base", base, "--head", "HEAD")
    assert code == 0
    lines = [ln for ln in out.splitlines() if sha[:12] in ln]
    assert len(lines) == 1 and "warning" in lines[0] and STEP_FILE in lines[0]


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="ssh-keygen missing")
def test_signed_step_commit_passes(ws, tmp_path):
    set_team(ws, [DOC])
    key = tmp_path / "key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key), "-C", "server@example.com"], check=True)
    signers = tmp_path / "signers"
    signers.write_text(f"server@example.com {(tmp_path / 'key.pub').read_text()}")
    base = git(ws, "rev-parse", "HEAD")
    commit_file(ws, STEP_FILE, "x\n", "-c", "gpg.format=ssh", "-c", f"user.signingkey={key}", "-c", "commit.gpgsign=true")
    code, out, err = cli(ws, "check-writer", "--base", base, "--head", "HEAD", "--signers", str(signers))
    assert code == 0 and "warning" not in out, out + err
    # the same range without the signers file cannot verify it, so it warns
    assert "warning" in cli(ws, "check-writer", "--base", base, "--head", "HEAD")[1]


def test_check_writer_ignores_other_paths(ws):
    set_team(ws, [DOC])
    base = git(ws, "rev-parse", "HEAD")
    commit_file(ws, "docs/other/recipe/steps/s001-x.md")                 # not a team document
    commit_file(ws, f"docs/{DOC}/notes.md")                                # a team document, not a watched file
    code, out, err = cli(ws, "check-writer", "--base", base, "--head", "HEAD")
    assert code == 0 and "warning" not in out, out + err
    assert onlywriter.check_range(ws.root, base, "HEAD", signers=None) == []


def test_enforce_exits_1(ws):
    set_team(ws, [DOC])
    base = git(ws, "rev-parse", "HEAD")
    commit_file(ws, f"docs/{DOC}/heads.yaml")
    assert cli(ws, "check-writer", "--base", base, "--head", "HEAD")[0] == 0
    assert cli(ws, "check-writer", "--base", base, "--head", "HEAD", "--enforce")[0] == 1


def _docs(f) -> list[str]:
    return sorted(p.name for p in f.docs.iterdir() if p.is_dir())


def test_batch_onto_team_doc_refused_and_writes_nothing(ws, tmp_path):
    set_team(ws, ["fresh-post"])
    csv = tmp_path / "rows.csv"
    csv.write_text("doc,title,audience\nfresh-post,A title,engineers\n")
    before = _docs(ws)
    code, out, err = cli(ws, "batch", "post", str(csv), "--yes")
    assert code == 2 and onlywriter.REFUSAL.format(doc="fresh-post") in out + err
    assert _docs(ws) == before
    set_team(ws, "all")
    code, out, err = cli(ws, "batch", "post", str(csv), "--yes")
    assert code == 2 and _docs(ws) == before
    code, out, err = cli(ws, "batch", "post", str(csv), "--yes", env={"DOCKITCHEN_SERVER": "1"})
    assert code == 0 and "fresh-post" in _docs(ws), out + err


def test_nested_command_checks_its_own_documents(ws, monkeypatch):
    """A step-making command run inside another (depth > 0) is refused for a team document too."""
    from dockitchen.engine import stepcmd
    import argparse
    set_team(ws, [DOC])
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(ws.root))
    monkeypatch.delenv("DOCKITCHEN_SERVER", raising=False)
    monkeypatch.setattr(stepcmd, "_depth", 1)
    with pytest.raises(workspace.WorkspaceError, match="team document"):
        stepcmd.before("add", argparse.Namespace(doc=DOC))


def test_broken_workspace_file_fails_closed(ws, monkeypatch):
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(ws.root))
    monkeypatch.delenv("DOCKITCHEN_SERVER", raising=False)
    (ws.root / workspace.FILE).write_text("team_documents: [unclosed\n")
    workspace._load.cache_clear()
    with pytest.raises(workspace.WorkspaceError, match="team_documents|cannot|read"):
        onlywriter.refuse_local(DOC)
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    onlywriter.refuse_local(DOC)        # a server worker is exempt


def test_no_workspace_file_allows_the_step(tmp_path, monkeypatch):
    """No dockitchen.workspace.yaml anywhere: there is no team_documents list, so no document is a team document and
    the local step goes ahead (fail closed is only for a workspace file that exists but cannot be read)."""
    from dockitchen import userconfig
    monkeypatch.delenv("DOCKITCHEN_WORKSPACE", raising=False)
    monkeypatch.delenv("DOCKITCHEN_SERVER", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(userconfig, "load", lambda: {})       # no `current` workspace either
    with pytest.raises(workspace.WorkspaceError, match="no dockitchen.workspace.yaml"):
        workspace.workspace_root()
    onlywriter.refuse_local(DOC)        # allowed: nothing raised


def test_workspace_folder_without_its_file_allows_the_step(tmp_path, monkeypatch):
    """DOCKITCHEN_WORKSPACE names a folder that has no workspace file: no team documents, so the step is allowed."""
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("DOCKITCHEN_SERVER", raising=False)
    workspace._load.cache_clear()
    onlywriter.refuse_local(DOC)
