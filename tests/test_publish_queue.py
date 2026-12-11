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
    (d / "published.json").write_text(json.dumps({"blog_draft:health@b": {"at": "1", "head": "b"}}))
    assert library.last_publish(d)["label"] == library.publish_label("blog_draft:health") == "Health blog"
    assert library.web_published(d)
