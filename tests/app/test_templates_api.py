"""The Templates API (Step 2.5, Task 5): list and page fields, grouped comments, starting a document (brief only and
with a first draft), the name rule, text going through a file, a command's error shown, hostile text, no templates."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time

import pytest
import yaml

import json_cases as jc
from dockitchen import jobs
from dockitchen.app import bridge
from dockitchen.app.api import templates as api

from .http import get, post, running


def _env(ws: jc.Fixture):
    mp = pytest.MonkeyPatch()
    for k, v in ws.env.items():
        mp.setenv(k, v)
    from dockitchen import workspace
    workspace._load.cache_clear()
    return mp


def _cli(ws, *argv):
    code, out, err = jc.run_json([*argv, "--json"], ws.env, ws.root)
    assert code == 0, (argv, out, err)
    return json.loads(out)


EVIL = "<img src=x onerror=alert(1)>"


def add_template(ws, name: str, spec: dict, files: dict | None = None) -> None:
    d = ws.root / "org" / "templates" / name
    d.mkdir(parents=True)
    (d / "template.yaml").write_text(yaml.safe_dump({"name": name, "version": 1, "voice": "writers/house",
                                                     "brief": "brief.md", **spec}, sort_keys=False))
    (d / "brief.md").write_text("Brief.\n")
    for rel, text in (files or {}).items():
        (d / rel).write_text(text)


@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    f = jc.build(tmp_path_factory.mktemp("tplapi"))
    mp = _env(f)
    _cli(f, "new", "second", "--template", "post", "--input", "title=Second post")
    _cli(f, "comment", "add", jc.DOC, "--body", "Cut the intro, it repeats the title.")
    _cli(f, "comment", "add", "second", "--body", "Which reader is this for?", "--step", "seed")
    _cli(f, "comment", "add", jc.DOC, "--body", "Second note on alpha.")
    add_template(f, "evil", {"label": EVIL, "description": f"{EVIL} <script>window.pwned = 1</script>",
                             "rules": [EVIL], "inputs": [{"key": "topic", "label": EVIL, "required": True}],
                             "steps": [{"id": "x", "label": EVIL, "action": "revise", "body": "brief.md", "calls": 1}]})
    yield f
    mp.undo()


@pytest.fixture(autouse=True)
def _workspace_env(ws, monkeypatch):
    """The suite's own fixtures reset the environment for every test: point it at this module's workspace again."""
    for k, v in ws.env.items():
        monkeypatch.setenv(k, v)
    from dockitchen import workspace
    workspace._load.cache_clear()


@pytest.fixture(scope="module")
def app(ws):
    with running(ws.root, with_site=False) as a:
        yield a


def by_name(app) -> dict:
    r = get(app, "/api/templates")
    assert r.status == 200 and r.header("content-type").startswith("application/json")
    return {t["name"]: t for t in r.json()["templates"]}


def test_template_list_fields(app):
    ts = by_name(app)
    post_t = ts["post"]
    assert {k: post_t[k] for k in ("name", "label", "version", "description", "destinations", "reviewers",
                                    "meta_line", "calls", "calls_text", "extends", "sample")} == {
        "name": "post", "label": "Post", "version": 1, "description": "a post", "destinations": ["Site", "Blog"],
        "reviewers": ["Editor"], "meta_line": "The meta-reviewer applies its picks on its own", "calls": 5,
        "calls_text": "about 5 model calls", "extends": "", "sample": "Some words."}
    assert post_t["used"] == {"count": 2, "last_by": "pat"}
    notes = ts["notes"]
    assert (notes["calls"], notes["calls_text"], notes["destinations"], notes["reviewers"]) == (
        1, "1 model call", [], [])
    assert notes["used"] == {"count": 0, "last_by": None} and notes["sample"] == ""


def test_template_page_fields_and_grouped_comments(app):
    t = get(app, "/api/templates/post").json()
    assert t["label"] == "Post" and t["calls"] == 5 and t["used"]["count"] == 2
    assert t["rules"] == [] and t["shape"] == "Required: section:faq" and t["plugins"] == []
    assert t["steps"] == ["Draft from the brief", "Tidy", "Review by Editor", "Meta-reviewer picks the points",
                          "Apply the picks", "Publish to Site and Blog"]
    assert t["inputs"] == [{"key": "title", "label": "Title", "type": "line", "required": True, "hint": ""},
                           {"key": "audience", "label": "Reader", "type": "line", "required": False, "hint": ""}]
    assert [(v["version"], bool(v["commit"]), bool(v["at"])) for v in t["versions"]] == [(1, True, True)]
    docs = {d["doc"]: d for d in t["documents"]}
    assert set(docs) >= {jc.DOC, "second"} and docs[jc.DOC]["title"] == "A title" and docs[jc.DOC]["version"] == 1
    assert docs["second"]["status"] and docs["second"]["tone"]
    # open comments, grouped by document (every alpha comment before any of second's)
    assert [(c["doc"], c["body"]) for c in t["comments"]] == [
        (jc.DOC, "Cut the intro, it repeats the title."), (jc.DOC, "Second note on alpha."),
        ("second", "Which reader is this for?")]
    assert all(c["author"] and c["id"] and "step" in c for c in t["comments"])
    assert get(app, "/api/templates/notes").json()["comments"] == []


def test_unknown_template_and_bad_name(app):
    assert get(app, "/api/templates/nothing").status == 404
    assert get(app, "/api/templates/Bad..Name").status == 400


def test_like_gives_the_inputs_a_document_was_made_with(app):
    r = get(app, f"/api/templates/post/like/{jc.DOC}").json()
    assert r == {"doc": jc.DOC, "template": "post", "inputs": {"title": "A title", "audience": "engineers"}}
    assert get(app, "/api/templates/post/like/no-such-doc").status == 404


def test_reading_writes_nothing(ws, app):
    def snapshot():
        out = {}
        for dirpath, dirs, files in os.walk(ws.root):
            dirs[:] = [d for d in dirs if d not in (".git", ".dockitchen")]
            for n in files:
                p = os.path.join(dirpath, n)
                out[p] = os.stat(p).st_mtime_ns
        return out
    status = lambda: subprocess.run(["git", "status", "--porcelain"], cwd=ws.root, capture_output=True,   # noqa: E731
                                    text=True).stdout
    before_files, before_git = snapshot(), status()
    for path in ("/api/templates", "/api/templates/post", "/api/templates/notes", f"/api/templates/post/like/{jc.DOC}"):
        assert get(app, path).status == 200
    assert snapshot() == before_files and status() == before_git


def test_start_brief_only_creates_document(ws, app):
    r = post(app, "/api/templates/post/start", {"inputs": {"title": "My First Post!", "audience": "devs"}})
    assert r.status == 200 and r.json() == {"doc": "my-first-post"}
    assert get(app, "/api/docs/my-first-post/state").json()["key"] == "brief"
    saved = yaml.safe_load((ws.docs / "my-first-post" / "recipe" / "inputs.yaml").read_text())
    assert saved == {"title": "My First Post!", "audience": "devs"}
    assert not list((ws.docs / "my-first-post" / "steps").glob("*"))        # no draft step was added


def test_start_with_draft_starts_job_with_estimate(ws, app, monkeypatch):
    seen = {}

    def fake(tool, doc, calls, files=None, estimate_calls=None):
        seen.update(tool=tool, doc=doc, calls=calls, files=files, estimate=estimate_calls)
        return {"job": "20261213-000000-abcd", "status": "running", "doc": doc, "estimate_calls": estimate_calls}
    monkeypatch.setattr(bridge, "start_job", fake)
    r = post(app, "/api/templates/post/start", {"inputs": {"title": "Fake job"}, "draft": True})
    assert r.status == 200 and r.json() == {"doc": "fake-job", "job": "20261213-000000-abcd", "estimate_calls": 5}
    assert seen == {"tool": "draft", "doc": "fake-job",
                    "calls": [["add", "fake-job", "draft", "--scope=document", "--body-file={file:body.md}"],
                              ["run", "fake-job", "{step}"]],
                    "files": {"body.md": "Draft it."}, "estimate": 5}


def test_start_with_draft_really_starts_a_job(ws, app):
    r = post(app, "/api/templates/post/start", {"inputs": {"title": "Real job"}, "draft": True}).json()
    assert "estimate_calls" in r, r
    assert r["doc"] == "real-job" and r["estimate_calls"] == 5
    job = json.loads((ws.root / jobs.DIR / r["job"] / "job.json").read_text())
    assert job["tool"] == "draft" and job["doc"] == "real-job" and job["estimate_calls"] == 5
    for _ in range(300):        # the fake backend has no answers left: the worker ends quickly
        if jobs.status(r["job"], ws.root)["status"] != "running":
            break
        time.sleep(0.1)
    assert jobs.status(r["job"], ws.root)["status"] != "running"


def test_slug_and_clash_suffix(ws, app):
    assert api.slug("  Hello, World!! ") == "hello-world"
    assert api.slug("***") == "document" and api.slug("") == "document"
    assert len(api.slug("word " * 40)) <= 48 and not api.slug("word " * 40).endswith("-")
    names = [post(app, "/api/templates/post/start", {"inputs": {"title": "Clash"}}).json()["doc"] for _ in range(3)]
    assert names == ["clash", "clash-2", "clash-3"]
    assert post(app, "/api/templates/post/start", {"inputs": {"title": "!!!"}}).json()["doc"] == "document"
    assert post(app, "/api/templates/post/start", {"inputs": {"title": "!!!"}}).json()["doc"] == "document-2"
    assert post(app, "/api/templates/notes/start", {"inputs": {"sources": "Library"}}).json()["doc"] == "library-2"


def test_inputs_go_through_a_file(ws, app, monkeypatch):
    text = "Line one\n\"double\" and 'single' {step} $(touch pwned) `touch pwned2` ; touch pwned3 & {file:body.md}"
    ran = []
    real = bridge.run_cli

    def spy(argv, files=None, raise_on_error=True):
        ran.append((list(argv), dict(files or {})))
        return real(argv, files, raise_on_error)
    monkeypatch.setattr(bridge, "run_cli", spy)
    r = post(app, "/api/templates/post/start", {"inputs": {"title": text, "audience": "a\nb"}})
    assert r.status == 200, r.text
    argv, files = ran[0]
    assert argv == ["new", r.json()["doc"], "--template=post", "--inputs-file={file:inputs.yaml}"]
    assert not any(c in a for a in argv for c in ('$(', '`', '"', "'", "\n"))
    assert yaml.safe_load(files["inputs.yaml"]) == {"title": text, "audience": "a\nb"}
    saved = yaml.safe_load((ws.docs / r.json()["doc"] / "recipe" / "inputs.yaml").read_text())
    assert saved["title"] == text and saved["audience"] == "a\nb"
    assert not [p for p in ws.root.rglob("pwned*")]


def test_cli_error_shown_in_form(app):
    r = post(app, "/api/templates/post/start", {"inputs": {"title": ""}})
    assert r.status == 400 and "title (Title) is required" in r.json()["error"]
    r = post(app, "/api/templates/post/start", {"inputs": {"title": "x", "nope": "y"}})
    assert r.status == 400 and "unknown inputs" in r.json()["error"]
    assert post(app, "/api/templates/post/start", {"inputs": {"title": 3}}).status == 400
    assert post(app, "/api/templates/post/start", {"inputs": {"title": "x"}, "draft": "yes"}).status == 400
    assert post(app, "/api/templates/nothing/start", {"inputs": {}}).status == 404


def test_hostile_template_text_is_text(app):
    """The API sends the text as JSON data; the page shows it as text (test_templates_page.py)."""
    r = get(app, "/api/templates")
    assert r.header("content-type").startswith("application/json") and r.header("x-content-type-options") == "nosniff"
    t = by_name(app)["evil"]
    assert t["label"] == EVIL and "<script>" in t["description"]
    d = get(app, "/api/templates/evil").json()
    assert d["rules"] == [EVIL] and d["steps"][1] == EVIL and d["inputs"][0]["label"] == EVIL


def test_no_templates_empty_state(tmp_path):
    f = jc.build(tmp_path)
    shutil.rmtree(f.root / "org" / "templates")
    mp = _env(f)
    try:
        with running(f.root) as a:
            assert get(a, "/api/templates").json() == {"templates": [], "subscription": False, "subscription_backend": None}
            assert get(a, "/api/templates/post").status == 404
    finally:
        mp.undo()


# ---------- 0.5.3 Task 12: the first draft's dollars, from the server's models ----------

@pytest.fixture
def with_models(app):
    """Swap the running server's `models:` for one test (the handler reads `req.server.cfg` on every request)."""
    import dataclasses
    web = app.app.state.web
    keep = web.cfg

    def use(setting):
        web.cfg = dataclasses.replace(keep, models=setting)
    yield use
    web.cfg = keep


def get_template(app, name: str) -> dict:
    return by_name(app)[name]


def test_templates_api_estimate_usd(app, with_models):
    from dockitchen import providers
    from dockitchen.server.config import ModelSetting
    anthropic = providers.PROVIDERS["anthropic"]
    with_models(ModelSetting(backend="anthropic", roles=dict(anthropic.models)))
    r = get(app, "/api/templates").json()
    t = next(x for x in r["templates"] if x["name"] == "post")
    assert r["subscription"] is False and r["subscription_backend"] is None
    from dockitchen.engine import templates_lib as tl
    counted = tl.call_count(tl.load("post"))
    assert counted["total"] == t["calls"]       # the count on the line and the dollars describe the same calls
    assert t["estimate_usd"] > 0 and t["estimate_usd"] == providers.estimate_calls_usd(anthropic.models, counted)
    assert get(app, "/api/templates/post").json()["estimate_usd"] == t["estimate_usd"]


def test_estimate_null_on_claude_code(app, with_models):
    from dockitchen import providers
    from dockitchen.server.config import ModelSetting
    with_models(ModelSetting(backend="claude-cli", roles=dict(providers.PROVIDERS["claude-code"].models)))
    r = get(app, "/api/templates").json()
    assert r["subscription"] is True and r["subscription_backend"] == "claude-cli"
    assert all(t["estimate_usd"] is None for t in r["templates"])
    with_models(ModelSetting(backend="claude-cli"))       # bare model names on the subscription backend: still no dollars
    r = get(app, "/api/templates").json()
    assert r["subscription"] is True and get_template(app, "post")["estimate_usd"] is None


def test_codex_cli_is_a_subscription_but_not_the_claude_plan(app, with_models):
    from dockitchen.server.config import ModelSetting
    with_models(ModelSetting(backend="codex-cli"))
    r = get(app, "/api/templates").json()
    assert (r["subscription"], r["subscription_backend"]) == (True, "codex-cli")
    assert get_template(app, "post")["estimate_usd"] is None


def test_estimate_null_for_an_unpriced_model(app, with_models):
    from dockitchen.server.config import ModelSetting
    with_models(ModelSetting(backend="litellm", default="openai/no-such-model"))
    r = get(app, "/api/templates").json()
    assert r["subscription"] is False and get_template(app, "post")["estimate_usd"] is None


def test_workspace_off_laptop_reads_nothing_more(app):
    w = get(app, "/api/workspace").json()
    assert (w["laptop"], w["published_any"], w["documents"]) == (False, False, None)
