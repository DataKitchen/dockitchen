"""Task 10: the bundled starter kit and its copier."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from importlib import resources

import pytest

from dockitchen import site_cli, starter, workspace
from dockitchen.engine import personas
from dockitchen.engine import templates_lib as tl


def starter_files():
    def walk(node):
        for item in node.iterdir():
            if item.is_dir():
                yield from walk(item)
            else:
                yield item
    return list(walk(resources.files("dockitchen") / "data" / "starter"))


@pytest.fixture
def ws(tmp_path, monkeypatch):
    root = tmp_path / "w"
    starter.copy_into(root)
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
    return root


def test_copy_into_makes_a_loadable_workspace(tmp_path):
    starter.copy_into(tmp_path / "w")
    s = workspace.settings(tmp_path / "w")
    assert s.docs.name == "docs" and s.docs.is_dir()
    assert s.git == {"sync": "auto"} and s.org is None
    assert s.defaults["voice"] == "writers/plain-voice"
    assert (tmp_path / "w" / ".gitignore").read_text() == ".dockitchen/\ndocs/*/.state/\ndocs/*/current.*\ndocs/*/graph.md\n"


def test_templates_load_and_short_post_is_first(ws):
    names = sorted(p.parent.name for p in (ws / "templates").glob("*/template.yaml"))
    assert names == ["answer-page", "release-notes", "short-post"]
    loaded = {n: tl.load(n) for n in names}
    post = loaded["short-post"]
    assert post["label"] == "A short post" and post["category"] == "Start here"
    assert post["inputs"] == [
        {"key": "topic", "label": "What do you want to write about?", "type": "text", "required": True},
        {"key": "notes", "label": "Notes (one or two sentences)", "type": "text"}]
    assert post["review"] == {"panel": ["reader", "editor"], "meta": {"auto": True, "max_picks": 3}}
    assert [d["name"] for d in post["destinations"]] == ["local-site"]
    assert tl.raw_template("short-post")["destinations"] == ["local-site"]
    assert all("extends" not in t and not t.get("steps") for t in loaded.values())
    assert [t["category"] for t in loaded.values() if t["name"] != "short-post"] == ["More templates"] * 2


def test_personas_and_destination_load(ws):
    assert personas.load_persona("writers/plain-voice").text
    for ref in ("reviewers/reader", "reviewers/editor", "judges/meta-reviewer"):
        assert personas.load_persona(ref).text
    dest = tl.load_destination("local-site")
    assert dest["how"] == "local-site" and dest["settings"] == {"section": "posts"}


def test_starter_needs_no_code_approval(ws):
    env = {**os.environ, "DOCKITCHEN_WORKSPACE": str(ws)}
    for k in ("DOCKITCHEN_TRUST", "DOCKITCHEN_TRUST_FILE"):
        env.pop(k, None)
    p = subprocess.run([sys.executable, "-m", "dockitchen", "trust", "list", "--pending", "--json"], cwd=ws, env=env,
                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["items"] == []


def test_starter_names_no_company():
    files = starter_files()
    assert files
    for f in files:
        assert not re.search(r"datakitchen", f.read_text(encoding="utf-8", errors="ignore"), re.I), f.name
        assert "\u2014" not in f.read_text(encoding="utf-8", errors="ignore"), f.name


def test_starter_site_builds_empty(ws):
    out = ws / "_site"
    assert site_cli.build(ws / "site", out) == 1
    home = (out / "index.html").read_text()
    assert "<h1>My site</h1>" in home and "prefers-color-scheme" in home
    assert "http" not in re.sub(r"<[^>]*>", "", home)
    assert not list(out.glob("*/index.html"))


def test_copy_into_refuses_non_empty(tmp_path):
    (tmp_path / "x").write_text("a")
    with pytest.raises(ValueError):
        starter.copy_into(tmp_path)
    f = tmp_path / "file"
    f.write_text("a")
    with pytest.raises(ValueError):
        starter.copy_into(f)
    starter.copy_into(tmp_path / "fresh")
    empty = tmp_path / "empty"
    empty.mkdir()
    starter.copy_into(empty)
    assert (empty / workspace.FILE).is_file()


def test_meta_reviewer_answers_in_the_sections_the_parser_reads():
    """A new user's reviews applied nothing (0.6.0 release check, real model): the starter meta-reviewer said to answer
    "between the tags the task names", the task named none, and pick() reads only an `## Apply` section."""
    from dockitchen import meta_review
    text = (resources.files("dockitchen") / "data/starter/personas/judges/meta-reviewer.md").read_text()
    assert "## Apply" in text and "## Rejected" in text and "tags the task names" not in text
    answer = "## Apply\n\n1. [editor 5] Drop the five-minute figure.\n2. [reader 6] Fix the day-one step.\n\n## Rejected\n"
    m = re.search(r"##\s*Apply\s*\n(.*?)(?:\n##\s*Rejected|\Z)", answer, re.S)
    assert len(meta_review.parse_picks(m.group(1))) == 2
