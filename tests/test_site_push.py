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
