import json


import pytest
from engine_helpers import DOC, FIRST

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)


def _main_says(cli, text):
    """`new` demo with one run draft as `main`: the description comes from main's document (Step 2.1, Task 9: never
    from a person's current.md)."""
    assert cli("new", DOC)[0] == 0
    assert cli("add", DOC, "draft", "--body", "Draft it.")[0] == 0
    assert cli("run", DOC, "s001", responses_list=[f"<text># Title\n\n{text}</text>"])[0] == 0


def _heads(cli, tmp_path, b_destination="health-blog"):
    """demo with a draft s001 and two versions: a (s002, slug demo, acme-blog) and b (s003, slug demo-b)."""
    from dockitchen.engine import branches
    from dockitchen.engine.config import doc_paths
    assert cli("new", DOC)[0] == 0
    doc_paths(DOC).seed.write_text("Notes.\n")
    assert cli("add", DOC, "draft", "--body", "Draft it.")[0] == 0
    assert cli("run", DOC, "s001", responses_list=[FIRST])[0] == 0
    for v, text in (("a", "Version a says this."), ("b", "Version b says that.")):
        assert cli("add", DOC, "revise", "--after", "s001", "--scope", "paragraph", "--target", "p1",
                   "--set", "branch=s001", "--set", f"version={v}", "--body", "x")[0] == 0
        sid = f"s00{2 if v == 'a' else 3}"
        assert cli("run", DOC, sid, responses_list=[f"<text>{text}</text>"])[0] == 0
    branches._write_heads(DOC, {
        "a": {"step": "s002", "label": "Acme", "destination": "acme-blog", "slug": DOC, "trail": ["s002"]},
        "b": {"step": "s003", "label": "Health", "destination": b_destination, "slug": f"{DOC}-b",
              "trail": ["s003"]}})


def test_version_publish_key_reads_as_its_target(tmp_path):
    from dockitchen import library
    d = tmp_path / "x"
    d.mkdir()
    (d / "published.json").write_text(json.dumps({"site_draft:health@b": {"at": "1", "head": "b"}}))
    assert library.last_publish(d)["label"] == library.publish_label("site_draft:health") == "Health blog"
    assert library.web_published(d)


def test_request_path_keeps_a_symlinked_docs_folder_relative(tmp_path, monkeypatch):
    """Review P10: a documents folder that is a symlink inside the root prints the request relative to the root;
    a root reached through a symlink still matches; a file outside the root stays absolute."""
    from dockitchen import publish_queue
    root, elsewhere = tmp_path / "ws", tmp_path / "elsewhere"
    (elsewhere / "alpha" / "publish_requests").mkdir(parents=True)
    root.mkdir()
    try:
        (root / "docs").symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks need extra rights here (Windows)")
    f = root / "docs" / "alpha" / "publish_requests" / "r.yaml"
    f.write_text("doc: alpha\n")
    monkeypatch.setattr(publish_queue, "_root", lambda: root)
    assert publish_queue.request_path(f).as_posix() == "docs/alpha/publish_requests/r.yaml"
    (tmp_path / "link").symlink_to(root, target_is_directory=True)
    monkeypatch.setattr(publish_queue, "_root", lambda: tmp_path / "link")
    inside = root / "x.yaml"
    inside.write_text("")
    assert publish_queue.request_path(inside).as_posix() == "x.yaml"
    out = tmp_path / "out.yaml"
    out.write_text("")
    assert publish_queue.request_path(out) == out.resolve()


def test_heading_edit_can_change_the_level(cli):
    """2026-12-18: `### Intro` as a heading edit makes it a subsection; plain text keeps the level it had."""
    from dockitchen.engine import store
    assert cli("new", DOC)[0] == 0
    assert cli("add", DOC, "draft", "--body", "Draft it.")[0] == 0
    assert cli("run", DOC, "s001", responses_list=[FIRST])[0] == 0
    assert cli("add", DOC, "edit", "--scope", "heading", "--target", "h:intro", "--body", "### Intro")[0] == 0
    assert cli("run", DOC, "s002")[0] == 0
    assert store.latest_document(DOC, "s002").get("h:intro").level == 3
    assert cli("add", DOC, "edit", "--scope", "heading", "--target", "h:intro", "--body", "Intro, renamed")[0] == 0
    assert cli("run", DOC, "s003")[0] == 0
    h = store.latest_document(DOC, "s003").get("h:intro")
    assert (h.level, h.text) == (3, "Intro, renamed")
