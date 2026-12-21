"""0.5.2: Unpublish. A website destination hides the page and keeps the file (`draft: true` in its front matter); on a
server with `publish.push` set that is one commit holding only the post, authored by the requester and pushed to
main. published.json keeps the entry marked unpublished, so the document shows as not published and the website lock
on pruning no longer holds; a publish again clears the draft flag and the mark. A destination that cannot unpublish
is refused plainly, before anything runs."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

import json_cases as jc
from dockitchen import portable, sitepush
from dockitchen.publishers.base import set_draft
from test_site_push import git, make_site, remote_log

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

PUBLISHER = '''import re
from pathlib import Path
from dockitchen.publishers import PublishResult


def site_draft(doc, settings):
    repo = Path(settings["site_repo"])
    slug = settings.get("slug") or "post"
    post = repo / "posts" / f"{slug}.md"
    post.parent.mkdir(parents=True, exist_ok=True)
    draft = "true" if str(settings.get("draft", "false")).lower() == "true" else "false"
    post.write_text(f"---\\ntitle: \\"A title\\"\\ndraft: {draft}\\nslug: \\"{slug}\\"\\ntags: [a, b]\\n---\\n\\n"
                    + doc.render(markers=False))
    img = repo / "images" / slug / "hero.png"
    img.parent.mkdir(parents=True, exist_ok=True)
    img.write_bytes(b"png bytes")
    return PublishResult("site_draft", {"path": str(post), "images_copied": [str(img)], "slug": slug})


def unpublish(doc, settings, record):
    repo = Path(settings["site_repo"])
    post = repo / "posts" / (record["slug"] + ".md")
    post.write_text(re.sub(r"(?m)^draft: .*$", "draft: true", post.read_text(), count=1))
    (repo / "stray.txt").write_text("an unpublish must not commit this\\n")
    return PublishResult("site_draft", {"path": str(post)})
'''


def setup(tmp_path: Path):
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
    return f, remote, clone, env


def run(f, env, *argv) -> tuple[int, dict, str]:
    code, out, err = jc.run_json([*argv, "--json"], env, f.root)
    obj = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
    return code, obj, out + err


def published(f) -> dict:
    p = f.docs / jc.DOC / "published.json"
    return json.loads(p.read_text()) if p.is_file() else {}


def docs_published(f, env) -> list:
    code, obj, text = run(f, env, "docs")
    assert code == 0, text
    return next(r for r in obj["documents"] if r["name"] == jc.DOC)["published"]


def test_unpublish_marks_only_the_post_a_draft_and_pushes_one_commit_as_the_requester(tmp_path):
    f, remote, clone, env = setup(tmp_path)
    code, obj, text = run(f, env, "publish", jc.DOC, "--to", "blog")
    assert code == 0 and obj["record"]["pushed"] is True, text
    before = (clone / "posts" / "alpha.md").read_text()
    step = published(f)["site_draft"]["step"]
    code, obj, text = run(f, env, "prune", jc.DOC, step, "--yes")
    assert code == 2 and "published to the website" in text          # the website lock holds while it is live

    code, obj, text = run(f, env, "unpublish", jc.DOC, "--from", "blog")
    assert code == 0, text
    rec = obj["record"]
    assert rec["status"] == "done" and rec["pushed"] is True and rec["url"] == "https://example.com/blog/alpha/"
    assert remote_log(remote) == ["Unpublish alpha from blog (requested by Ana Writer)",
                                  "Publish alpha to blog (requested by Ana Writer)", "start"]
    assert git(remote, "show", "--name-only", "--format=", "main").split() == ["posts/alpha.md"]
    who = git(remote, "log", "-1", "--format=%an <%ae>|%cn <%ce>", "main").strip()
    assert who == "Ana Writer <ana@example.com>|Site Bot <bot@example.com>"
    after = git(remote, "show", "main:posts/alpha.md")
    assert after == before.replace("draft: false", "draft: true") and after != before      # the rest byte for byte
    assert git(clone, "status", "--porcelain", "--untracked-files=all").strip() == "?? stray.txt"   # never staged
    assert "DocKitchen-Publish: blog" in git(remote, "log", "-1", "--format=%B", "main")
    assert "unpublished alpha from blog" in text and "leaves the site" in text

    entry = published(f)["site_draft"]
    assert entry["path"] and entry["step"] == step                    # the entry stays
    assert entry["unpublished"]["by"] == "Ana Writer"
    assert entry["unpublished"]["site_commit"] == git(remote, "rev-parse", "main").strip()
    assert docs_published(f, env) == []                               # it shows as not published
    code, obj, text = run(f, env, "prune", jc.DOC, step, "--yes")
    assert code == 0, text                                            # and the lock no longer holds


def test_publish_again_clears_the_draft_and_the_mark(tmp_path):
    f, remote, clone, env = setup(tmp_path)
    assert run(f, env, "publish", jc.DOC, "--to", "blog")[0] == 0
    assert run(f, env, "unpublish", jc.DOC, "--from", "blog")[0] == 0
    code, obj, text = run(f, env, "publish", jc.DOC, "--to", "blog")
    assert code == 0, text
    assert "draft: false" in git(remote, "show", "main:posts/alpha.md")
    entry = published(f)["site_draft"]
    assert "unpublished" not in entry
    assert docs_published(f, env) == ["site_draft"]
    code, obj, text = run(f, env, "unpublish", jc.DOC, "--from", "blog")          # and it can go again
    assert code == 0 and remote_log(remote)[0] == "Unpublish alpha from blog (requested by Ana Writer)", text


def test_unpublish_refuses_what_is_not_published_there(tmp_path):
    f, remote, clone, env = setup(tmp_path)
    code, obj, text = run(f, env, "unpublish", jc.DOC, "--from", "blog")
    assert code == 2 and "alpha is not published to Blog" in text
    assert run(f, env, "publish", jc.DOC, "--to", "blog")[0] == 0
    assert run(f, env, "unpublish", jc.DOC, "--from", "blog")[0] == 0
    code, obj, text = run(f, env, "unpublish", jc.DOC, "--from", "blog")          # twice: it is not live any more
    assert code == 2 and "is not published to Blog" in text
    assert remote_log(remote)[0].startswith("Unpublish") and len(remote_log(remote)) == 3


def test_a_destination_without_unpublish_is_refused_before_anything_runs(tmp_path):
    f = jc.build(tmp_path / "w")
    jc.add_page_destination(f)                     # the bundled `file` publisher: it has no unpublish
    (f.root / "org" / "destinations" / "doc.yaml").write_text(yaml.safe_dump(
        {"name": "doc", "label": "A doc", "runs": "server-queue", "how": "command", "settings": {"argv": ["true"]}}))
    env = {**f.env, "DOCKITCHEN_TRUST": "all"}
    code, obj, text = run(f, env, "publish", jc.DOC, "--to", "page")
    assert code == 0, text
    before = published(f)
    code, obj, text = run(f, env, "unpublish", jc.DOC, "--from", "page")
    assert code == 2 and "Page cannot unpublish" in text
    code, obj, text = run(f, env, "unpublish", jc.DOC, "--from", "doc")       # a command with no unpublish argv
    assert code == 2 and "A doc cannot unpublish" in text
    assert published(f) == before


def test_the_bundled_website_hides_the_page_and_a_publish_brings_it_back(tmp_path):
    f = jc.build(tmp_path / "w")
    (f.root / "site").mkdir()
    (f.root / "org" / "destinations" / "web.yaml").write_text(yaml.safe_dump(
        {"name": "web", "label": "Web", "runs": "local", "how": "website", "settings": {"date": "2026-12-20"}}))
    env = f.env
    code, obj, text = run(f, env, "publish", jc.DOC, "--to", "web")
    assert code == 0, text
    page = f.root / "site" / "pages" / "alpha.md"
    before = page.read_text()
    code, obj, text = run(f, env, "unpublish", jc.DOC, "--from", "web")
    assert code == 0, text
    assert obj["record"]["path"] == "site/pages/alpha.md" and "pushed" not in obj["record"]
    after = page.read_text()
    assert after == before.replace("\n---\n", "\ndraft: true\n---\n", 1)
    out = tmp_path / "out"
    code, _, text = run(f, env, "site", "build", "--site", str(f.root / "site"), "--out", str(out))
    assert code == 0, text
    assert not (out / "pages" / "alpha").exists()                       # the page left the site
    assert published(f)["website"]["unpublished"]["by"]
    code, obj, text = run(f, env, "publish", jc.DOC, "--to", "web")
    assert code == 0, text
    assert page.read_text() == before and "unpublished" not in published(f)["website"]


def test_set_draft_changes_only_the_draft_line():
    assert set_draft("---\ntitle: x\ndraft: false\ntags: [a]\n---\n\nBody draft: no\n") == \
        "---\ntitle: x\ndraft: true\ntags: [a]\n---\n\nBody draft: no\n"
    assert set_draft("---\ntitle: x\n---\nbody\n") == "---\ntitle: x\ndraft: true\n---\nbody\n"
    assert set_draft("---\r\ntitle: x\r\ndraft: false\r\n---\r\n") == "---\r\ntitle: x\r\ndraft: true\r\n---\r\n"
    assert set_draft("---\ndescription: |\n  draft: not a key\n---\n") == \
        "---\ndescription: |\n  draft: not a key\ndraft: true\n---\n"
    with pytest.raises(ValueError, match="no front matter"):
        set_draft("# just a page\n")


def test_a_command_destination_unpublishes_with_its_unpublish_argv(tmp_path, monkeypatch):
    from dockitchen.publishers.command import CommandDestination
    monkeypatch.setenv("DOCKITCHEN_TRUST", "all")
    out = tmp_path / "got.json"
    d = CommandDestination()
    settings = {"argv": ["true"], "unpublish": ["sh", "-c", f'cat > "{out}"; echo "$DOCKITCHEN_SLUG"'],
                "doc_root": str(tmp_path)}
    assert d.can_unpublish(settings) and not d.can_unpublish({"argv": ["true"]})
    assert d.validate({"argv": ["true"], "unpublish": "rm"}) == [
        "command unpublish must be a non-empty list of strings (the program and its arguments)"]
    r = d.unpublish(None, settings, {"slug": "alpha", "step": "s002"})
    assert json.loads(out.read_text()) == {"slug": "alpha", "step": "s002"}
    assert r.record["stdout"] == "alpha"


def test_a_command_destination_with_an_unpublish_argv_unpublishes_its_recorded_publish(tmp_path):
    f = jc.build(tmp_path / "w")
    got = tmp_path / "got.json"
    (f.root / "org" / "destinations" / "cal.yaml").write_text(yaml.safe_dump(
        {"name": "cal", "label": "Calendar", "runs": "server-queue", "how": "command",
         "settings": {"argv": ["true"], "unpublish": ["sh", "-c", f'cat > "{got}"']}}))
    env = {**f.env, "DOCKITCHEN_TRUST": "all"}
    code, obj, text = run(f, env, "publish", jc.DOC, "--to", "cal")
    assert code == 0, text
    assert published(f)["cal"]["kind"] == "command"
    code, obj, text = run(f, env, "unpublish", jc.DOC, "--from", "cal")
    assert code == 0, text
    assert json.loads(got.read_text())["kind"] == "command"            # the entry went to the program on stdin
    assert published(f)["cal"]["unpublished"]["by"]
