"""Step 2.4, Task 7: `git.sync: auto` for step-making commands (Design call 9, Review Focus 2).

Under auto the outermost step-making command refuses when its own paths are dirty, pulls first, and on exit 0 or 1
commits only its own paths (`DocKitchen: <cmd> <doc> (step <id>)`) and pushes them, never with --force. Nested
commands (batch -> new/add/run in this process; publish --pending's add/publish subprocesses, which run with
DOCKITCHEN_SYNC=manual) commit nothing of their own. `dockitchen commit` with nothing to commit exits 0."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from dockitchen import gitsync, portable
from dockitchen.cli import main

DRAFT = "# A title\n\n## Intro\n\nSome words.\n\n## FAQ\n\nA question.\n"
PAGE = {"name": "page", "label": "Page", "runs": "server-queue", "how": "file", "settings": {"path": "out/{slug}.md"}}


def git(root: Path, *args: str, check: bool = True) -> str:
    return subprocess.run(["git", *args], cwd=root, check=check, capture_output=True, text=True).stdout


def head(root: Path) -> str:
    return git(root, "rev-parse", "HEAD").strip()


def subjects(repo: Path, n: int = 50) -> list[str]:
    return git(repo, "log", f"-{n}", "--format=%s", "main").splitlines()


def files_of(repo: Path, rev: str = "main") -> list[str]:
    return git(repo, "show", "--name-only", "--format=", rev).split()


def set_sync(root: Path, mode: str) -> None:
    (root / "dockitchen.workspace.yaml").write_text(yaml.safe_dump({"git": {"sync": mode}}))
    git(root, "commit", "-qam", f"sync {mode}")


@pytest.fixture
def ws(template_ws, monkeypatch, tmp_path):
    """template_ws with `s001` step ids, a `page` destination, `git.sync: auto` and a bare origin it tracks.
    Adds "origin" (the bare repo) to the dict."""
    from dockitchen.engine import ids

    def step_id(doc, user=None, now=None):
        nums = [k[1] for k in map(ids.order_key, ids._taken(doc)) if k[0] == 0]
        return f"s{max(nums, default=0) + 1:03d}"
    monkeypatch.setattr(ids, "new_step_id", step_id)
    monkeypatch.delenv("DOCKITCHEN_SYNC", raising=False)
    monkeypatch.delenv("DOCKITCHEN_RESPECT_CLAIMS", raising=False)
    root = template_ws["root"]
    (template_ws["docs"] / "destinations" / "page.yaml").write_text(yaml.safe_dump(PAGE, sort_keys=False))
    git(root, "add", "-A")
    git(root, "commit", "-qm", "page destination")
    set_sync(root, "auto")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    git(root, "remote", "add", "origin", str(origin))
    git(root, "push", "-q", "-u", "origin", "main")
    monkeypatch.chdir(root)
    return {**template_ws, "origin": origin}


def call(capsys, ws, *args, responses=None):
    ws["responses"].write_text(json.dumps(responses or []))
    capsys.readouterr()
    code = main([str(a) for a in args])
    out = capsys.readouterr()
    return code, out.out, out.err


def drafted(capsys, ws) -> None:
    """demo: new, a draft s001 run, a revise s002 added (each committed and pushed under auto)."""
    for argv, responses in ((["new", "demo", "--template", "post", "--input", "title=A title"], None),
                            (["add", "demo", "draft", "--body", "Draft it."], None),
                            (["run", "demo", "s001", "--no-review", "--no-steps"], [f"<text>{DRAFT}</text>"]),
                            (["add", "demo", "revise", "--body", "Shorter."], None)):
        code, out, err = call(capsys, ws, *argv, responses=responses)
        assert code == 0, out + err


def clone(ws, tmp_path, name="b") -> Path:
    b = tmp_path / name
    subprocess.run(["git", "clone", "-q", str(ws["origin"]), str(b)], check=True, capture_output=True)
    return b


def test_manual_commits_nothing(capsys, ws):
    set_sync(ws["root"], "manual")
    drafted(capsys, ws)
    before, remote = head(ws["root"]), git(ws["origin"], "rev-parse", "main")
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    assert head(ws["root"]) == before and "committed" not in out
    assert git(ws["root"], "status", "--porcelain", "--", "docs/demo")       # left for the person to commit
    assert git(ws["origin"], "rev-parse", "main") == remote and not [
        s for s in subjects(ws["root"]) if s.startswith("DocKitchen:")]


def test_auto_run_commits_doc_folder_and_pushes(capsys, ws):
    drafted(capsys, ws)
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    sha = head(ws["root"])
    lines = out.rstrip("\n").splitlines()
    assert lines[-3:] == [f"committed {sha[:7]}", f"pushed {sha[:7]}", "step s002: docs/demo/build/s002"]
    assert git(ws["origin"], "log", "-1", "--format=%s", "main").strip() == "DocKitchen: run demo (step s002)"
    assert git(ws["origin"], "rev-parse", "main").strip() == sha
    files = files_of(ws["origin"])
    assert files and all(f.startswith("docs/demo/") for f in files), files
    assert git(ws["root"], "status", "--porcelain") == ""
    # every earlier command committed itself too: one commit each, each with the document's folder only
    assert subjects(ws["origin"], 5) == ["DocKitchen: run demo (step s002)", "DocKitchen: add demo (step s002)",
                                         "DocKitchen: run demo (step s001)", "DocKitchen: add demo (step s001)",
                                         "DocKitchen: new demo (step seed)"]


def test_auto_json_has_commit_and_pushed(capsys, ws):
    drafted(capsys, ws)
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", "--json",
                          responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    obj = json.loads(out)
    assert obj["commit"] == head(ws["root"]) and obj["pushed"] is True and obj["warnings"] == []
    assert obj["lines"][-1] == "step s002: docs/demo/build/s002"


def test_auto_never_adds_unrelated_files(capsys, ws):
    drafted(capsys, ws)
    root = ws["root"]
    (root / "notes.md").write_text("tracked\n")
    git(root, "add", "notes.md")
    git(root, "commit", "-qm", "notes")
    git(root, "push", "-q")
    (root / "notes.md").write_text("changed, not staged\n")
    (root / "staged.md").write_text("staged\n")
    git(root, "add", "staged.md")
    (root / "loose.md").write_text("untracked\n")
    (ws["docs"] / "other").mkdir()
    (ws["docs"] / "other" / "x.md").write_text("another folder in the documents folder\n")
    status = git(root, "status", "--porcelain")
    cached = git(root, "diff", "--cached", "--binary")
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    assert subjects(ws["origin"])[0] == "DocKitchen: run demo (step s002)"
    assert all(f.startswith("docs/demo/") for f in files_of(ws["origin"]))
    assert git(root, "status", "--porcelain") == status          # the unrelated files exactly as they were
    assert git(root, "diff", "--cached", "--binary") == cached
    assert (root / "notes.md").read_text() == "changed, not staged\n"


def test_auto_refuses_dirty_own_paths(capsys, ws):
    drafted(capsys, ws)
    (ws["docs"] / "demo" / "notes.txt").write_text("my own edit, not committed\n")
    before = head(ws["root"])
    s002 = ws["docs"] / "demo" / "build" / "s002"
    files = sorted(p for p in s002.rglob("*"))
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", responses=[f"<text>{DRAFT}</text>"])
    assert code == 2
    assert ('error: docs/demo/notes.txt is not committed; commit it (dockitchen commit -m "<msg>" docs/demo) or '
            'remove it if it is junk') in out
    assert head(ws["root"]) == before and sorted(p for p in s002.rglob("*")) == files     # nothing ran
    assert json.loads(ws["responses"].read_text()) == [f"<text>{DRAFT}</text>"]          # no model call
    assert not [ln for ln in out.splitlines() if ln.startswith("step ")]
    # --json: the error object
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", "--json")
    assert code == 2 and json.loads(out)["error"].startswith("docs/demo/notes.txt is not committed")


def test_auto_pulls_first(capsys, ws, tmp_path, monkeypatch):
    drafted(capsys, ws)
    b = clone(ws, tmp_path)
    (b / "remote.md").write_text("pushed by someone else\n")
    git(b, "add", "remote.md")
    git(b, "commit", "-qm", "remote change")
    git(b, "push", "-q")
    theirs = head(b)
    seen = []
    real = gitsync._run

    def spy(root, *args):
        seen.append(args)
        return real(root, *args)
    monkeypatch.setattr(gitsync, "_run", spy)
    from dockitchen.engine import cli as engine_cli
    runner = engine_cli.cmd_run

    def at_run(a):                      # when the command starts its work, the remote commit is already here
        seen.append(("remote here" if (ws["root"] / "remote.md").exists() else "remote missing",))
        return runner(a)
    monkeypatch.setattr(engine_cli, "cmd_run", at_run)
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    pull = seen.index(("merge", "--ff-only", "@{u}"))
    assert ("remote missing",) not in seen and pull < seen.index(("remote here",))
    assert not [a for a in seen if a[:2] == ("pull", "--rebase")]       # no rejected push: it was up to date
    assert git(ws["root"], "rev-parse", "HEAD~1").strip() == theirs
    assert subjects(ws["origin"], 2) == ["DocKitchen: run demo (step s002)", "remote change"]


def test_auto_never_force(capsys, ws, tmp_path, monkeypatch):
    """A remote that moved after the pull: the push is rejected, rebased once and pushed again; no argv is a force."""
    drafted(capsys, ws)
    b = clone(ws, tmp_path)
    seen = []
    real = gitsync._run

    def spy(root, *args):
        seen.append(args)
        return real(root, *args)
    monkeypatch.setattr(gitsync, "_run", spy)
    pulled = gitsync.before_change

    def race(root, **kw):
        pulled(root, **kw)
        (b / "late.md").write_text("pushed after our pull\n")
        git(b, "add", "late.md")
        git(b, "commit", "-qm", "late change")
        git(b, "push", "-q")
    monkeypatch.setattr(gitsync, "before_change", race)
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    assert ("pull", "--rebase", "--autostash") in seen and "pushed " in out
    for args in seen:
        assert not {"--force", "-f", "--force-with-lease", "--force-if-includes"} & set(args), args
        assert not any(a.startswith("--force-with-lease") or a.startswith("+") for a in args if args[0] == "push")
    assert subjects(ws["origin"], 2) == ["DocKitchen: run demo (step s002)", "late change"]


def test_exit_2_commits_nothing(capsys, ws, monkeypatch):
    """A command that wrote into the document's folder and then failed (exit 2): nothing committed."""
    from dockitchen.engine import cli as engine_cli
    drafted(capsys, ws)
    before = head(ws["root"])

    def half_done(a):
        (ws["docs"] / "demo" / "half.md").write_text("written before the failure\n")
        raise RuntimeError("the command broke")
    monkeypatch.setattr(engine_cli, "cmd_run", half_done)
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review")
    assert code == 2, out + err
    assert "not committed (the command failed)" in err
    assert head(ws["root"]) == before and subjects(ws["origin"])[0] == "DocKitchen: add demo (step s002)"
    assert git(ws["root"], "status", "--porcelain", "--", "docs/demo") == "?? docs/demo/half.md\n"


def test_stop_commits(capsys, ws):
    drafted(capsys, ws)
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", responses=["no text tags at all"])
    assert code == 1 and "STOP s002" in out
    assert subjects(ws["origin"])[0] == "DocKitchen: run demo (step s002)"
    assert out.rstrip("\n").splitlines()[-1] == "step s002: docs/demo/build/s002"


def test_batch_commits_once(capsys, ws, tmp_path):
    rows = tmp_path / "rows.csv"
    rows.write_text("doc,title\nbeta,Beta\ngamma,Gamma\n")
    before = subjects(ws["origin"])
    code, out, err = call(capsys, ws, "batch", "post", rows, "--yes")
    assert code == 0, out + err
    after = subjects(ws["origin"])
    assert after[1:] == before and after[0] == "DocKitchen: batch beta, gamma"       # one commit, the outer one
    assert {f.split("/")[1] for f in files_of(ws["origin"])} == {"beta", "gamma"}
    assert out.count("committed ") == 1


def test_publish_pending_still_one_commit_per_request(capsys, ws):
    drafted(capsys, ws)
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    code, out, err = call(capsys, ws, "publish-queue", "request", "demo", "page", "--by", "chris")
    assert code == 0, out + err
    before = subjects(ws["origin"])
    code, out, err = call(capsys, ws, "publish", "--pending")
    assert code == 0, out + err
    after = subjects(ws["origin"])
    new = after[:len(after) - len(before)]
    assert len(new) == 1 and new[0].startswith("Publish demo step ") and new[0].endswith(", requested by chris"), new
    assert not [s for s in new if s.startswith("DocKitchen:")]
    assert sorted({f.split("/")[0] for f in files_of(ws["origin"])}) == ["docs", "out"]
    assert git(ws["root"], "status", "--porcelain") == ""


def test_env_sync_manual_wins(capsys, ws, monkeypatch):
    drafted(capsys, ws)
    before = head(ws["root"])
    monkeypatch.setenv("DOCKITCHEN_SYNC", "manual")
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    assert head(ws["root"]) == before and "committed" not in out
    assert gitsync.sync_mode(ws["root"]) == "manual"


def test_doc_outside_workspace_file_stays_manual(capsys, ws, tmp_path, monkeypatch):
    """WRITER_DOCS in a temporary folder beside an auto workspace (the s&m fixture case): no commit anywhere, also
    when that folder is a git repo of its own."""
    drafted(capsys, ws)
    outside = tmp_path / "fixture"
    shutil.copytree(ws["docs"], outside / "docs")
    git_env = {"cwd": outside}
    subprocess.run(["git", "init", "-q", "-b", "main"], check=True, capture_output=True, **git_env)
    git(outside, "add", "-A")
    git(outside, "commit", "-qm", "fixture")
    monkeypatch.setenv("WRITER_DOCS", str(outside / "docs"))
    ours, theirs = head(ws["root"]), head(outside)
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    assert head(ws["root"]) == ours and head(outside) == theirs and "committed" not in out
    assert git(ws["root"], "status", "--porcelain") == ""
    assert git(outside, "status", "--porcelain", "--", "docs/demo")


def test_publish_queue_request_commits_under_auto(capsys, ws):
    drafted(capsys, ws)
    code, out, err = call(capsys, ws, "publish-queue", "request", "demo", "page", "--by", "chris", "--json")
    assert code == 0, out + err
    obj = json.loads(out)
    assert obj["commit"] == head(ws["root"]) and obj["pushed"] is True
    assert subjects(ws["origin"])[0] == "DocKitchen: publish-queue request demo to page"
    assert files_of(ws["origin"]) == [obj["file"]] and obj["file"].startswith("docs/demo/publish_requests/")
    set_sync(ws["root"], "manual")              # manual: the request is written, nothing committed
    before = head(ws["root"])
    code, out, err = call(capsys, ws, "publish-queue", "request", "demo", "page", "--by", "chris")
    assert code == 0, out + err
    assert head(ws["root"]) == before and len(out.splitlines()) == 1


def test_commit_nothing_to_commit_exits_0(capsys, ws):
    drafted(capsys, ws)
    code, out, err = call(capsys, ws, "commit", "-m", "after the command", "docs/demo")
    assert (code, out) == (0, "nothing to commit\n"), err
    code, out, err = call(capsys, ws, "commit", "-m", "after the command", "docs/demo", "--json")
    obj = json.loads(out)
    assert code == 0 and obj["sha"] is None and obj["pushed"] is False and obj["lines"] == ["nothing to commit"]
    assert obj["commit"] is None                 # Review M4: the key the other commands use, beside sha
    (ws["docs"] / "demo" / "notes.txt").write_text("mine\n")
    code, out, err = call(capsys, ws, "commit", "-m", "notes", "docs/demo/notes.txt", "--json")
    obj = json.loads(out)
    assert code == 0 and obj["sha"] == obj["commit"] == head(ws["root"])
    code, out, err = call(capsys, ws, "commit", "-m", "a typo", "docs/no-such-thing")
    assert code == 2                             # a path that is not there is still an error


def test_failed_commit_is_a_warning_and_unstages(capsys, ws):
    """A pre-commit hook refuses the commit: the command keeps its exit code, says why, and nothing of it is staged."""
    drafted(capsys, ws)
    hook = ws["root"] / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho refused by hook >&2\nexit 1\n")
    hook.chmod(0o755)
    before = head(ws["root"])
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", "--json",
                          responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    obj = json.loads(out)
    assert any(w.startswith("not committed: git commit failed") for w in obj["warnings"]), obj
    assert "commit" not in obj and head(ws["root"]) == before
    assert git(ws["root"], "diff", "--cached", "--name-only") == ""
    assert git(ws["root"], "status", "--porcelain", "--", "docs/demo")      # the work is there, uncommitted


def test_rejected_push_is_a_warning(capsys, ws):
    """The remote refuses every push: exit 0, `pushed: false` and the reason in warnings (and in lines)."""
    drafted(capsys, ws)
    hook = ws["origin"] / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho no pushes today >&2\nexit 1\n")
    hook.chmod(0o755)
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", "--json",
                          responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    obj = json.loads(out)
    assert obj["pushed"] is False and obj["commit"] == head(ws["root"])
    assert len(obj["warnings"]) == 1 and obj["warnings"][0] in obj["lines"]


def test_comments_and_claims_take_the_documents_mode(capsys, ws, monkeypatch):
    """Comments read the mode from the document's folder (Design call 9): under DOCKITCHEN_SYNC=manual a comment is
    committed but not pushed, and --json says pushed: false."""
    drafted(capsys, ws)
    monkeypatch.setenv("DOCKITCHEN_SYNC", "manual")
    code, out, err = call(capsys, ws, "comment", "add", "demo", "--body", "Hi.", "--json")
    assert code == 0, out + err
    obj = json.loads(out)
    assert obj["commit"] == head(ws["root"]) and obj["pushed"] is False
    assert subjects(ws["origin"])[0] == "DocKitchen: add demo (step s002)"
    monkeypatch.delenv("DOCKITCHEN_SYNC")
    git(ws["root"], "push", "-q")
    code, out, err = call(capsys, ws, "claim", "demo", "--json")
    assert code == 0, out + err
    assert json.loads(out)["pushed"] is True
    assert subjects(ws["origin"])[0] == "Claim demo (chris)"


def test_publish_step_commits_its_record_files(capsys, ws):
    """`publish <doc> <step>` under auto: the document's folder and the published file inside the repo, one commit."""
    drafted(capsys, ws)
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    code, out, err = call(capsys, ws, "add", "demo", "publish", "--publisher", "file", "--set", "path=out/{slug}.md")
    assert code == 0, out + err
    code, out, err = call(capsys, ws, "publish", "demo", "s003", "--json")
    assert code == 0, out + err
    obj = json.loads(out)
    page = obj["record"]["path"]
    assert page.startswith("out/") and (ws["root"] / page).is_file()
    assert subjects(ws["origin"])[0] == "DocKitchen: publish demo (step s003)" and obj["pushed"] is True
    files = files_of(ws["origin"])
    assert page in files and all(f == page or f.startswith("docs/demo/") for f in files)
    assert git(ws["root"], "status", "--porcelain") == ""


def test_nested_processes_run_manual(tmp_path, monkeypatch):
    """Every dockitchen process another one starts runs with DOCKITCHEN_SYNC=manual: publish --pending's (and
    --to's) add/publish/drop, `ci`'s replay, `test --live`, check-replay's replay."""
    from dockitchen import publish_queue
    from dockitchen.engine import ci, replaycheck, template_tests
    monkeypatch.delenv("DOCKITCHEN_SYNC", raising=False)
    assert publish_queue.request_env({})["DOCKITCHEN_SYNC"] == "manual"
    assert publish_queue.request_env({"requested_by": "sam"})["DOCKITCHEN_SYNC"] == "manual"
    assert template_tests._live_env(tmp_path, Path("docs"))["DOCKITCHEN_SYNC"] == "manual"
    assert replaycheck._replay_env(tmp_path, tmp_path / "a.json", None)["DOCKITCHEN_SYNC"] == "manual"
    seen = {}
    monkeypatch.setattr(ci, "new_seed", lambda doc: "seed\n")
    monkeypatch.setattr(ci, "doc_paths", lambda doc: type("P", (), {"seed": tmp_path / "seed.md"})())
    monkeypatch.setattr(ci, "_root", lambda: tmp_path)
    monkeypatch.setattr(ci.subprocess, "run", lambda argv, **kw: seen.update(kw) or subprocess.CompletedProcess(argv, 0))
    assert ci.regenerate("demo") == 0 and seen["env"]["DOCKITCHEN_SYNC"] == "manual"


def test_publish_to_commits_once(capsys, ws):
    """`publish <doc> --to <destination>` under auto: its add/publish subprocesses commit nothing; the outer command
    makes one commit with the document's folder and the published file."""
    drafted(capsys, ws)
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    before = subjects(ws["origin"])
    code, out, err = call(capsys, ws, "publish", "demo", "--to", "page", "--json")
    assert code == 0, out + err
    obj = json.loads(out)
    after = subjects(ws["origin"])
    assert after[1:] == before and after[0].startswith("DocKitchen: publish demo (step ") and obj["pushed"] is True
    page = obj["record"]["path"]
    files = files_of(ws["origin"])
    assert page in files and all(f == page or f.startswith("docs/demo/") for f in files)
    assert git(ws["root"], "status", "--porcelain") == ""


def test_delete_commits_the_removal(capsys, ws):
    drafted(capsys, ws)
    code, out, err = call(capsys, ws, "delete", "demo", "--yes")
    assert code == 0, out + err
    assert subjects(ws["origin"])[0] == "DocKitchen: delete demo"
    assert not git(ws["root"], "ls-files", "--", "docs/demo") and git(ws["root"], "status", "--porcelain") == ""


def test_rejected_push_with_dirty_tracked_file_lands_and_keeps_it(capsys, ws, tmp_path, monkeypatch):
    """Review Focus 2's combination, the normal state of a shared workspace: an unrelated tracked file has local
    changes, and the remote moves during the command. The push is rejected, rebased with --autostash, pushed; the
    dirty file keeps its content; the next command pulls and runs."""
    drafted(capsys, ws)
    root = ws["root"]
    (root / "notes.md").write_text("v1\n")
    git(root, "add", "notes.md")
    git(root, "commit", "-qm", "notes")
    git(root, "push", "-q")
    (root / "notes.md").write_text("my edit, not committed\n")
    b = clone(ws, tmp_path)
    pulled = gitsync.before_change

    def race(r, **kw):
        pulled(r, **kw)
        (b / "late.md").write_text("pushed after our pull\n")
        git(b, "add", "late.md")
        git(b, "commit", "-qm", "late change")
        git(b, "push", "-q")
    monkeypatch.setattr(gitsync, "before_change", race)
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", "--json",
                          responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    obj = json.loads(out)
    assert obj["pushed"] is True and obj["warnings"] == [], obj
    assert subjects(ws["origin"], 2) == ["DocKitchen: run demo (step s002)", "late change"]
    assert obj["commit"] == git(ws["origin"], "rev-parse", "main").strip() == head(root)     # the rebased commit
    assert (root / "notes.md").read_text() == "my edit, not committed\n"
    assert git(root, "status", "--porcelain") == " M notes.md\n"
    assert not git(root, "stash", "list")
    monkeypatch.setattr(gitsync, "before_change", pulled)
    code, out, err = call(capsys, ws, "add", "demo", "revise", "--body", "Again.")      # the next command works
    assert code == 0, out + err
    assert subjects(ws["origin"])[0] == "DocKitchen: add demo (step s003)"


def test_rejected_push_with_staged_work_keeps_it_staged(capsys, ws, tmp_path, monkeypatch):
    """Something staged by hand: no autostash (it would unstage it). The commit stays local, the reason is a
    warning, and the staging is exactly as it was."""
    drafted(capsys, ws)
    root = ws["root"]
    (root / "staged.md").write_text("staged by hand\n")
    git(root, "add", "staged.md")
    b = clone(ws, tmp_path)
    pulled = gitsync.before_change

    def race(r, **kw):
        pulled(r, **kw)
        (b / "late.md").write_text("late\n")
        git(b, "add", "late.md")
        git(b, "commit", "-qm", "late change")
        git(b, "push", "-q")
    monkeypatch.setattr(gitsync, "before_change", race)
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", "--json",
                          responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    obj = json.loads(out)
    assert obj["pushed"] is False and "other changes are staged" in obj["warnings"][0] and "staged.md" in obj["warnings"][0]
    assert git(root, "status", "--porcelain") == "A  staged.md\n"


@pytest.fixture
def lib_ws(ws, capsys):
    """ws whose Library (`state: state`) is tracked, as DataKitchen's is: demo drafted, the Library built and
    committed."""
    root = ws["root"]
    (root / "dockitchen.workspace.yaml").write_text(yaml.safe_dump({"git": {"sync": "auto"}, "state": "state"}))
    git(root, "commit", "-qam", "state folder")
    git(root, "push", "-q")
    drafted(capsys, ws)
    lib = root / "state" / "library"
    assert (lib / "data.json").is_file(), "the step commands build the Library here"
    git(root, "add", "state")
    git(root, "commit", "-qm", "Library")
    git(root, "push", "-q")
    return ws


def test_library_rebuilds_never_block_the_pull(capsys, lib_ws, tmp_path):
    """Two clones both rebuild the Library. A commits and pushes a Library rebuild; B's own copy is dirty; B's next
    step command pulls (its stale Library put back first), runs, and commits only its document's folder."""
    ws = lib_ws
    b = ws["root"]                               # B: this checkout
    data = b / "state" / "library" / "data.json"
    code, out, err = call(capsys, ws, "add", "demo", "revise", "--body", "Rebuilds the Library.")
    assert code == 0, out + err
    assert git(b, "status", "--porcelain", "--", "state")          # B's Library copy is dirty, never auto-committed
    assert all(f.startswith("docs/demo/") for f in files_of(ws["origin"]))
    a = clone(ws, tmp_path, "a")                  # A: someone else's clone commits a Library rebuild
    (a / "state" / "library" / "data.json").write_text('{"docs": [], "rebuilt": "by A"}\n')
    git(a, "commit", "-qam", "Republish the Library")
    git(a, "push", "-q")
    before = data.read_text()
    code, out, err = call(capsys, ws, "add", "demo", "revise", "--body", "Next one.")
    assert code == 0, out + err
    assert subjects(ws["origin"], 2) == ["DocKitchen: add demo (step s004)", "Republish the Library"]
    assert all(f.startswith("docs/demo/") for f in files_of(ws["origin"]))
    assert json.loads(data.read_text()) != {"docs": [], "rebuilt": "by A"} and data.read_text() != ""   # rebuilt
    assert before                                 # (B's stale copy was put back, then the command rebuilt it)
    assert git(b, "status", "--porcelain", "--", ":!state") == ""


def test_library_rebuild_upstream_during_the_command(capsys, lib_ws, tmp_path, monkeypatch):
    """The Library is committed upstream while B's command runs (B's copy dirty): the rejected push puts B's
    generated copy back, rebases and pushes."""
    ws = lib_ws
    a = clone(ws, tmp_path, "a")
    pulled = gitsync.before_change

    def race(r, **kw):
        pulled(r, **kw)
        (a / "state" / "library" / "data.json").write_text('{"docs": [], "rebuilt": "by A"}\n')
        git(a, "commit", "-qam", "Republish the Library")
        git(a, "push", "-q")
    monkeypatch.setattr(gitsync, "before_change", race)
    code, out, err = call(capsys, ws, "add", "demo", "revise", "--body", "During a republish.", "--json")
    assert code == 0, out + err
    assert json.loads(out)["pushed"] is True
    assert subjects(ws["origin"], 2) == ["DocKitchen: add demo (step s003)", "Republish the Library"]
    assert git(ws["root"], "status", "--porcelain", "--", ":!state") == ""


def _after_an_upgrade(ws) -> None:
    """Every document's canvas page is from the release before: older than the code, and not what it writes now."""
    for f in sorted(ws["docs"].glob("*/flow/*")):
        f.write_text(f.read_text() + "\n")
    git(ws["root"], "commit", "-qam", "Pages the last release wrote")
    git(ws["root"], "push", "-q")
    for f in ws["docs"].glob("*/flow/*"):
        os.utime(f, (1_000_000_000, 1_000_000_000))


def test_the_first_command_after_an_upgrade_does_not_block_the_other_documents(capsys, ws):
    """The first step command after an upgrade rewrites every document's canvas page; the next one on another document
    refused with "not committed", in the web app too, where nobody can commit (0.8.0)."""
    drafted(capsys, ws)
    _after_an_upgrade(ws)
    code, out, err = call(capsys, ws, "new", "other", "--template", "post", "--input", "title=Another")
    assert code == 0, out + err
    assert git(ws["root"], "status", "--porcelain", "--", "docs/demo/flow"), "the old page was not rewritten"
    code, out, err = call(capsys, ws, "add", "demo", "revise", "--body", "Add a link.")
    assert code == 0, out + err
    assert git(ws["root"], "status", "--porcelain") == ""       # its own commit took its pages
    (ws["docs"] / "demo" / "flow" / "index.html").write_text("stale")
    (ws["docs"] / "demo" / "mine.txt").write_text("x\n")       # a person's file still stops it, and is named alone
    code, out, err = call(capsys, ws, "add", "demo", "revise", "--body", "No.", "--json")
    assert code == 2 and json.loads(out)["error"].startswith("docs/demo/mine.txt is not committed;"), out


def test_rewritten_canvas_pages_never_block_the_pull(capsys, ws, tmp_path):
    """Another clone commits a step on demo while demo's rewritten pages are uncommitted here."""
    drafted(capsys, ws)
    _after_an_upgrade(ws)
    code, out, err = call(capsys, ws, "new", "other", "--template", "post", "--input", "title=Another")
    assert code == 0, out + err
    a = clone(ws, tmp_path, "a")
    (a / "docs" / "demo" / "flow" / "data.json").write_text("{}")
    git(a, "commit", "-qam", "A step on demo elsewhere")
    git(a, "push", "-q")
    code, out, err = call(capsys, ws, "add", "other", "draft", "--body", "Draft it.")
    assert code == 0, out + err
    assert "A step on demo elsewhere" in subjects(ws["origin"], 3)


def test_a_canvas_page_is_the_same_each_time_it_is_built(ws, capsys, monkeypatch):
    """Its files.json followed a set's order, which changes with every process."""
    from dockitchen import flow_canvas
    drafted(capsys, ws)
    folder = ws["docs"] / "demo" / "images"
    folder.mkdir(exist_ok=True)
    names = [f"images/{c}.png" for c in "hcafbegd"]
    for n in names:
        (ws["docs"] / "demo" / n).write_bytes(b"x")
    real = flow_canvas.build
    monkeypatch.setattr(flow_canvas, "build", lambda d: {**real(d), "x": " ".join(f"![]({n})" for n in names)})
    out = flow_canvas.build_canvas("demo")
    assert list(json.loads((out / "files.json").read_text())) == ["data.json", *sorted(names)]


def test_refusal_names_files_and_folders(capsys, ws):
    drafted(capsys, ws)
    for i in range(7):
        (ws["docs"] / "demo" / f"junk{i}.txt").write_text("x\n")
    code, out, err = call(capsys, ws, "add", "demo", "revise", "--body", "No.", "--json")
    assert code == 2
    msg = json.loads(out)["error"]
    assert msg.startswith("docs/demo/junk0.txt, docs/demo/junk1.txt, docs/demo/junk2.txt, docs/demo/junk3.txt, "
                          "docs/demo/junk4.txt and 2 more are not committed; commit them (dockitchen commit -m "
                          '"<msg>" docs/demo) or remove them if they are junk'), msg
    assert "manual" not in msg


def test_library_thumbnail_rebuilds_never_block_the_pull(capsys, lib_ws, tmp_path):
    """A tracked Library thumbnail: A commits a changed one, B's copy of it is dirty; B's next step command puts its
    copy back, pulls and finishes, and commits only its document's folder."""
    ws = lib_ws
    b = ws["root"]
    thumbs = b / "state" / "library" / "thumbs"
    thumbs.mkdir(exist_ok=True)
    (thumbs / "demo.jpg").write_bytes(b"\xff\xd8 first")
    git(b, "add", "state/library/thumbs/demo.jpg")
    git(b, "commit", "-qm", "thumb")
    git(b, "push", "-q")
    a = clone(ws, tmp_path, "a")
    (a / "state" / "library" / "thumbs" / "demo.jpg").write_bytes(b"\xff\xd8 rebuilt by A")
    git(a, "commit", "-qam", "Republish the Library thumbnails")
    git(a, "push", "-q")
    (thumbs / "demo.jpg").write_bytes(b"\xff\xd8 rebuilt by B")
    git(b, "checkout", "-q", "HEAD", "--", "state/library/data.json")   # only the thumbnail is in the way
    code, out, err = call(capsys, ws, "add", "demo", "revise", "--body", "After a thumbnail.")
    assert code == 0, out + err
    assert subjects(ws["origin"], 2) == ["DocKitchen: add demo (step s003)", "Republish the Library thumbnails"]
    assert all(f.startswith("docs/demo/") for f in files_of(ws["origin"]))
    assert (thumbs / "demo.jpg").read_bytes() == b"\xff\xd8 rebuilt by A"


def test_step_commit_leaves_comments_alone(capsys, ws):
    """Review I2: a comment file not yet committed (another command is writing it) neither stops a step command nor
    goes into its commit; `delete` still takes the comments' removal."""
    drafted(capsys, ws)
    folder = ws["docs"] / "demo" / "comments"
    folder.mkdir()
    (folder / "c20261213-120000-pat.yaml").write_text("kind: comment\nid: c20261213-120000-pat\n")
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    files = files_of(ws["origin"])
    assert files and not [f for f in files if "/comments/" in f], files
    assert git(ws["root"], "status", "--porcelain") == "?? docs/demo/comments/\n"
    git(ws["root"], "add", "docs/demo/comments")
    git(ws["root"], "commit", "-qm", "comment")
    code, out, err = call(capsys, ws, "delete", "demo", "--yes")
    assert code == 0, out + err
    assert "docs/demo/comments/c20261213-120000-pat.yaml" in files_of(ws["root"], "HEAD")
    assert git(ws["root"], "status", "--porcelain") == ""


def test_sync_lock_is_reentrant_and_lent_to_children(ws, tmp_path):
    """gitsync.lock: a process that holds it goes straight back in, and so does a process it starts (its environment
    from portable.dockitchen_env); another process waits for it."""
    import os
    import sys
    lock_file = Path(git(ws["root"], "rev-parse", "--absolute-git-dir").strip()) / gitsync.LOCK_FILE
    probe = ("import sys; from pathlib import Path; from dockitchen import gitsync\n"
             "with gitsync.lock(Path(sys.argv[1])): print('in')\n")
    with gitsync.lock(ws["root"]):
        with gitsync.lock(ws["root"]):
            assert lock_file.is_file()
        child = subprocess.run([sys.executable, "-c", probe, str(ws["root"])], capture_output=True, text=True,
                               timeout=30, env=portable.dockitchen_env())
        assert child.stdout == "in\n", child.stderr
        env = {k: v for k, v in os.environ.items() if k != gitsync.ENV_LOCK}
        with pytest.raises(subprocess.TimeoutExpired):
            subprocess.run([sys.executable, "-c", probe, str(ws["root"])], capture_output=True, text=True,
                           timeout=3, env=env)
    assert gitsync.ENV_LOCK not in os.environ
    with gitsync.lock(tmp_path):        # outside git: holds nothing
        pass


def test_git_errors_are_scrubbed():
    """Review M5: git's message (a remote URL with a token in it) loses its secret parts before it reaches a
    warning, an MCP result or a job log."""
    p = subprocess.CompletedProcess([], 128, "", "fatal: unable to access 'https://user:tok3nSECRET@git.example/r.git"
                                                 "?token=tok3nSECRET': 403\nhint: retry\n")
    msg = gitsync._err(p)
    assert "tok3nSECRET" not in msg and "git.example" in msg and "hint" not in msg


def test_symlinked_thumbnail_is_not_a_generated_file(capsys, lib_ws, tmp_path):
    """Review P19: a thumbnail that is a symlink is never put back to HEAD for the person: it is not the engine's."""
    from dockitchen import library
    thumbs = lib_ws["root"] / "state" / "library" / "thumbs"
    thumbs.mkdir(exist_ok=True)
    target = tmp_path / "elsewhere.jpg"
    target.write_bytes(b"\xff\xd8 mine")
    try:
        (thumbs / "link.jpg").symlink_to(target)
    except OSError:
        pytest.skip("symlinks need extra rights here (Windows)")
    (thumbs / "real.jpg").write_bytes(b"\xff\xd8 real")
    names = [p.name for p in library.generated()]
    assert "real.jpg" in names and "link.jpg" not in names


def test_commit_of_an_ignored_path_says_so(capsys, ws):
    """Review P20: committing a path git ignores names it."""
    (ws["root"] / ".gitignore").write_text("scratch/\n")
    (ws["root"] / "scratch").mkdir()
    (ws["root"] / "scratch" / "x.txt").write_text("x\n")
    code, out, err = call(capsys, ws, "commit", "-m", "x", "scratch/x.txt", "--json")
    assert code == 2 and json.loads(out)["error"] == "scratch/x.txt is ignored by git; not committed"


def test_failed_step_commit_warns_the_next_will_refuse(capsys, ws):
    """Review P20: a step commit that fails says the next step command on the document refuses until it is done."""
    drafted(capsys, ws)
    hook = ws["root"] / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", "--json",
                          responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    assert any("the next step command on demo will refuse until these are committed" in w
               for w in json.loads(out)["warnings"])


def test_publish_request_refuses_a_draft_with_an_open_slot(capsys, ws):
    """Open slots (2026-12-18): a `[story needed: …]` note left by the writer is never queued for publishing."""
    drafted(capsys, ws)
    body = "<text># Title\n\nA real paragraph. [story needed: one real support ticket]</text>"
    code, out, err = call(capsys, ws, "run", "demo", "s002", "--no-review", responses=[body])
    assert code == 0, out + err
    with pytest.raises(SystemExit) as e:
        call(capsys, ws, "publish-queue", "request", "demo", "page", "--by", "chris")
    assert "open slot" in str(e.value) and "story needed" in str(e.value)
    assert not list((ws["root"] / "docs" / "demo").glob("publish_requests/*.yaml"))
