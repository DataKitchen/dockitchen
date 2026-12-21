"""0.5.2: a server publishes to the website. With `publish.push` set, a website publish commits only the files it
wrote into the server's site clone, authored by the requester, and pushes them to the branch; a remote that moved is
rebased onto; a conflict or a refused push fails the publish, puts the clone back and flags the failure for the
server's `git_sync_failed` alert; two publishes never interleave in the clone. With push off nothing is committed."""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path

import pytest
import yaml

import json_cases as jc
from dockitchen import portable, sitepush
from dockitchen.publishers import PublishResult

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

PUBLISHER = '''import os, subprocess
from pathlib import Path
from dockitchen.publishers import PublishResult


def site_draft(doc, settings):
    repo = Path(settings["site_repo"])
    slug = settings.get("slug") or "post"
    post = repo / "posts" / f"{slug}.md"
    post.parent.mkdir(parents=True, exist_ok=True)
    post.write_text(doc.render(markers=False))
    img = repo / "images" / slug / "hero.png"
    img.parent.mkdir(parents=True, exist_ok=True)
    img.write_bytes(b"png bytes")
    stray = os.environ.get("SITE_TEST_STRAY")       # another program writes into the clone meanwhile
    if stray:
        target = repo / stray
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("not this publish's\\n")
    other = os.environ.get("SITE_TEST_FOREIGN")      # someone else pushes while this publish runs
    if other:
        subprocess.run(["sh", "-c", os.environ["SITE_TEST_FOREIGN_CMD"]], cwd=other, check=True, capture_output=True)
    return PublishResult("site_draft", {"path": str(post), "images_copied": [str(img)], "slug": slug})
'''


def git(path: Path, *args: str, env: dict | None = None) -> str:
    return subprocess.run(["git", *args], cwd=path, check=True, capture_output=True, text=True,
                          env={**os.environ, **(env or {})}).stdout


def make_site(base: Path) -> tuple[Path, Path, Path]:
    """(bare remote, the server's clone, another person's clone), with one commit on main."""
    remote, clone, other = base / "site.git", base / "site", base / "other"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    for c in (clone, other):
        subprocess.run(["git", "clone", "-q", str(remote), str(c)], check=True, capture_output=True)
    git(clone, "config", "user.name", "Site Bot")
    git(clone, "config", "user.email", "bot@example.com")
    git(other, "config", "user.name", "Other Person")
    git(other, "config", "user.email", "other@example.com")
    (clone / "README.md").write_text("site\n")
    git(clone, "checkout", "-q", "-b", "main")
    git(clone, "add", "-A")
    git(clone, "commit", "-qm", "start")
    git(clone, "push", "-q", "-u", "origin", "main")
    git(other, "pull", "-q", "origin", "main")
    git(other, "checkout", "-q", "main")
    return remote, clone, other


def setup(tmp_path: Path) -> tuple[jc.Fixture, Path, Path, Path, dict]:
    f = jc.build(tmp_path / "w")
    pack = f.root / "org"
    (pack / "publishers").mkdir()
    (pack / "publishers" / "site_draft.py").write_text(PUBLISHER)
    (pack / "dockitchen.org.yaml").write_text("name: acme\npublishers: {site_draft: publishers/site_draft.py}\n")
    (pack / "destinations" / "blog.yaml").write_text(yaml.safe_dump(
        {"name": "blog", "label": "Blog", "runs": "server-queue", "how": "site_draft",
         "settings": {"page_url": "https://example.com/blog/{slug}/"}}))
    remote, clone, other = make_site(tmp_path)
    env = {**f.env, "DOCKITCHEN_SERVER": "1", "DOCKITCHEN_TRUST": "all", sitepush.ENV_REPO: str(clone),
           sitepush.ENV_PUSH: "main", "GIT_AUTHOR_NAME": "Ana Writer", "GIT_AUTHOR_EMAIL": "ana@example.com"}
    return f, remote, clone, other, env


def publish(f: jc.Fixture, env: dict) -> tuple[int, dict, str]:
    code, out, err = jc.run_json(["publish", jc.DOC, "--to", "blog", "--json"], env, f.root)
    obj = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
    return code, obj.get("record") or {}, out + err


def remote_log(remote: Path) -> list[str]:
    return git(remote, "log", "--format=%s", "main").splitlines()


def published(f: jc.Fixture) -> dict:
    p = f.docs / jc.DOC / "published.json"
    return json.loads(p.read_text()) if p.is_file() else {}


def test_push_on_commits_only_the_written_files_as_the_requester(tmp_path):
    f, remote, clone, _, env = setup(tmp_path)
    (clone / "scratch.txt").write_text("someone's untracked file\n")      # never staged
    code, rec, text = publish(f, env)
    assert code == 0, text
    assert rec["pushed"] is True and rec["branch"] == "main"
    assert rec["url"] == "https://example.com/blog/alpha/"
    assert "the site deploys in a few minutes" in rec["note"]
    assert remote_log(remote) == ["Publish alpha to blog (requested by Ana Writer)", "start"]
    sha = git(remote, "rev-parse", "main").strip()
    assert rec["site_commit"] == sha
    files = git(remote, "show", "--name-only", "--format=", "main").split()
    assert files == ["images/alpha/hero.png", "posts/alpha.md"]
    who = git(remote, "log", "-1", "--format=%an <%ae>|%cn <%ce>", "main").strip()
    assert who == "Ana Writer <ana@example.com>|Site Bot <bot@example.com>"
    assert git(clone, "status", "--porcelain").strip() == "?? scratch.txt"
    rec_json = next(iter(published(f).values()))
    assert rec_json["site_commit"] == sha and rec_json["url"] == "https://example.com/blog/alpha/"
    assert "pushed to main as" in text and "https://example.com/blog/alpha/" in text


def test_push_off_writes_files_and_commits_nothing(tmp_path):
    f, remote, clone, _, env = setup(tmp_path)
    env = {**env, sitepush.ENV_PUSH: "off"}
    code, rec, text = publish(f, env)
    assert code == 0, text
    assert "pushed" not in rec and "site_commit" not in rec
    assert (clone / "posts" / "alpha.md").is_file()          # the server's clone, not the workspace's site_repo
    assert remote_log(remote) == ["start"]
    assert git(clone, "log", "--format=%s").splitlines() == ["start"]
    assert sorted(git(clone, "status", "--porcelain", "--untracked-files=all").split("\n")[:-1]) == \
        ["?? images/alpha/hero.png", "?? posts/alpha.md"]


def test_outside_a_server_nothing_is_pushed(tmp_path):
    f, remote, clone, _, env = setup(tmp_path)
    env = {k: v for k, v in env.items() if k != "DOCKITCHEN_SERVER"}
    code, rec, text = publish(f, env)
    assert code == 0, text
    assert "pushed" not in rec and remote_log(remote) == ["start"]


def test_a_remote_that_moved_is_rebased_onto_then_pushed(tmp_path):
    f, remote, clone, other, env = setup(tmp_path)
    (other / "first.md").write_text("pushed before the publish\n")
    git(other, "add", "-A")
    git(other, "commit", "-qm", "before")
    git(other, "push", "-q", "origin", "main")
    env = {**env, "SITE_TEST_FOREIGN": str(other),
           "SITE_TEST_FOREIGN_CMD": "echo during > during.md && git add -A && git commit -qm during && git push -q "
                                    "origin main"}
    code, rec, text = publish(f, env)
    assert code == 0, text
    assert rec["pushed"] is True
    assert remote_log(remote) == ["Publish alpha to blog (requested by Ana Writer)", "during", "before", "start"]
    assert git(remote, "rev-list", "--merges", "main").strip() == ""         # linear: rebased, never merged
    assert rec["site_commit"] == git(remote, "rev-parse", "main").strip()
    assert git(remote, "show", "--name-only", "--format=", "main").split() == ["images/alpha/hero.png",
                                                                               "posts/alpha.md"]


def test_a_conflicting_remote_fails_and_leaves_the_clone_as_it_was(tmp_path):
    f, remote, clone, other, env = setup(tmp_path)
    head = git(clone, "rev-parse", "HEAD").strip()
    env = {**env, "SITE_TEST_FOREIGN": str(other),
           "SITE_TEST_FOREIGN_CMD": "mkdir -p posts && echo theirs > posts/alpha.md && git add -A && "
                                    "git commit -qm theirs && git push -q origin main"}
    code, rec, text = publish(f, env)
    assert code == 1, text
    assert rec["status"] == "failed" and rec["site_sync_failed"] is True
    assert "posts/alpha.md" in rec["error"] and "website push failed" in rec["error"]
    assert remote_log(remote) == ["theirs", "start"]
    assert git(clone, "rev-parse", "HEAD").strip() == head
    assert git(clone, "status", "--porcelain", "--untracked-files=all").strip() == ""
    assert not (clone / ".git" / "rebase-merge").exists() and not (clone / ".git" / "rebase-apply").exists()
    assert published(f) == {}                                # the publish recorded nothing


def test_a_refused_push_fails_and_is_flagged_for_the_alert(tmp_path):
    f, remote, clone, _, env = setup(tmp_path)
    hook = remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho \"You cannot push commits for 'bot@example.com'.\" >&2\nexit 1\n")
    hook.chmod(0o755)
    head = git(clone, "rev-parse", "HEAD").strip()
    code, rec, text = publish(f, env)
    assert code == 1, text
    assert rec["status"] == "failed" and rec["site_sync_failed"] is True
    assert "refused" in rec["error"] and "You cannot push commits" in rec["error"]
    assert remote_log(remote) == ["start"]
    assert git(clone, "rev-parse", "HEAD").strip() == head
    assert git(clone, "status", "--porcelain", "--untracked-files=all").strip() == ""
    assert published(f) == {}


def test_a_clone_with_uncommitted_changes_is_refused(tmp_path):
    f, remote, clone, _, env = setup(tmp_path)
    (clone / "README.md").write_text("edited by hand\n")
    code, rec, text = publish(f, env)
    assert code == 1 and "changes nobody committed" in rec["error"] and "README.md" in rec["error"], text
    assert (clone / "README.md").read_text() == "edited by hand\n" and not (clone / "posts").exists()
    assert remote_log(remote) == ["start"]


class SlowSite:
    """A destination that writes one file and holds the clone for a moment, noting when it was inside."""
    name = "slow"

    def __init__(self, repo: Path):
        self.repo, self.spans = repo, []

    def publish(self, doc, settings):
        start = time.monotonic()
        slug = settings["slug"]
        (self.repo / f"{slug}.md").write_text(slug + "\n")
        time.sleep(0.4)
        self.spans.append((start, time.monotonic()))
        return PublishResult("slow", {"path": str(self.repo / f"{slug}.md"), "slug": slug})


def test_two_publishes_at_once_are_serialized(tmp_path, monkeypatch):
    remote, clone, _ = make_site(tmp_path)
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    monkeypatch.setenv(sitepush.ENV_PUSH, "main")
    monkeypatch.setenv(sitepush.ENV_REPO, str(clone))
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Ana Writer")
    monkeypatch.setattr(sitepush, "writes_site", lambda publisher: True)
    dest, errors = SlowSite(clone), []

    def one(slug):
        try:
            sitepush.publish(dest, None, {"slug": slug}, publisher="slow", doc_name=slug, target="blog")
        except Exception as e:      # noqa: BLE001 - reported below
            errors.append(e)
    threads = [threading.Thread(target=one, args=(s,)) for s in ("one", "two")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert errors == []
    (a0, a1), (b0, b1) = sorted(dest.spans)
    assert a1 <= b0                                         # the second waited for the first to finish
    assert sorted(remote_log(remote)) == ["Publish one to blog (requested by Ana Writer)",
                                          "Publish two to blog (requested by Ana Writer)", "start"]
    assert git(remote, "rev-list", "--merges", "main").strip() == ""


def test_page_url_prefers_the_destinations_own():
    assert sitepush.page_url({"url": "https://example.com/x/"}, {"page_url": "https://example.com/{slug}/"}) == \
        "https://example.com/x/"
    assert sitepush.page_url({"slug": "a-b"}, {"page_url": "https://example.com/blog/{slug}/"}) == \
        "https://example.com/blog/a-b/"
    assert sitepush.page_url({}, {}) is None


def test_a_node_site_needs_its_packages(tmp_path, monkeypatch):
    """A website repo with a package.json runs Node scripts: without node_modules (npm ci) the publish says so plainly,
    before anything is written."""
    (tmp_path / "package.json").write_text("{}\n")
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/node")
    with pytest.raises(sitepush.PushError, match="run npm ci in"):
        sitepush.check_tools(tmp_path)
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(sitepush.PushError, match="node is not installed"):
        sitepush.check_tools(tmp_path)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/node")
    (tmp_path / "node_modules").mkdir()
    sitepush.check_tools(tmp_path)


def test_check_tools_refuses_stale_node_modules(tmp_path, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/node")
    (tmp_path / "package.json").write_text("{}\n")
    (tmp_path / "node_modules").mkdir()
    lock, hidden = tmp_path / "package-lock.json", tmp_path / "node_modules" / ".package-lock.json"
    lock.write_text("{}\n")
    with pytest.raises(sitepush.PushError, match="older than its package-lock.json"):       # no hidden lock
        sitepush.check_tools(tmp_path)
    hidden.write_text("{}\n")
    os.utime(hidden, (time.time() - 100, time.time() - 100))
    with pytest.raises(sitepush.PushError, match="older than its package-lock.json"):       # lock is newer
        sitepush.check_tools(tmp_path)
    os.utime(hidden, (time.time() + 100, time.time() + 100))
    sitepush.check_tools(tmp_path)


def test_a_file_another_program_writes_meanwhile_is_not_committed(tmp_path):
    """The org pack's hero step writes a temp script into the website repo while it runs: a publish at that moment
    commits only the files its destination reported (post, image, WebP siblings), and leaves the stray file alone."""
    f, remote, clone, _, env = setup(tmp_path)
    stray = "sites/main/scripts/.writer-hero-4242.mjs"
    code, rec, text = publish(f, {**env, "SITE_TEST_STRAY": stray})
    assert code == 0, text
    assert rec["pushed"] is True
    assert git(remote, "show", "--name-only", "--format=", "main").split() == ["images/alpha/hero.png",
                                                                               "posts/alpha.md"]
    assert git(remote, "ls-tree", "-r", "--name-only", "main").split() == ["README.md", "images/alpha/hero.png",
                                                                          "posts/alpha.md"]
    assert (clone / stray).read_text() == "not this publish's\n"        # untouched, still there for its owner
    assert git(clone, "status", "--porcelain", "--untracked-files=all").strip() == f"?? {stray}"


def test_a_tracked_file_changed_outside_the_publish_fails_it(tmp_path):
    f, remote, clone, _, env = setup(tmp_path)
    head = git(clone, "rev-parse", "HEAD").strip()
    code, rec, text = publish(f, {**env, "SITE_TEST_STRAY": "README.md"})
    assert code == 1, text
    assert rec["site_sync_failed"] is True and "README.md" in rec["error"] and "did not write" in rec["error"]
    assert remote_log(remote) == ["start"]
    assert git(clone, "rev-parse", "HEAD").strip() == head
    assert git(clone, "status", "--porcelain", "--untracked-files=all").strip() == ""
    assert not (clone / ".git" / sitepush.MARKER).exists()
    assert published(f) == {}
    assert "dockitchen recovery" in git(clone, "stash", "list")         # the stray edit is kept, not reverted
    git(clone, "stash", "pop", "-q")
    assert (clone / "README.md").read_text() == "not this publish's\n"


def test_reported_adds_the_webp_siblings(tmp_path):
    repo = tmp_path / "site"
    repo.mkdir()
    got = sitepush.reported(repo, {"path": str(repo / "posts" / "a.md"),
                                   "images_copied": [str(repo / "img" / "a" / "hero.png"), "/elsewhere/x.png"],
                                   "images": ["img/a/fig.webp"]})
    assert got == {"posts/a.md", "img/a/hero.png", "img/a/hero.webp", "img/a/hero-400.webp", "img/a/hero-800.webp",
                   "img/a/fig.webp", "img/a/fig-400.webp", "img/a/fig-800.webp"}
    assert sitepush.reported(repo, {"slug": "a"}) is None


KILLED = """import os, signal, sys, time
from pathlib import Path
from dockitchen import sitepush
from dockitchen.publishers import PublishResult

class Dest:
    def publish(self, doc, settings):
        repo = Path(settings["site_repo"])
        (repo / "posts").mkdir(exist_ok=True)
        (repo / "posts" / "alpha.md").write_text("post")
        (repo / "README.md").write_text("half rewritten")
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(30)
        return PublishResult("x", {"path": str(repo / "posts" / "alpha.md")})

sitepush.writes_site = lambda publisher: True
try:
    sitepush.publish(Dest(), None, {"slug": "alpha"}, publisher="x", doc_name="alpha", target="blog")
except sitepush.Cancelled as e:
    print("cancelled:", e)
    sys.exit(3)
"""


def test_sigterm_mid_publish_puts_the_clone_back(tmp_path):
    """A cancelled job gets SIGTERM: the publish turns it into Cancelled and puts the clone back before it ends."""
    import sys
    remote, clone, _ = make_site(tmp_path)
    head = git(clone, "rev-parse", "HEAD").strip()
    env = {**os.environ, "DOCKITCHEN_SERVER": "1", sitepush.ENV_PUSH: "main", sitepush.ENV_REPO: str(clone)}
    p = subprocess.run([sys.executable, "-c", KILLED], env=env, capture_output=True, text=True, timeout=60)
    assert p.returncode == 3, p.stdout + p.stderr
    assert "cancelled" in p.stdout
    assert git(clone, "rev-parse", "HEAD").strip() == head
    assert git(clone, "status", "--porcelain", "--untracked-files=all").strip() == ""
    assert not (clone / ".git" / sitepush.MARKER).exists()
    assert remote_log(remote) == ["start"]


def leave_a_killed_publish(clone: Path, *, own_commit: bool = True, started: float | None = None) -> None:
    """What a publish SIGKILLed part way leaves: its marker, its unpushed commit, a tracked file half rewritten, the
    post it wrote, a stale index.lock; plus a dotfile another program is using."""
    head = git(clone, "rev-parse", "HEAD").strip()
    (clone / "old.md").write_text("old\n")
    git(clone, "add", "old.md")
    msg = "Publish old to blog (requested by Ana)\n\nDocKitchen-Publish: blog" if own_commit else "hand fix"
    git(clone, "commit", "-qm", msg)
    (clone / "README.md").write_text("half rewritten\n")
    (clone / "posts").mkdir()
    (clone / "posts" / "alpha.md").write_text("a post nobody pushed\n")
    (clone / ".writer-hero-77.mjs").write_text("in use\n")
    (clone / ".git" / "index.lock").write_text("")
    marker = {"head": head, "before": [], "phase": "write", **({"started": started} if started else {})}
    (clone / ".git" / sitepush.MARKER).write_text(json.dumps(marker))


def test_a_leftover_marker_is_cleaned_up_by_the_next_publish(tmp_path):
    """Nothing is destroyed: the killed publish's files inside its window are moved to the recovered folder, an
    older unrelated file is untouched, and the uncommitted tracked edit ends up in a stash."""
    f, remote, clone, _, env = setup(tmp_path)
    (clone / "notes").mkdir()
    (clone / "notes" / "old-draft.md").write_text("a person's file from before\n")
    os.utime(clone / "notes" / "old-draft.md", (time.time() - 7200, time.time() - 7200))
    leave_a_killed_publish(clone, started=time.time() - 60)
    code, rec, text = publish(f, env)
    assert code == 0, text
    assert rec["pushed"] is True
    assert remote_log(remote) == ["Publish alpha to blog (requested by Ana Writer)", "start"]   # old.md: dropped
    assert git(remote, "show", "--name-only", "--format=", "main").split() == ["images/alpha/hero.png",
                                                                               "posts/alpha.md"]
    assert (clone / "README.md").read_text() == "site\n"
    assert sorted(git(clone, "status", "--porcelain", "--untracked-files=all").strip().splitlines()) == \
        ["?? .writer-hero-77.mjs", "?? notes/old-draft.md"]
    assert (clone / "notes" / "old-draft.md").read_text() == "a person's file from before\n"
    moved = list((clone / ".git" / sitepush.RECOVERED).glob("*/posts/alpha.md"))
    assert len(moved) == 1 and moved[0].read_text() == "a post nobody pushed\n"           # moved, not deleted
    assert "dockitchen recovery" in git(clone, "stash", "list")
    assert git(clone, "stash", "show", "-p", "stash@{0}").count("half rewritten") == 1    # the edit, kept
    assert not (clone / ".git" / sitepush.MARKER).exists() and not (clone / ".git" / "index.lock").exists()


def test_a_leftover_marker_never_discards_someone_elses_commit(tmp_path):
    f, remote, clone, _, env = setup(tmp_path)
    leave_a_killed_publish(clone, own_commit=False)
    code, rec, text = publish(f, env)
    assert code == 1, text
    assert rec["site_sync_failed"] is True and "not DocKitchen publishes" in rec["site_error"]
    assert rec["site_error"].startswith("website push failed: ")            # the whole reason, for the alert
    assert "git reset --hard origin/main" in rec["site_error"]            # the recovery steps
    assert git(clone, "log", "-1", "--format=%s").strip() == "hand fix"   # kept
    assert remote_log(remote) == ["start"]
    assert (clone / ".git" / sitepush.MARKER).exists()


def test_a_rebase_left_in_progress_is_aborted(tmp_path):
    f, remote, clone, other, env = setup(tmp_path)
    (other / "README.md").write_text("theirs\n")
    git(other, "commit", "-qam", "theirs")
    git(other, "push", "-q", "origin", "main")
    (clone / "README.md").write_text("mine\n")
    git(clone, "commit", "-qam", "Publish x to blog (requested by Ana)\n\nDocKitchen-Publish: blog")
    git(clone, "fetch", "-q")
    subprocess.run(["git", "rebase", "origin/main"], cwd=clone, capture_output=True)      # conflicts, stays
    assert (clone / ".git" / "rebase-merge").exists() or (clone / ".git" / "rebase-apply").exists()
    (clone / ".git" / sitepush.MARKER).write_text(json.dumps({"phase": "commit"}))
    code, rec, text = publish(f, env)
    assert code == 0, text
    assert remote_log(remote) == ["Publish alpha to blog (requested by Ana Writer)", "theirs", "start"]


PUSH_CANCEL = """import json, os, sys
from pathlib import Path
from dockitchen import sitepush
from dockitchen.publishers import PublishResult

class Dest:
    def publish(self, doc, settings):
        repo = Path(settings["site_repo"])
        (repo / "posts").mkdir(exist_ok=True)
        (repo / "posts" / "alpha.md").write_text("post")
        return PublishResult("x", {"path": str(repo / "posts" / "alpha.md")})

os.environ["SITE_TEST_KILL"] = str(os.getpid())
sitepush.writes_site = lambda publisher: True
try:
    r = sitepush.publish(Dest(), None, {"slug": "alpha"}, publisher="x", doc_name="alpha", target="blog")
    print("RESULT " + json.dumps(r.record))
except sitepush.Cancelled as e:
    print("cancelled:", e)
    sys.exit(3)
"""


def _cancel_in_push(tmp_path, hook: str, body: str):
    import sys
    remote, clone, _ = make_site(tmp_path)
    h = remote / "hooks" / hook
    h.write_text("#!/bin/sh\n" + body)
    h.chmod(0o755)
    env = {**os.environ, "DOCKITCHEN_SERVER": "1", sitepush.ENV_PUSH: "main", sitepush.ENV_REPO: str(clone)}
    p = subprocess.run([sys.executable, "-c", PUSH_CANCEL], env=env, capture_output=True, text=True, timeout=60)
    return remote, clone, p


def test_a_cancel_after_the_push_landed_reports_it_published(tmp_path):
    """M1: SIGTERM while `git push` runs, after the remote took the ref: the publish is reported (and so recorded),
    not "nothing was published"."""
    remote, clone, p = _cancel_in_push(tmp_path, "post-receive", 'kill -TERM "$SITE_TEST_KILL"; sleep 1\n')
    assert p.returncode == 0, p.stdout + p.stderr
    rec = json.loads(next(ln for ln in p.stdout.splitlines() if ln.startswith("RESULT "))[7:])
    assert rec["pushed"] is True and rec["site_commit"] == git(remote, "rev-parse", "main").strip()
    assert remote_log(remote)[0].startswith("Publish alpha to blog")
    assert not (clone / ".git" / sitepush.MARKER).exists()


def test_a_cancel_whose_push_did_not_land_says_nothing_was_published(tmp_path):
    remote, clone, p = _cancel_in_push(tmp_path, "pre-receive", 'kill -TERM "$SITE_TEST_KILL"; sleep 1; exit 1\n')
    assert p.returncode == 3, p.stdout + p.stderr
    assert "nothing was published" in p.stdout
    assert remote_log(remote) == ["start"]
    assert git(clone, "status", "--porcelain", "--untracked-files=all").strip() == ""
    assert git(clone, "log", "--format=%s").splitlines() == ["start"]


def test_restore_aborts_a_rebase_in_progress(tmp_path):
    """M2: a cancel during the retry rebase leaves one in progress; restore aborts it before resetting, so the clone
    is really back on its branch and the marker can go."""
    remote, clone, other = make_site(tmp_path)
    head = git(clone, "rev-parse", "HEAD").strip()
    (other / "README.md").write_text("theirs\n")
    git(other, "commit", "-qam", "theirs")
    git(other, "push", "-q", "origin", "main")
    (clone / "README.md").write_text("mine\n")
    git(clone, "commit", "-qam", "Publish x to blog (requested by Ana)\n\nDocKitchen-Publish: blog")
    git(clone, "fetch", "-q")
    subprocess.run(["git", "rebase", "origin/main"], cwd=clone, capture_output=True)
    assert (clone / ".git" / "rebase-merge").exists() or (clone / ".git" / "rebase-apply").exists()
    assert sitepush.restore(clone, head, [], files=[]) is True
    assert not (clone / ".git" / "rebase-merge").exists() and not (clone / ".git" / "rebase-apply").exists()
    assert git(clone, "symbolic-ref", "--short", "HEAD").strip() == "main"
    assert git(clone, "rev-parse", "HEAD").strip() == head


def _unpushed(clone: Path, name: str, message: str) -> str:
    (clone / name).write_text(name + "\n")
    git(clone, "add", name)
    git(clone, "commit", "-qm", message)
    return git(clone, "rev-parse", "HEAD").strip()


def test_recover_ignores_trailer_inside_body(tmp_path):
    """A `DocKitchen-Publish:` line that is not in the last paragraph is not this tool's trailer: the commit is kept."""
    f, remote, clone, _, env = setup(tmp_path)
    git(clone, "config", "user.name", "Site Bot")
    _unpushed(clone, "x.md", "hand fix\n\nDocKitchen-Publish: x\n\nmore words after it")
    (clone / ".git" / sitepush.MARKER).write_text(json.dumps({"head": git(clone, "rev-parse", "HEAD~1").strip(),
                                                              "before": [], "phase": "write"}))
    code, rec, text = publish(f, env)
    assert code == 1, text
    assert "not DocKitchen publishes" in rec["site_error"]
    assert git(clone, "log", "-1", "--format=%s").strip() == "hand fix"
    assert remote_log(remote) == ["start"]


def test_recover_requires_the_marked_commit(tmp_path):
    """Two unpushed commits with the trailer, the marker names one of them: nothing is discarded."""
    f, remote, clone, _, env = setup(tmp_path)
    head = git(clone, "rev-parse", "HEAD").strip()
    _unpushed(clone, "a.md", "Publish a to blog (requested by Ana)\n\nDocKitchen-Publish: blog")
    second = _unpushed(clone, "b.md", "Publish b to blog (requested by Bob)\n\nDocKitchen-Publish: blog")
    (clone / ".git" / sitepush.MARKER).write_text(json.dumps({"head": head, "before": [], "phase": "commit",
                                                              "commit": second}))
    code, rec, text = publish(f, env)
    assert code == 1, text
    assert "not DocKitchen publishes" in rec["site_error"]
    assert git(clone, "rev-parse", "HEAD").strip() == second
    assert remote_log(remote) == ["start"]


def test_recover_compares_to_the_target_the_marker_names(tmp_path):
    """The marker names the publish's target: an unpushed commit whose trailer names another target is foreign."""
    f, remote, clone, _, env = setup(tmp_path)
    head = git(clone, "rev-parse", "HEAD").strip()
    _unpushed(clone, "a.md", "Publish a to blog (requested by Ana)\n\nDocKitchen-Publish: other")
    (clone / ".git" / sitepush.MARKER).write_text(json.dumps({"head": head, "before": [], "phase": "write",
                                                              "target": "blog"}))
    code, rec, text = publish(f, env)
    assert code == 1, text
    assert "not DocKitchen publishes" in rec["site_error"]
