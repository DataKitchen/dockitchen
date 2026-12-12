"""Step 2.3, Task 9: `dockitchen ci` regenerates the documents made from repo files that changed, and with --pr opens
one pull request. Fakes only (ruling P4): the fake model backend, a fake `gh` on PATH that records its argv, and a
local bare repo as `origin`; never a real gh call or a real push."""
from __future__ import annotations

import json
import os
import subprocess

import pytest
import yaml

from dockitchen.engine import ci
from dockitchen.engine.cli import main
from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import Step, new_step_path, save_step, set_current
from fakecli import make_cli

DRAFT = "# The API\n\nIt has two calls.\n"
NEW_DRAFT = "# The API\n\nIt has three calls now.\n"


def run(capsys, *argv):
    capsys.readouterr()
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out + out.err


def git(root, *args) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def commit_all(root, msg: str) -> None:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", msg)


@pytest.fixture
def ci_ws(template_ws, capsys):
    """template_ws plus a `spec` template with a file input, notes/api.md, and document `api` made from it with one
    draft run (s001, main), all committed."""
    root, docs = template_ws["root"], template_ws["docs"]
    t = docs / "templates" / "spec"
    t.mkdir()
    (t / "template.yaml").write_text(yaml.safe_dump({
        "name": "spec", "label": "Spec", "version": 1, "voice": "writers/house",
        "inputs": [{"key": "title", "label": "Title", "required": True},
                   {"key": "source", "label": "Source file", "type": "file", "required": True}],
        "brief": "brief.md"}, sort_keys=False))
    (t / "brief.md").write_text("Write about {title}.\n")
    (root / "notes").mkdir()
    (root / "notes" / "api.md").write_text("The API has two calls.\n")
    (root / "notes" / "other.md").write_text("Unwatched.\n")
    code, out = run(capsys, "new", "api", "--template", "spec", "--input", "title=The API",
                    "--input", "source=notes/api.md")
    assert code == 0, out
    save_step(Step(id="s001", after="seed", action="draft", persona="writers/house", body="Draft it.\n",
                   path=new_step_path("api", "s001", "draft")))
    set_current("api", "s001")
    template_ws["responses"].write_text(json.dumps([f"<text>{DRAFT}</text>"]))
    code, out = run(capsys, "run", "api", "s001", "--no-review", "--no-steps")
    assert code == 0, out
    template_ws["responses"].write_text("[]")
    commit_all(root, "the api document")
    return template_ws


def change_source(ws, text: str = "The API has three calls.\n") -> None:
    (ws["root"] / "notes" / "api.md").write_text(text)
    commit_all(ws["root"], "change the api notes")


def runs(doc: str, step: str = "s001") -> list[str]:
    d = doc_paths(doc).build / step / "runs"
    return sorted(p.name for p in d.iterdir() if p.is_dir()) if d.is_dir() else []


def status(root) -> str:
    return git(root, "status", "--porcelain")


def test_ci_plan_lists_docs_for_changed_files(ci_ws, capsys):
    assert ci.watched("api") == {"source": "notes/api.md"}
    change_source(ci_ws)
    assert "notes/api.md" in ci.changed_files("HEAD~1")
    assert ci.plan("HEAD~1") == [ci.CiItem(doc="api", files=["notes/api.md"], skipped=None)]
    (ci_ws["root"] / "notes" / "other.md").write_text("Still unwatched.\n")
    commit_all(ci_ws["root"], "an unwatched file")
    assert ci.plan("HEAD~1") == []
    assert [it.doc for it in ci.plan("HEAD~2")] == ["api"]


def test_ci_writes_nothing_without_yes(ci_ws, capsys):
    change_source(ci_ws)
    seed = doc_paths("api").seed.read_bytes()
    before = runs("api")
    code, out = run(capsys, "ci")
    assert code == 0, out
    assert "api: notes/api.md changed" in out and "s001" in out and "--yes" in out
    assert doc_paths("api").seed.read_bytes() == seed and runs("api") == before
    assert status(ci_ws["root"]) == ""


def test_ci_regenerates_with_yes(ci_ws, capsys):
    change_source(ci_ws)
    before = runs("api")
    ci_ws["responses"].write_text(json.dumps([f"<text>{NEW_DRAFT}</text>"]))
    code, out = run(capsys, "ci", "--yes")
    assert code == 0, out
    seed = doc_paths("api").seed.read_text()
    assert "Source file (notes/api.md):\n\nThe API has three calls.\n" in seed and "two calls" not in seed
    after = runs("api")
    assert len(after) == len(before) + 1
    assert (doc_paths("api").build / "s001" / "runs" / after[-1] / "document.md").read_text().strip().endswith("three calls now.")
    assert yaml.safe_load((doc_paths("api").recipe / "inputs.yaml").read_text())["source"] == "notes/api.md"


@pytest.fixture
def origin(ci_ws, tmp_path):
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
    git(ci_ws["root"], "remote", "add", "origin", str(bare))
    git(ci_ws["root"], "push", "-q", "-u", "origin", "main")
    return bare


@pytest.fixture
def fake_gh(monkeypatch, tmp_path):
    """A `gh` first on PATH: records its argv and the body file's text in gh.json, prints a PR URL."""
    bindir = tmp_path / "ghbin"
    bindir.mkdir()
    log = tmp_path / "gh.json"
    make_cli(bindir, "gh", "import json, sys\n"
             "argv = sys.argv[1:]\n"
             "body = open(argv[argv.index('--body-file') + 1]).read() if '--body-file' in argv else None\n"
             f"open({str(log)!r}, 'w').write(json.dumps({{'argv': argv, 'body': body}}))\n"
             "print('https://git.example.com/acme/docs/pull/7')\n")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return log


def test_ci_pr_branch_commits_pushes_and_calls_gh(ci_ws, origin, fake_gh, capsys):
    change_source(ci_ws)
    git(ci_ws["root"], "push", "-q", "origin", "main")
    main_before = git(origin, "rev-parse", "main")
    ci_ws["responses"].write_text(json.dumps([f"<text>{NEW_DRAFT}</text>"]))
    code, out = run(capsys, "ci", "--yes", "--pr")
    assert code == 0, out
    assert "pull request: https://git.example.com/acme/docs/pull/7" in out
    branches = git(origin, "branch", "--list", "dockitchen-ci/*").split()
    assert len(branches) == 1 and branches[0].startswith("dockitchen-ci/2")
    branch = branches[0]
    assert git(origin, "rev-parse", "main") == main_before            # the base branch is never pushed
    assert git(ci_ws["root"], "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert git(ci_ws["root"], "rev-parse", "main") == main_before     # nothing committed on main
    log = git(origin, "log", "--format=%s", f"main..{branch}").splitlines()
    assert log == ["Regenerate api after a change to notes/api.md"]
    files = git(origin, "show", "--name-only", "--format=", branch).splitlines()
    assert "docs/api/recipe/seed.md" in files and all(f.startswith("docs/api/") for f in files)
    call = json.loads(fake_gh.read_text())
    assert call["argv"][:2] == ["pr", "create"]
    argv = call["argv"]
    assert argv[argv.index("--base") + 1] == "main" and argv[argv.index("--head") + 1] == branch
    assert argv[argv.index("--title") + 1] == "DocKitchen: regenerate 1 document(s)"
    assert "`api`: notes/api.md changed" in call["body"]
    assert status(ci_ws["root"]) == ""


def test_ci_pr_base_flag(ci_ws, origin, fake_gh, capsys):
    change_source(ci_ws)
    ci_ws["responses"].write_text(json.dumps([f"<text>{NEW_DRAFT}</text>"]))
    code, out = run(capsys, "ci", "--yes", "--pr", "--base", "release")
    assert code == 0, out
    argv = json.loads(fake_gh.read_text())["argv"]
    assert argv[argv.index("--base") + 1] == "release"


def test_ci_nothing_changed_no_branch(ci_ws, origin, fake_gh, capsys):
    (ci_ws["root"] / "notes" / "other.md").write_text("Still unwatched.\n")
    commit_all(ci_ws["root"], "an unwatched file")
    for argv in (("ci",), ("ci", "--yes"), ("ci", "--yes", "--pr")):
        code, out = run(capsys, *argv)
        assert code == 0, out
        assert "nothing to regenerate" in out
    assert git(ci_ws["root"], "branch", "--list", "dockitchen-ci/*") == ""
    assert git(origin, "branch", "--list", "dockitchen-ci/*") == ""
    assert not fake_gh.exists()


def test_ci_deleted_file_skipped_with_reason(ci_ws, origin, fake_gh, capsys):
    (ci_ws["root"] / "notes" / "api.md").unlink()
    commit_all(ci_ws["root"], "remove the api notes")
    assert ci.plan("HEAD~1") == [ci.CiItem(doc="api", files=["notes/api.md"],
                                           skipped="notes/api.md no longer exists (deleted or moved); update "
                                                   "recipe/inputs.yaml or make the document again")]
    seed = doc_paths("api").seed.read_bytes()
    code, out = run(capsys, "ci")
    assert code == 0 and "skip api: notes/api.md no longer exists" in out
    code, out = run(capsys, "ci", "--yes", "--pr")
    assert code == 0, out
    assert "skip api:" in out and "nothing to regenerate" in out
    assert doc_paths("api").seed.read_bytes() == seed
    assert git(origin, "branch", "--list", "dockitchen-ci/*") == "" and not fake_gh.exists()


def test_ci_moved_file_skipped_with_reason(ci_ws, capsys):
    git(ci_ws["root"], "mv", "notes/api.md", "notes/api-v2.md")
    git(ci_ws["root"], "commit", "-q", "-m", "move the api notes")
    [item] = ci.plan("HEAD~1")
    assert item.doc == "api" and "notes/api.md no longer exists (deleted or moved)" in item.skipped


def test_ci_watched_path_outside_the_workspace_skipped(ci_ws, monkeypatch, capsys):
    """A hand-edited inputs.yaml naming a file beside the workspace (in the same repo, above the root): a change to it
    is reported and skipped, and the file is never read."""
    f = doc_paths("api").recipe / "inputs.yaml"
    f.write_text(yaml.safe_dump({"title": "The API", "source": "../outside.md"}, sort_keys=False))
    monkeypatch.setattr(ci, "changed_files", lambda since: ["../outside.md"])
    assert ci.plan("HEAD~1") == [ci.CiItem(doc="api", files=["../outside.md"],
                                           skipped="../outside.md is outside the workspace")]
    assert ci._skip_reason("/etc/hosts") == "/etc/hosts is outside the workspace"
    code, out = run(capsys, "ci", "--yes")
    assert code == 0 and "skip api: ../outside.md is outside the workspace" in out and "nothing to regenerate" in out


def test_ci_pr_refuses_a_dirty_tree(ci_ws, origin, fake_gh, capsys):
    change_source(ci_ws)
    (ci_ws["root"] / "notes" / "other.md").write_text("an edit in progress\n")
    seed = doc_paths("api").seed.read_bytes()
    code, out = run(capsys, "ci", "--yes", "--pr")
    assert code == 2 and "uncommitted changes" in out
    assert doc_paths("api").seed.read_bytes() == seed
    assert git(ci_ws["root"], "branch", "--list", "dockitchen-ci/*") == "" and not fake_gh.exists()
    assert git(ci_ws["root"], "rev-parse", "--abbrev-ref", "HEAD") == "main"


def test_ci_pr_needs_yes(ci_ws, capsys):
    code, out = run(capsys, "ci", "--pr")
    assert code == 2 and "--pr needs --yes" in out


def test_ci_pr_gh_failure_is_reported_and_the_base_checked_out(ci_ws, origin, monkeypatch, tmp_path, capsys):
    bindir = tmp_path / "badgh"
    bindir.mkdir()
    make_cli(bindir, "gh", "import sys\nsys.stderr.write('gh: not logged in\\n')\nsys.exit(4)\n")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    change_source(ci_ws)
    ci_ws["responses"].write_text(json.dumps([f"<text>{NEW_DRAFT}</text>"]))
    code, out = run(capsys, "ci", "--yes", "--pr")
    assert code == 2 and "gh pr create failed: gh: not logged in" in out and "is pushed" in out
    assert git(ci_ws["root"], "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert len(git(origin, "branch", "--list", "dockitchen-ci/*").split()) == 1
    assert status(ci_ws["root"]) == ""


def _regenerate_then(exc):
    """A regenerate that writes the new seed and one new run file, then raises `exc` (as a Ctrl-C or a crash during
    the replay would)."""
    def regen(doc):
        doc_paths(doc).seed.write_text(ci.new_seed(doc))
        (doc_paths(doc).build / "s001" / "runs" / "partial").mkdir(parents=True)
        (doc_paths(doc).build / "s001" / "runs" / "partial" / "document.md").write_text("half\n")
        raise exc
    return regen


@pytest.mark.parametrize("exc, code, line", [(KeyboardInterrupt(), 130, "stopped; back on main"),
                                             (RuntimeError("replay blew up"), 2, "RuntimeError: replay blew up")])
def test_ci_pr_interrupted_or_crashed_returns_to_the_base(ci_ws, origin, fake_gh, monkeypatch, capsys,
                                                          exc, code, line):
    change_source(ci_ws)
    seed = doc_paths("api").seed.read_bytes()
    main_sha = git(ci_ws["root"], "rev-parse", "main")
    monkeypatch.setattr(ci, "regenerate", _regenerate_then(exc))
    got, out = run(capsys, "ci", "--yes", "--pr")
    assert got == code and line in out
    assert git(ci_ws["root"], "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert git(ci_ws["root"], "rev-parse", "HEAD") == main_sha
    assert status(ci_ws["root"]) == ""
    assert doc_paths("api").seed.read_bytes() == seed
    assert git(ci_ws["root"], "branch", "--list", "dockitchen-ci/*") == ""      # nothing was pushed: no branch kept
    assert git(origin, "branch", "--list", "dockitchen-ci/*") == "" and not fake_gh.exists()


def test_ci_yes_ctrl_c_is_one_line(ci_ws, monkeypatch, capsys):
    change_source(ci_ws)

    def stop(doc):
        raise KeyboardInterrupt
    monkeypatch.setattr(ci, "regenerate", stop)
    code, out = run(capsys, "ci", "--yes")
    assert code == 130 and "stopped" in out and "Traceback" not in out


def test_ci_pr_detached_head_needs_base_then_returns_to_the_sha(ci_ws, origin, fake_gh, capsys):
    change_source(ci_ws)
    sha = git(ci_ws["root"], "rev-parse", "HEAD")
    git(ci_ws["root"], "checkout", "-q", "--detach")
    code, out = run(capsys, "ci", "--yes", "--pr")
    assert code == 2 and "detached" in out and "--base" in out
    assert git(ci_ws["root"], "branch", "--list", "dockitchen-ci/*") == ""
    ci_ws["responses"].write_text(json.dumps([f"<text>{NEW_DRAFT}</text>"]))
    code, out = run(capsys, "ci", "--yes", "--pr", "--base", "main")
    assert code == 0, out
    argv = json.loads(fake_gh.read_text())["argv"]
    assert argv[argv.index("--base") + 1] == "main"
    assert git(ci_ws["root"], "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"      # still detached, at the same sha
    assert git(ci_ws["root"], "rev-parse", "HEAD") == sha and status(ci_ws["root"]) == ""
    branch = git(origin, "branch", "--list", "dockitchen-ci/*").split()[0]
    assert git(origin, "rev-parse", f"{branch}~1") == sha


def test_ci_pr_commits_tracked_files_the_replay_changes_outside_the_document(ci_ws, origin, fake_gh, monkeypatch,
                                                                             capsys):
    """Whatever else a regeneration changes in the workspace goes into that document's commit, so the base branch is
    clean afterwards and the next `ci --pr` is not refused."""
    root = ci_ws["root"]
    (root / "docs" / "ledger.md").write_text("api: 1\n")
    commit_all(root, "a tracked file beside the documents")
    change_source(ci_ws)

    def regen(doc):
        doc_paths(doc).seed.write_text(ci.new_seed(doc))
        (root / "docs" / "ledger.md").write_text("api: 2\n")
        (root / "docs" / "new-index.md").write_text("api\n")
        return 0
    monkeypatch.setattr(ci, "regenerate", regen)
    code, out = run(capsys, "ci", "--yes", "--pr")
    assert code == 0, out
    branch = git(origin, "branch", "--list", "dockitchen-ci/*").split()[0]
    files = git(origin, "show", "--name-only", "--format=", branch).splitlines()
    assert set(files) == {"docs/api/recipe/seed.md", "docs/ledger.md", "docs/new-index.md"}
    assert status(root) == "" and git(root, "rev-parse", "--abbrev-ref", "HEAD") == "main"


def test_ci_pr_refuses_untracked_files_hidden_by_git_config(ci_ws, origin, fake_gh, capsys):
    """status.showUntrackedFiles=no must not hide the user's untracked files from the clean-tree check, or the
    cleanup after the run would delete them."""
    root = ci_ws["root"]
    git(root, "config", "status.showUntrackedFiles", "no")
    change_source(ci_ws)
    (root / "draft-in-progress.md").write_text("mine\n")
    code, out = run(capsys, "ci", "--yes", "--pr")
    assert code == 2 and "uncommitted changes" in out
    assert (root / "draft-in-progress.md").read_text() == "mine\n"
    assert git(root, "branch", "--list", "dockitchen-ci/*") == ""


def test_ci_pr_push_failure_keeps_the_branch_with_its_commits(ci_ws, origin, fake_gh, tmp_path, capsys):
    """The push fails after a document was regenerated and committed: the commits (paid model calls) stay on the ci
    branch, which is kept and named; the starting branch is checked out again."""
    change_source(ci_ws)
    main_sha = git(ci_ws["root"], "rev-parse", "main")
    git(ci_ws["root"], "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    ci_ws["responses"].write_text(json.dumps([f"<text>{NEW_DRAFT}</text>"]))
    code, out = run(capsys, "ci", "--yes", "--pr")
    assert code == 2, out
    [branch] = git(ci_ws["root"], "branch", "--list", "--format=%(refname:short)", "dockitchen-ci/*").split()
    assert f"your regenerated documents are on branch {branch}" in out
    assert git(ci_ws["root"], "log", "--format=%s", f"main..{branch}").splitlines() == [
        "Regenerate api after a change to notes/api.md"]
    assert git(ci_ws["root"], "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert git(ci_ws["root"], "rev-parse", "main") == main_sha
    assert status(ci_ws["root"]) == "" and not fake_gh.exists()
