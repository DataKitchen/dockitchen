"""`dockitchen site check` (Step 2.3 Task 5): a page on the site still says what its document's publish said."""
import json
from pathlib import Path

import pytest

from dockitchen import cli as top_cli
from dockitchen import site_cli
from dockitchen.engine.config import doc_paths
from engine_helpers import DOC, FIRST, add

pytestmark = pytest.mark.usefixtures("engine_env")


@pytest.fixture
def published(cli, engine_env):
    """The demo document drafted and published to site/pages/my-post.md (a local image in the draft)."""
    (engine_env / "site").mkdir()
    assert cli("new", DOC)[0] == 0
    doc_paths(DOC).seed.write_text("Notes.\n")
    assert cli("add", DOC, "draft", "--body", "Draft it.")[0] == 0
    img = doc_paths(DOC).root / "images" / "hero.png"
    img.parent.mkdir(parents=True)
    img.write_bytes(b"PNG-1")
    code, out = cli("run", DOC, "s001", responses_list=[FIRST.replace("Two.", "Look ![hero](images/hero.png) here.")])
    assert code == 0, out
    add(DOC, "s002", after="s001", action="publish", publisher="website",
        extra={"slug": "my-post", "section": "answers", "date": "2026-12-12"})
    code, out = cli("publish", DOC, "s002")
    assert code == 0, out
    return engine_env / "site" / "answers" / "my-post.md"


def run_check(engine_env, capsys, *args):
    code = top_cli.main(["site", "check", *args])
    return code, capsys.readouterr().out


def test_site_check_ok_after_publish(published, engine_env, capsys):
    r = site_cli.check(engine_env / "site", engine_env)
    assert r.ok == ["site/answers/my-post.md"] and r.problems == [] and r.unchecked == []
    code, out = run_check(engine_env, capsys)
    assert code == 0 and "ok site/answers/my-post.md" in out
    assert (engine_env / "site" / "answers" / "my-post" / "hero.png").read_bytes() == b"PNG-1"


def test_site_check_reports_a_hand_edit(published, engine_env, capsys):
    published.write_text(published.read_text().replace("Look ", "Gaze "))
    code, out = run_check(engine_env, capsys)
    assert code == 1
    assert "FAIL site/answers/my-post.md" in out and "+Gaze " in out and "-Look " in out


def test_site_check_page_without_doc_not_checked(engine_env, capsys):
    (engine_env / "site").mkdir()
    (engine_env / "site" / "old.md").write_text("---\ntitle: Old\n---\n\nHand written.\n")
    code, out = run_check(engine_env, capsys)
    assert code == 0 and "not checked site/old.md (no doc in front matter)" in out
    assert "FAIL" not in out


def test_site_check_missing_record(published, engine_env, capsys):
    (doc_paths(DOC).root / "published.json").unlink()
    code, out = run_check(engine_env, capsys)
    assert code == 1 and f"FAIL site/answers/my-post.md: no publish record of {DOC} names site/answers/my-post.md" in out


def test_site_check_changed_image(published, engine_env, capsys):
    (published.with_suffix("") / "hero.png").write_bytes(b"EDITED")
    code, out = run_check(engine_env, capsys)
    assert code == 1 and "FAIL site/answers/my-post.md" in out and "hero.png" in out
    (published.with_suffix("") / "hero.png").unlink()
    code, out = run_check(engine_env, capsys)
    assert code == 1 and "hero.png" in out and "missing" in out


def test_site_check_legacy_path_relative_to_site(published, engine_env, capsys):
    f = doc_paths(DOC).root / "published.json"
    data = json.loads(f.read_text())
    data["website"]["path"] = "answers/my-post.md"
    f.write_text(json.dumps(data))
    code, out = run_check(engine_env, capsys)
    assert code == 0 and "ok site/answers/my-post.md" in out


def test_site_check_writes_nothing(published, engine_env, capsys):
    before = {p: p.read_bytes() for p in Path(engine_env).rglob("*") if p.is_file()}
    run_check(engine_env, capsys)
    assert {p: p.read_bytes() for p in Path(engine_env).rglob("*") if p.is_file()} == before


def test_site_check_page_with_crlf_line_ends_is_ok(published, engine_env, capsys):
    published.write_bytes(published.read_bytes().replace(b"\n", b"\r\n"))
    code, out = run_check(engine_env, capsys)
    assert code == 0 and "ok site/answers/my-post.md" in out


def test_site_check_refuses_a_doc_that_is_not_a_name(published, engine_env, capsys):
    published.write_text(published.read_text().replace(f"doc: {DOC}", "doc: ../x"))
    code, out = run_check(engine_env, capsys)
    assert code == 1 and "not a document name" in out


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="symlinks need privileges on Windows")
def test_site_check_does_not_read_a_symlinked_image(published, engine_env, capsys, tmp_path):
    img = published.with_suffix("") / "hero.png"
    img.unlink()
    elsewhere = tmp_path / "hero.png"
    elsewhere.write_bytes(b"PNG-1")
    img.symlink_to(elsewhere)
    code, out = run_check(engine_env, capsys)
    assert code == 1 and "hero.png" in out and "symlink" in out
