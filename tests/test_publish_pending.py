"""`dockitchen publish --pending` and `dockitchen publish <doc> --to <destination>` (Step 2.3, Task 6; Design calls 6
and 13; Review Focus 1). Every test runs in a temp git workspace whose `origin` is a local bare repo."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from dockitchen import gitsync
from dockitchen import publish_queue as pq
from dockitchen.engine.cli import main
from dockitchen.engine.steps import list_steps
from dockitchen.workspace import FILE

D = "demo"
TEXT = "<text># Demo title\n\n## Intro\n\nThe first paragraph of the demo document.</text>"
DONE_KEYS = {"file", "doc", "target", "status", "step", "path", "copied", "webp_note", "overwrote"}


def git(cwd, *args, check=True) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and p.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {p.stderr}")
    return p.stdout


@pytest.fixture
def repo(monkeypatch, tmp_path, capsys, request):
    """A workspace in git with a bare `origin`: docs/ with a `file` destination `out` (runs: server-queue, writes
    out/{slug}.md at the workspace root), the document `demo` with one run, and a committed, pushed pending request
    by ana. With the parameter "docs", only docs/ is the git repo (so out/ is outside it). Returns a namespace."""
    import os
    home = Path(os.environ["HOME"])
    (home / ".gitconfig").write_text("[user]\n\tname = Test Person\n\temail = test@example.com\n"
                                     "[init]\n\tdefaultBranch = main\n")
    for k in ("DOCKITCHEN_REQUESTED_BY", "GIT_DIR"):
        monkeypatch.delenv(k, raising=False)
    root = tmp_path / "ws"
    docs = root / "docs"
    (docs / "personas" / "writers" / "house").mkdir(parents=True)
    (docs / "personas" / "writers" / "house" / "SKILL.md").write_text("house voice\n")
    (docs / "destinations").mkdir()
    (docs / "destinations" / "out.yaml").write_text(yaml.safe_dump(
        {"name": "out", "label": "Out", "runs": "server-queue", "how": "file",
         "settings": {"path": "out/{slug}.md"}}))
    (root / FILE).write_text("")
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
    monkeypatch.setenv("WRITER_DOCS", str(docs))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    monkeypatch.setenv("DOCKITCHEN_USER", "chris")
    responses = tmp_path / "responses.json"
    responses.write_text(json.dumps([TEXT]))
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))
    assert main(["new", D]) == 0
    assert main(["add", D, "draft", "--persona", "writers/house", "--body", "Write it."]) == 0
    draft = list_steps(D)[-1].id
    assert main(["run", D, draft, "--no-review", "--no-meta"]) == 0
    top = docs if getattr(request, "param", "root") == "docs" else root
    (top / ".gitignore").write_text(".dockitchen/\n")
    git(top, "init", "-q", "-b", "main")
    git(top, "add", "-A")
    git(top, "commit", "-q", "-m", "start")
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(top, "remote", "add", "origin", str(origin))
    git(top, "push", "-q", "-u", "origin", "main")
    req = pq.request(D, "out", {}, by="ana")
    git(top, "add", "-A")
    git(top, "commit", "-q", "-m", "request")
    git(top, "push", "-q")
    capsys.readouterr()

    class R:
        pass
    r = R()
    r.root, r.docs, r.top, r.origin, r.req, r.tmp, r.draft = root, docs, top, origin, req, tmp_path, draft
    return r


def cli(capsys, *args):
    capsys.readouterr()
    code = main([str(a) for a in args])
    out = capsys.readouterr()
    return code, out.out, out.err


def status(path: Path) -> str:
    return (yaml.safe_load(path.read_text()) or {})["status"]


def competitor(r, name: str) -> Path:
    """A second clone of origin, used to push a commit that our push then races."""
    other = r.tmp / name
    git(r.tmp, "clone", "-q", str(r.origin), str(other))
    return other


def push_from(other: Path, n: int) -> None:
    git(other, "pull", "-q", "--ff-only")
    (other / f"other-{n}.txt").write_text(f"{n}\n")
    git(other, "add", "-A")
    git(other, "commit", "-q", "-m", f"other {n}")
    git(other, "push", "-q")


# -- publish --pending ---------------------------------------------------------------------------------------------

def test_pending_publishes_commits_and_pushes(repo, capsys):
    code, out, err = cli(capsys, "publish", "--pending")
    assert code == 0, out + err
    assert status(repo.req) == "done"
    step = yaml.safe_load(repo.req.read_text())["step"]
    assert f"done {D} -> out: out/{D}.md" in out
    log = git(repo.origin, "log", "-1", "--format=%B")
    assert log.startswith(f"Publish {D} step {step}, requested by ana")
    assert "Requested-by: ana" in log
    files = git(repo.origin, "show", "--name-only", "--format=", "HEAD").split()
    assert f"out/{D}.md" in files
    assert repo.req.relative_to(repo.top).as_posix() in files
    assert "The first paragraph" in (repo.root / "out" / f"{D}.md").read_text()
    assert git(repo.top, "rev-list", "--count", "@{u}..HEAD").strip() == "0"


def test_pending_commits_only_its_paths(repo, capsys):
    (repo.root / "notes.txt").write_text("mine\n")
    git(repo.top, "add", "notes.txt")
    git(repo.top, "commit", "-q", "-m", "notes")
    git(repo.top, "push", "-q")
    (repo.root / "notes.txt").write_text("mine, edited\n")
    (repo.root / "loose.txt").write_text("untracked\n")
    code, out, err = cli(capsys, "publish", "--pending")
    assert code == 0, out + err
    files = git(repo.origin, "show", "--name-only", "--format=", "HEAD").split()
    assert "notes.txt" not in files and "loose.txt" not in files
    st = git(repo.top, "status", "--porcelain")
    assert " M notes.txt" in st and "?? loose.txt" in st          # still modified, unstaged; still untracked
    assert git(repo.top, "diff", "--cached", "--name-only").strip() == ""


def test_failed_request_is_committed_as_failed(repo, capsys):
    data = yaml.safe_load(repo.req.read_text())
    data["doc_sha"] = "0" * 64                       # the document "changed since the request"
    repo.req.write_text(yaml.safe_dump(data, sort_keys=False))
    git(repo.top, "commit", "-q", "-am", "stale request")
    git(repo.top, "push", "-q")
    code, out, err = cli(capsys, "publish", "--pending")
    assert code == 1, out + err
    assert f"failed {D} -> out: the document at" in out
    assert status(repo.req) == "failed"
    assert git(repo.origin, "log", "-1", "--format=%s").strip() == f"Publish {D} to out failed"
    assert not (repo.root / "out").exists()


def test_a_request_the_queue_refuses_is_committed_as_failed(repo, capsys):
    """A request whose settings are not allowed fails (it does not stop the queue) and is recorded as failed."""
    data = yaml.safe_load(repo.req.read_text())
    data["settings"] = {"path": "../../elsewhere.md"}
    repo.req.write_text(yaml.safe_dump(data, sort_keys=False))
    git(repo.top, "commit", "-q", "-am", "bad request")
    git(repo.top, "push", "-q")
    code, out, err = cli(capsys, "publish", "--pending")
    assert code == 1, out + err
    assert "a publish request may not set path" in out
    assert status(repo.req) == "failed"
    assert git(repo.origin, "log", "-1", "--format=%s").strip() == f"Publish {D} to out failed"


def test_diverged_pull_rebases_then_publishes(repo, capsys):
    """0.5.2: a local commit and a remote one on other files: the local commit is rebased onto the remote, the queue
    is published, and the one push carries everything, linear."""
    other = competitor(repo, "other")
    push_from(other, 1)
    (repo.root / "local.txt").write_text("local\n")
    git(repo.top, "add", "local.txt")
    git(repo.top, "commit", "-q", "-m", "local")
    code, out, err = cli(capsys, "publish", "--pending")
    assert code == 0, out + err
    assert status(repo.req) == "done"
    assert git(repo.origin, "log", "--format=%s", "-3").split("\n")[1:3] == ["local", "other 1"]
    assert git(repo.top, "log", "--merges", "--oneline") == ""


def test_diverged_pull_with_a_conflict_publishes_nothing(repo, capsys):
    other = competitor(repo, "other")
    (other / "same.txt").write_text("theirs\n")
    git(other, "add", "-A")
    git(other, "commit", "-q", "-m", "theirs")
    git(other, "push", "-q")
    (repo.top / "same.txt").write_text("mine\n")
    git(repo.top, "add", "same.txt")
    git(repo.top, "commit", "-q", "-m", "local")
    here = git(repo.top, "rev-parse", "HEAD")
    code, out, err = cli(capsys, "publish", "--pending")
    assert code == 2, out + err
    assert "pull stopped" in err and "conflicts in same.txt" in err and str(repo.top) in err
    assert git(repo.top, "rev-parse", "HEAD") == here
    assert status(repo.req) == "pending"
    assert not (repo.root / "out").exists()
    assert git(repo.origin, "log", "-1", "--format=%s").strip() == "theirs"


@pytest.mark.parametrize("races", [1, 2])
def test_rejected_push_retries_once_never_force(repo, capsys, monkeypatch, races):
    """Someone pushes just before each of our pushes: once → one pull --rebase and the retry goes through; twice →
    exit 2, "the commits are local". Never --force."""
    other = competitor(repo, "other")
    calls = []
    real = gitsync._run
    raced = [0]

    def spy(root, *args):
        calls.append(args)
        if args and args[0] == "push" and raced[0] < races:
            raced[0] += 1
            push_from(other, raced[0])
        return real(root, *args)
    monkeypatch.setattr(gitsync, "_run", spy)
    code, out, err = cli(capsys, "publish", "--pending")
    assert not any(a == "-f" or a.startswith(("--force", "+")) for c in calls if c[0] == "push" for a in c)
    pushes = [c for c in calls if c[0] == "push"]
    rebases = [c for c in calls if c[:2] == ("pull", "--rebase")]
    assert len(rebases) == 1
    assert len(pushes) == 2
    assert status(repo.req) == "done"
    if races == 1:
        assert code == 0, out + err
        assert git(repo.origin, "log", "-1", "--format=%s").strip().startswith(f"Publish {D} step ")
    else:
        assert code == 2, out + err
        assert "the commits are local" in err
        assert f"done {D} -> out" in out                    # the results are still printed
        assert git(repo.origin, "log", "-1", "--format=%s").strip() == "other 2"
        assert git(repo.top, "log", "-1", "--format=%s").strip().startswith(f"Publish {D} step ")


def test_no_pull_no_push(repo, capsys, monkeypatch):
    calls = []
    real = gitsync._run

    def spy(root, *args):
        calls.append(args)
        return real(root, *args)
    monkeypatch.setattr(gitsync, "_run", spy)
    before = git(repo.origin, "rev-parse", "HEAD")
    code, out, err = cli(capsys, "publish", "--pending", "--no-pull", "--no-push")
    assert code == 0, out + err
    assert not [c for c in calls if c[0] in ("pull", "push", "fetch")]
    assert git(repo.origin, "rev-parse", "HEAD") == before
    assert git(repo.top, "log", "-1", "--format=%s").startswith(f"Publish {D} step ")
    assert git(repo.top, "rev-list", "--count", "@{u}..HEAD").strip() == "1"


def test_pending_dry_run_writes_nothing(repo, capsys):
    before = (git(repo.top, "status", "--porcelain"), git(repo.top, "rev-parse", "HEAD"), repo.req.read_bytes())
    code, out, err = cli(capsys, "publish", "--pending", "--dry-run")
    assert code == 0, out + err
    assert f"would publish {D} -> out" in out
    assert (git(repo.top, "status", "--porcelain"), git(repo.top, "rev-parse", "HEAD"), repo.req.read_bytes()) == before
    assert not (repo.root / "out").exists()


def test_json_keys(repo, capsys):
    code, out, err = cli(capsys, "publish", "--pending", "--json")
    assert code == 0, err
    results = json.loads(out.strip().splitlines()[-1])     # the server reads the last line
    assert len(results) == 1
    item = results[0]
    assert DONE_KEYS | {"commit"} <= set(item)
    assert item["commit"] == git(repo.top, "rev-parse", "HEAD").strip()
    assert item["status"] == "done" and item["path"] == f"out/{D}.md"


@pytest.mark.parametrize("repo", ["docs"], indirect=True)
def test_record_outside_the_repo_not_committed(repo, capsys):
    """Only docs/ is the git repo: the written file (out/demo.md at the workspace root) is outside it and is never
    committed; the document's folder is."""
    code, out, err = cli(capsys, "publish", "--pending")
    assert code == 0, out + err
    assert (repo.root / "out" / f"{D}.md").exists()
    files = git(repo.origin, "show", "--name-only", "--format=", "HEAD").split()
    assert repo.req.relative_to(repo.top).as_posix() in files
    assert not any(f.startswith("out/") or ".." in f for f in files)


def test_nothing_pending_exit_0(repo, capsys):
    assert cli(capsys, "publish", "--pending")[0] == 0
    head = git(repo.top, "rev-parse", "HEAD")
    code, out, err = cli(capsys, "publish", "--pending", "--json")
    assert code == 0, err
    assert json.loads(out.strip()) == []
    assert git(repo.top, "rev-parse", "HEAD") == head


def test_records_copied_images_are_committed(repo, monkeypatch):
    """`copied` takes a record's `images_copied` and `images`; each one inside the repo is in the request's commit."""
    img = repo.root / "out" / D / "a.png"
    img.parent.mkdir(parents=True)
    img.write_bytes(b"png")
    nested = repo.root / "website"                   # a repo of its own inside the workspace
    git(repo.root, "init", "-q", "-b", "main", str(nested))
    (nested / "b.png").write_bytes(b"png")
    (repo.tmp / "elsewhere.png").write_bytes(b"png")
    real = pq._add_and_publish

    def with_image(*a, **k):
        out = real(*a, **k)
        out["copied"] = out.get("copied", []) + [f"out/{D}/a.png", str(repo.tmp / "elsewhere.png"),
                                                 "website/b.png"]
        return out
    monkeypatch.setattr(pq, "_add_and_publish", with_image)
    results = pq.process_pending()
    assert results[0]["status"] == "done", results
    files = git(repo.origin, "show", "--name-only", "--format=", "HEAD").split()
    assert f"out/{D}/a.png" in files and f"out/{D}.md" in files
    assert not any(f.startswith("website") or "elsewhere" in f for f in files)


# -- publish <doc> --to ----------------------------------------------------------------------------------------------

def test_publish_to_one_document(repo, capsys):
    head = git(repo.top, "rev-parse", "HEAD")
    code, out, err = cli(capsys, "publish", D, "--to", "out", "--set", "slug=by-hand")
    assert code == 0, out + err
    assert f"done {D} -> out: out/by-hand.md" in out
    assert (repo.root / "out" / "by-hand.md").exists()
    assert git(repo.top, "rev-parse", "HEAD") == head                  # no git
    assert status(repo.req) == "pending"                               # the queue is untouched
    assert len(list((repo.docs / D / "publish_requests").glob("*.yaml"))) == 1
    r = pq.publish_to(D, "out", {"slug": "again"}, dry_run=True)
    assert r["status"] == "would-publish" and r["settings"]["slug"] == "again"
    assert set(pq.publish_to(D, "out", {"slug": "third"}, step=repo.draft)) >= DONE_KEYS


def test_publish_to_refuses_a_disallowed_setting(repo, capsys):
    code, out, err = cli(capsys, "publish", D, "--to", "out", "--set", "path=../x.md")
    assert code == 2
    assert "may not set path" in out + err
    assert not (repo.root / "out").exists()
    with pytest.raises(SystemExit, match="may not set path"):
        pq.publish_to(D, "out", {"path": "x"})
    code, out, err = cli(capsys, "publish", D, "--to", "nowhere")
    assert code == 2 and "target must be one of out" in out + err


def test_publish_argument_combinations(repo, capsys):
    for args, says in ((("publish", "--pending", D), "--pending takes no document"),
                       (("publish", "--pending", "--to", "out"), "--pending takes no document"),
                       (("publish", "--to", "out"), "--to needs a document"),
                       (("publish", D, repo.draft, "--no-push"), "--no-pull and --no-push go with --pending"),
                       (("publish", D, repo.draft, "--set", "slug=x"), "--set goes with --to")):
        code, out, err = cli(capsys, *args)
        assert code == 2, args
        assert says in out + err, (args, out + err)
    code, out, err = cli(capsys, "publish")
    assert code == 2 and "the following arguments are required: doc, step" in err
    code, out, err = cli(capsys, "publish", D)
    assert code == 2 and "the following arguments are required: step" in err
    code, out, err = cli(capsys, "publish", D, repo.draft)          # the old form is unchanged
    assert code == 2 and f"{repo.draft} is a draft step, not a publish step" in out
    assert status(repo.req) == "pending"


def test_pull_and_push_without_an_upstream(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "a.txt").write_text("a\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "-m", "a")
    gitsync.pull_ff(tmp_path)                                   # nothing to pull from: no-op
    assert gitsync.push_head(tmp_path) == gitsync.NO_UPSTREAM


def _race_once(repo, monkeypatch, change=None):
    """Before our first push, someone else pushes a commit (changing `change` when given, else a new file)."""
    other = competitor(repo, "other")
    real = gitsync._run
    raced = []

    def spy(root, *args):
        if args and args[0] == "push" and not raced:
            raced.append(1)
            if change:
                (other / change).write_text("theirs\n")
                git(other, "commit", "-q", "-am", "theirs")
                git(other, "push", "-q")
            else:
                push_from(other, 1)
        return real(root, *args)
    monkeypatch.setattr(gitsync, "_run", spy)
    return spy


def _tracked_notes(repo):
    (repo.root / "notes.txt").write_text("base\n")
    git(repo.top, "add", "notes.txt")
    git(repo.top, "commit", "-q", "-m", "notes")
    git(repo.top, "push", "-q")
    (repo.root / "notes.txt").write_text("mine\n")


def test_json_commit_is_the_pushed_sha_after_a_retry(repo, capsys, monkeypatch):
    """A retry rebases our commits; the JSON reports the commits that were pushed, not the ones before the rebase."""
    _race_once(repo, monkeypatch)
    code, out, err = cli(capsys, "publish", "--pending", "--json")
    assert code == 0, err
    item = json.loads(out.strip().splitlines()[-1])[0]
    assert item["commit"] == git(repo.origin, "rev-parse", "HEAD").strip()


def test_retry_refuses_when_incoming_commits_touch_a_dirty_file(repo, capsys, monkeypatch):
    """Someone else changed notes.txt, which has an uncommitted edit here: no rebase, no stash, exit 2, the edit stays."""
    _tracked_notes(repo)
    _race_once(repo, monkeypatch, change="notes.txt")
    code, out, err = cli(capsys, "publish", "--pending")
    assert code == 2, out + err
    assert "notes.txt" in err and "the commits are local" in err
    assert (repo.root / "notes.txt").read_text() == "mine\n"
    assert git(repo.top, "stash", "list").strip() == ""
    assert "UU" not in git(repo.top, "status", "--porcelain")
    assert git(repo.origin, "log", "-1", "--format=%s").strip() == "theirs"


def test_autostash_conflict_is_reported_not_pushed(repo, capsys, monkeypatch):
    """If the autostash still cannot be put back (the clash check missed it), nothing is pushed: exit 2 names the
    file and the stash entry that holds the edit."""
    _tracked_notes(repo)
    spy = _race_once(repo, monkeypatch, change="notes.txt")

    def blind(root, *args):                        # hide the incoming change from the clash check
        if args[:3] == ("diff", "--name-only", "HEAD...@{u}"):
            return subprocess.CompletedProcess(args, 0, "", "")
        return spy(root, *args)
    monkeypatch.setattr(gitsync, "_run", blind)
    code, out, err = cli(capsys, "publish", "--pending")
    assert code == 2, out + err
    assert "notes.txt" in err and "stash entry" in err and "Nothing was pushed" in err
    assert git(repo.origin, "log", "-1", "--format=%s").strip() == "theirs"
    assert "autostash" in git(repo.top, "stash", "list")


@pytest.mark.parametrize("how", ["detached", "untracked"])
def test_pending_without_an_upstream_refuses_before_publishing(repo, capsys, how):
    """A detached checkout (an Action on a tag or sha) or a branch with no upstream could not push the publish
    commits: refuse with exit 2 before anything is published, so nothing goes out twice."""
    if how == "detached":
        git(repo.top, "checkout", "-q", "--detach")
    else:
        git(repo.top, "checkout", "-q", "-b", "local-only")
    head = git(repo.top, "rev-parse", "HEAD")
    code, out, err = cli(capsys, "publish", "--pending")
    assert code == 2, out + err
    assert "no upstream" in err and "--no-push" in err and len(err.strip().splitlines()) == 1
    assert status(repo.req) == "pending"
    assert not (repo.root / "out").exists()
    assert git(repo.top, "rev-parse", "HEAD") == head
    code, out, err = cli(capsys, "publish", "--pending", "--no-push")
    assert code == 0, out + err
    assert status(repo.req) == "done"


def test_rejected_push_json_keeps_the_list_last(repo, capsys, monkeypatch):
    """Review P6: under --json a push rejected twice still exits 2 with the results list as stdout's last line (the
    server reads it), and the error on stderr, not as an error object."""
    other = competitor(repo, "other")
    real = gitsync._run
    raced = [0]

    def spy(root, *args):
        if args and args[0] == "push" and raced[0] < 2:
            raced[0] += 1
            push_from(other, raced[0])
        return real(root, *args)
    monkeypatch.setattr(gitsync, "_run", spy)
    code, out, err = cli(capsys, "publish", "--pending", "--json")
    assert code == 2, out + err
    results = json.loads(out.strip().splitlines()[-1])
    assert isinstance(results, list) and results[0]["status"] == "done"
    assert any(ln.startswith("error: ") and "the commits are local" in ln for ln in err.splitlines())
