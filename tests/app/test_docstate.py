"""A document's state (Step 2.5, Design call 7): one test per row of the table, the precedence, the panel it opens
on, read-only, broken documents, and that reading writes nothing. Documents are made on the fake backend."""
from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest
import yaml

import json_cases as jc
from dockitchen.app import docstate

DRAFT = f"<text>{jc.DRAFT}</text>"


class Built:
    def __init__(self, f: jc.Fixture):
        self.f = f
        self.review: dict[str, str] = {}

    def js(self, *argv: str) -> dict:
        code, out, err = jc.run_json([*argv, "--json"], self.f.env, self.f.root)
        assert code in (0, 1), (argv, out, err)
        return json.loads(out)

    def answers(self, *texts: str) -> None:
        self.f.responses.write_text(json.dumps(list(texts)))

    def drafted(self, doc: str) -> None:
        self.js("new", doc, "--template", "post", "--input", f"title={doc}")
        jc.add_step(self.f, "s001", doc=doc, after="seed", action="draft", persona="writers/house", body="Draft.\n")
        self.answers(DRAFT)
        self.js("run", doc, "s001", "--no-review", "--no-steps")

    def reviewed(self, doc: str, points: str = "1. [high] Cut the intro.\n2. [low] Add a link.") -> str:
        step = self.js("add", doc, "review", "--reviewers", "editor")["step"]
        self.answers(f"<text>{points}</text>")
        self.js("run", doc, step, "--no-meta")
        self.review[doc] = step
        return step

    def branched(self, doc: str) -> None:
        self.drafted(doc)
        self.answers(DRAFT, DRAFT)
        self.js("branch", doc, "s001", "--version", "a: Shorter.", "--version", "b: Longer.", "--then", "none",
                "--yes")


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Built:
    f = jc.build(tmp_path_factory.mktemp("docstate"))
    b = Built(f)
    jc.add_page_destination(f)
    judges = f.root / "org" / "personas" / "judges"
    judges.mkdir(exist_ok=True)
    (judges / "meta-reviewer.md").write_text("a meta-reviewer\n")
    b.js("new", "brief", "--template", "post", "--input", "title=Brief")
    b.drafted("picks")
    step = b.reviewed("picks")
    b.answers("## Apply\n1. [editor 1] Cut the intro.\n2. [editor 2] Add a link.\n## Rejected\n")
    b.js("meta-review", "picks", step)
    b.branched("versions")
    b.branched("verpicks")
    b.reviewed("verpicks")
    b.drafted("published")
    b.js("publish", "published", "--to", "page")
    b.drafted("changed")
    b.js("publish", "changed", "--to", "page")
    step = b.js("add", "changed", "revise", "--body", "Shorter.")["step"]
    b.answers(DRAFT.replace("Some words.", "Fewer words."))
    b.js("run", "changed", step, "--no-review", "--no-steps")
    b.drafted("pubrev")
    b.js("publish", "pubrev", "--to", "page")
    b.reviewed("pubrev")
    for args in (("add", "-A"), ("commit", "-q", "-m", "states")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env={**os.environ, **f.env})
    return b


@pytest.fixture
def b(built, monkeypatch) -> Built:
    for k, v in built.f.env.items():
        monkeypatch.setenv(k, v)
    from dockitchen import workspace
    workspace._load.cache_clear()
    return built


def st(doc: str, **kw) -> dict:
    return docstate.as_json(docstate.state(doc, live_jobs=kw.pop("live_jobs", []), **kw))


def _action(s: dict) -> tuple | None:
    a = s["action"]
    return None if a is None else (a["key"], a["label"], a["enabled"], a["primary"], a["title"])


IDLE = ("rebuild", "Rebuild", False, False, "Edit the text, comment or switch a point first")


def test_brief_state(b):
    s = st("brief")
    assert (s["key"], s["word"], s["tone"], s["guide"]) == ("brief", "Brief only", "idle",
                                                            "Next: write the first draft. One model call.")
    assert _action(s) == ("draft", "Write the first draft", True, True, "")
    assert s["words"] is None and s["last_step"] is None and s["published"] is None
    assert s["open_on"] == {"step": None, "panel": "diagram"}
    assert s["template"] == "post" and s["title"]


def test_draft_state(b):
    s = st(jc.DOC)
    assert (s["key"], s["word"], s["tone"], s["guide"]) == ("draft", "Draft ready", "ok", "Next: run a review.")
    assert _action(s) == IDLE
    assert s["words"] == 8 and s["last_step"] == {"id": "s001", "label": "Step 1 · Draft"}
    assert s["changed_by"] == "pat" and s["changed_at"]
    assert s["title"] == "A title" and s["read_only"] is False and s["problem"] is None
    assert s["saved_with"].startswith("dockitchen ")


def test_picks_state_counts_meta_picks(b):
    s = st("picks")
    assert (s["key"], s["word"], s["tone"], s["guide"]) == ("picks", "Waiting for your picks", "wait",
                                                            "Next: pick review points, then rebuild.")
    assert _action(s) == ("rebuild", "Rebuild (2 picks)", True, True, "")
    assert s["open_on"] == {"step": b.review["picks"], "panel": "picks"}
    v = st("verpicks")
    assert v["key"] == "picks"
    assert v["guide"] == "Next: check the picks on the A version, then rebuild."
    assert _action(v) == ("rebuild", "Rebuild (0 picks)", True, True, "")


def test_versions_state(b):
    s = st("versions")
    assert (s["key"], s["word"], s["tone"], s["guide"]) == ("versions", "2 versions", "idle",
                                                            "A is the picked version.")
    assert _action(s) == IDLE
    assert [(v["name"], v["label"], v["picked"]) for v in s["versions"]] == [("a", "A", True), ("b", "B", False)]
    assert all(v["step"] for v in s["versions"])


def test_published_state(b):
    s = st("published")
    assert (s["key"], s["word"], s["tone"], s["guide"]) == (
        "published", "Published", "ok", "Published. Change a paragraph and rebuild to update the page.")
    assert _action(s) == IDLE
    assert s["published"]["target"] == "file" and s["published"]["at"] and s["published"]["path"] == "out/published.md"
    assert set(s["published"]) >= {"target", "label", "url", "at"}


def test_changed_since_publish(b):
    s = st("changed")
    assert (s["key"], s["word"], s["tone"], s["guide"]) == ("changed", "Changed since publish", "wait",
                                                            "Publish again to update the page.")
    assert _action(s) == IDLE


@pytest.mark.parametrize("tool,word", [("draft", "Drafting"), ("review", "Review running"),
                                       ("publish", "Publishing"), ("rebuild", "Rebuilding"),
                                       ("apply_points", "Rebuilding"), ("branch", "Running")])
def test_running_words_by_tool(b, tool, word):
    job = {"job": "j20261213-101500-abcdef", "tool": tool, "doc": jc.DOC, "status": "running"}
    s = st(jc.DOC, live_jobs=[job, {**job, "doc": "brief", "job": "j20261213-101501-abcdef"}])
    assert (s["key"], s["word"], s["tone"], s["guide"]) == ("running", word, "run",
                                                            "Running now. Progress is in Jobs.")
    assert s["action"] is None and s["job"]["job"] == "j20261213-101500-abcdef"


def test_live_jobs_read_from_the_jobs_folder(b):
    jobs_dir = b.f.root / ".dockitchen" / "jobs" / "j20261213-101500-abcdef"
    jobs_dir.mkdir(parents=True)
    from datetime import datetime, timezone
    (jobs_dir / "job.json").write_text(json.dumps({
        "id": jobs_dir.name, "tool": "review", "doc": "brief", "calls": [["status", "brief"]], "status": "running",
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}))
    try:
        assert docstate.state("brief").word == "Review running"
    finally:
        shutil.rmtree(jobs_dir.parent)


def test_precedence(b):
    job = {"job": "j20261213-101500-abcdef", "tool": "draft", "status": "running"}
    assert st("published", live_jobs=[{**job, "doc": "published"}])["key"] == "running"
    assert st("pubrev")["key"] == "published"           # a review after the publish changes no text
    assert st("picks", live_jobs=[{**job, "doc": "picks"}])["key"] == "running"
    assert st("verpicks")["key"] == "picks"              # picks beat versions
    assert st("brief", live_jobs=[{**job, "doc": "other"}])["key"] == "brief"


def test_open_on(b):
    assert st("picks", step="s001")["open_on"] == {"step": "s001", "panel": "text"}               # a step link wins
    assert st(jc.DOC, step="seed")["open_on"] == {"step": "seed", "panel": "text"}
    assert st("published", step=b.review["picks"])["open_on"]["panel"] == "text"     # not its step: ignored
    assert st("picks")["open_on"] == {"step": b.review["picks"], "panel": "picks"}
    assert st(jc.DOC)["open_on"] == {"step": "s001", "panel": "text"}
    assert st("brief")["open_on"] == {"step": None, "panel": "diagram"}
    assert st("pubrev", step=b.review["pubrev"])["open_on"] == {"step": b.review["pubrev"], "panel": "picks"}


def _copy(b: Built, doc: str, name: str):
    src, dst = b.f.docs / doc, b.f.docs / name
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    return dst


def test_newer_saved_with_read_only(b):
    d = _copy(b, jc.DOC, "newer")
    lock = yaml.safe_load((d / "recipe" / "lock.yaml").read_text())
    lock["saved_with"] = "dockitchen 99.0.0"
    (d / "recipe" / "lock.yaml").write_text(yaml.safe_dump(lock))
    s = st("newer")
    assert s["read_only"] is True and s["action"] is None
    assert s["guide"] == "Saved with dockitchen 99.0.0. Upgrade to edit."
    assert s["key"] == "draft" and s["problem"] is None
    for old in ("writer-phase1", "dockitchen 0.0.1", "dockitchen 0.0.11"):
        lock["saved_with"] = old
        (d / "recipe" / "lock.yaml").write_text(yaml.safe_dump(lock))
        s = st("newer")
        assert s["read_only"] is False and s["action"] is not None, old
    assert docstate.newer_than_this("dockitchen 99.0.0") and not docstate.newer_than_this(None)


@pytest.mark.parametrize("file,text,says", [("recipe/lock.yaml", "saved_with: [unclosed", "recipe/lock.yaml"),
                                            ("state.yaml", "current: {nope", "state.yaml"),
                                            ("heads.yaml", "- a list", "heads.yaml"),
                                            ("published.json", "{not json", "published.json")])
def test_broken_document_problem(b, file, text, says):
    d = _copy(b, jc.DOC, "broken")
    (d / file).write_text(text)
    s = st("broken")
    assert (s["key"], s["word"]) == ("broken", "Can't read")
    assert says in s["problem"] and "\n" not in s["problem"]
    assert s["guide"] == f"Can't read this document: {s['problem']}"
    assert s["action"] is None and s["title"] == "broken"
    assert st(jc.DOC)["key"] == "draft"                  # the others still read


def test_missing_document_is_broken_not_an_error(b):
    s = st("no-such-doc")
    assert s["key"] == "broken" and "seed.md" in s["problem"]


def _snapshot(root):
    out = {}
    for p in root.rglob("*"):
        rel = p.relative_to(root)
        if rel.parts[0] in (".dockitchen", ".git"):
            continue
        out[rel.as_posix()] = (p.stat().st_mtime_ns, p.stat().st_size) if p.is_file() else None
    return out


def test_state_writes_nothing(b):
    root = b.f.root
    for d in ("newer", "broken"):
        shutil.rmtree(b.f.docs / d, ignore_errors=True)
    git = lambda: subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True).stdout  # noqa: E731
    before, status = _snapshot(root), git()
    for doc in (jc.DOC, "brief", "picks", "versions", "verpicks", "published", "changed", "pubrev", "nothing"):
        docstate.state(doc)
    assert _snapshot(root) == before
    assert git() == status
