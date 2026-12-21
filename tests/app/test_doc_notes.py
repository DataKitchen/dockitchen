"""A document's notes and the way back to them (Step 2.6, plan B17, Task 48c): `GET`/`PUT /api/docs/{doc}/notes`,
`POST /api/docs/{doc}/redraft`, and what the canvas's data says when the notes changed after the first draft.

The notes are the template's inputs (`notes_inputs.title_and_notes_keys`): the `article` template here has a title and
a `brief`. Saving rewrites `recipe/inputs.yaml` and the seed through `dockitchen set-inputs` and reruns nothing; the
draft steps are then out of date, exactly as the canvas already dashes steps made with an earlier brief."""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess

import pytest
import yaml

import json_cases as jc
from dockitchen.app import bridge

from .http import post, request, running, write_headers
from .test_actions_api import Recorder
from .workspace import DRAFT, _answers, _js, build_app_ws

NOTES = "Tests all passed. The revenue dashboard was still wrong.\n\nAngle: Passing tests are not right data."
TITLE = "Green dashboard, wrong numbers"


def _article(f) -> None:
    """A template whose second input is the notes (`brief`, type text)."""
    t = f.root / "org" / "templates" / "article"
    t.mkdir(parents=True)
    (t / "template.yaml").write_text(yaml.safe_dump({
        "name": "article", "label": "Article", "description": "a long read", "version": 1, "voice": "writers/house",
        "inputs": [{"key": "title", "label": "Working title", "required": True},
                   {"key": "brief", "label": "Notes", "type": "text"}],
        "brief": "brief.md", "review": {"panel": ["editor"]}}, sort_keys=False))
    (t / "brief.md").write_text("# {title}\n\nAn article.\n")


def _new_drafted(f, doc: str) -> None:
    inputs = f.root.parent / f"{doc}-inputs.yaml"
    inputs.write_text(yaml.safe_dump({"title": TITLE, "brief": NOTES}, allow_unicode=True))
    _js(f, "new", doc, "--template", "article", "--inputs-file", str(inputs))
    jc.add_step(f, "s001", doc=doc, after="seed", action="draft", persona="writers/house", body="Draft.\n")
    _answers(f, DRAFT)
    _js(f, "run", doc, "s001", "--no-review", "--no-steps")


@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    f = build_app_ws(tmp_path_factory.mktemp("docnotes"))
    _article(f)
    for doc in ("noted", "claimed", "redrafted", "spied", "switched", "planned", "held"):
        _new_drafted(f, doc)
    _js(f, "new", "fresh", "--template", "article", "--input", "title=Not drafted yet")
    _js(f, "new", "bare")                       # no template (made before every document had one)
    _js(f, "new", "bare-api")
    env = {**os.environ, **f.env}
    for args in (("add", "-A"), ("commit", "-q", "-m", "article documents")):
        subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, env=env)
    return f


@pytest.fixture(scope="module")
def app(ws):
    with running(ws.root) as a:
        yield a


@pytest.fixture(autouse=True)
def _env(ws, monkeypatch):
    for k, v in ws.env.items():
        monkeypatch.setenv(k, v)
    from dockitchen import workspace
    workspace._load.cache_clear()


@pytest.fixture
def started(monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(bridge, "executor", lambda: (rec, "fake"))
    return rec


def get(app, path):
    return request(app.port, "GET", path, {"Cookie": app.cookies})


def put(app, path, obj):
    return request(app.port, "PUT", path, write_headers(app), json.dumps(obj))


def _ok(r, status=200):
    assert r.status == status, (r.status, r.text)
    return r.json()


def canvas(app, doc) -> dict:
    return _ok(get(app, f"/docs/{doc}/canvas/data.json"))


# ---------- GET ----------

def test_notes_of_a_drafted_document(ws, app):
    out = _ok(get(app, "/api/docs/noted/notes"))
    assert out["title"] == TITLE and out["notes"] == NOTES
    assert out["template"] == "article" and out["template_label"] == "Article" and out["template_detail"] == "a long read"
    assert out["drafted"] is True and out["changed"] is False and out["stale_steps"] == 0
    assert out["version"] == 1 and out["reviewers"] == 0
    assert dt.datetime.fromisoformat(out["drafted_at"]).tzinfo is not None
    card = canvas(app, "noted")["notes"]
    assert card["title"] == TITLE and card["changed"] is False and card["template_label"] == "Article"
    assert card["angle"] == "Passing tests are not right data."
    assert card["excerpt"].startswith("Tests all passed.") and len(card["excerpt"]) <= 141


def test_notes_before_any_draft(ws, app):
    out = _ok(get(app, "/api/docs/fresh/notes"))
    assert out["title"] == "Not drafted yet" and out["notes"] == ""
    assert out["drafted"] is False and out["drafted_at"] is None and out["changed"] is False and out["version"] == 0


def test_notes_of_a_missing_document(ws, app):
    assert get(app, "/api/docs/no-such-doc/notes").status == 404


# ---------- PUT ----------

def test_notes_edit_marks_draft_stale(ws, app):
    doc = "noted"
    seed = ws.docs / doc / "recipe" / "seed.md"
    before = seed.read_text()
    out = _ok(put(app, f"/api/docs/{doc}/notes", {"title": TITLE, "notes": NOTES + "\n\nFinance found it first."}))
    assert out["changed"] is True and out["stale_steps"] > 0 and out["notes"].endswith("Finance found it first.")
    assert "Finance found it first." in seed.read_text()
    inputs = yaml.safe_load((ws.docs / doc / "recipe" / "inputs.yaml").read_text())
    assert inputs["brief"].endswith("Finance found it first.") and inputs["title"] == TITLE
    assert not list((ws.docs / doc / "build" / "s001" / "runs").glob("2-*")), "saving reruns nothing"
    data = canvas(app, doc)
    assert data["notes"]["changed"] is True and data["notes"]["stale_steps"] == out["stale_steps"]
    draft = next(n for n in data["nodes"] if n["id"] == "s001-out")
    assert draft["stale"] is True
    assert any(n["id"] == "pending-seed" for n in data["nodes"])        # the edited brief, not run yet
    # the original text back: the seed is the one the draft was made from again
    out = _ok(put(app, f"/api/docs/{doc}/notes", {"title": TITLE, "notes": NOTES}))
    assert out["changed"] is False and out["stale_steps"] == 0
    assert seed.read_text() == before
    assert canvas(app, doc)["notes"]["changed"] is False


def test_put_notes_refused_while_someone_else_claims_it(ws, app):
    doc = "claimed"
    until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=4)).replace(microsecond=0).isoformat()
    since = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    claims = ws.root / ".claims"
    claims.mkdir(exist_ok=True)
    (claims / f"{doc}.yaml").write_text(yaml.safe_dump({"who": "sam", "since": since, "note": "", "expires": until}))
    seed = ws.docs / doc / "recipe" / "seed.md"
    before = seed.read_text()
    r = put(app, f"/api/docs/{doc}/notes", {"title": TITLE, "notes": "Something else."})
    assert r.status == 409, r.text
    assert "claimed by sam" in r.json()["error"]
    assert seed.read_text() == before


@pytest.mark.parametrize("body, why", [
    ({"title": "", "notes": "x"}, "title"),
    ({"title": "A title", "notes": 3}, "notes"),
    ({"title": "A\x00b" * 200, "notes": "x"}, "title"),
])
def test_put_notes_checks_its_body(ws, app, body, why):
    r = put(app, "/api/docs/noted/notes", body)
    assert r.status == 400 and why in r.json()["error"], r.text


def test_put_notes_never_puts_text_on_a_command_line(ws, app, monkeypatch):
    seen = []
    real = bridge.run_cli

    def spy(argv, files=None, raise_on_error=True, **kw):
        seen.append((list(argv), dict(files or {})))
        return real(argv, files, raise_on_error, **kw)
    monkeypatch.setattr(bridge, "run_cli", spy)
    _ok(put(app, "/api/docs/spied/notes", {"title": TITLE, "notes": NOTES + " More."}))
    (argv, files), = [s for s in seen if "set-inputs" in s[0]]
    assert argv == ["--respect-claims", "set-inputs", "spied", "--inputs-file={file:inputs.yaml}"]
    assert yaml.safe_load(files["inputs.yaml"]) == {"title": TITLE, "brief": NOTES + " More."}
    # the same text again (a blur with nothing typed, trailing spaces trimmed as saved): no command, no commit
    seen.clear()
    out = _ok(put(app, "/api/docs/spied/notes", {"title": TITLE + " ", "notes": NOTES + " More.\n"}))
    assert seen == [] and out["notes"] == NOTES + " More."


# ---------- Redraft ----------

def test_redraft_shows_plan_before_running(ws, app, started, monkeypatch):
    doc = "redrafted"
    _ok(put(app, f"/api/docs/{doc}/notes", {"title": TITLE, "notes": "New notes for the redraft."}))
    seen = []
    real = bridge.run_cli

    envs = []

    def spy(argv, files=None, raise_on_error=True, **kw):
        out = real(argv, files, raise_on_error, **kw)
        seen.append(out)
        envs.append(kw.get("extra_env"))
        return out
    monkeypatch.setattr(bridge, "run_cli", spy)
    plan = _ok(post(app, f"/api/docs/{doc}/redraft", {}))
    (cli_plan,) = seen                       # the counts are replay's JSON plan, not its printed lines
    assert envs == [{"DOCKITCHEN_SYNC": "manual"}]      # planning never pulls
    assert plan["steps"] == len(cli_plan["steps"]) == 1 and plan["calls"] == cli_plan["calls"] >= 1
    assert "job" not in plan
    assert started.jobs == []
    out = _ok(post(app, f"/api/docs/{doc}/redraft", {"yes": True}))
    assert out["job"] and out["estimate_calls"] == plan["calls"]
    (job,) = started.jobs
    assert job["tool"] == "replay" and job["doc"] == doc and job["calls"] == [["--respect-claims", "replay", doc, "seed", "--yes"]]
    assert job["estimate"] == plan["calls"]


def test_redraft_checks_yes(ws, app, started):
    r = post(app, "/api/docs/redrafted/redraft", {"yes": "please"})
    assert r.status == 400 and started.jobs == []


# ---------- Switch template (Task 48c part 2) ----------

def _snapshot(ws, doc) -> dict:
    return yaml.safe_load((ws.docs / doc / "recipe" / "template" / "source.yaml").read_text())


def _dirty(ws, doc) -> str:
    env = {**os.environ, **ws.env}
    return subprocess.run(["git", "status", "--porcelain", "--", str(ws.docs / doc)], cwd=ws.root, capture_output=True,
                          text=True, env=env).stdout


def test_template_adopt_plan_writes_nothing(ws):
    """`template adopt --switch --plan`: what the switch would make stale and its replay cost; nothing is written."""
    doc = "planned"
    before = (ws.docs / doc / "recipe" / "template" / "source.yaml").read_text()
    out = _js(ws, "template", "adopt", doc, "post", "--switch", "--plan")
    assert out["plan"] is True and out["mode"] == "switch" and out["from"] == "article@1" and out["template"] == "post"
    assert out["stale"] == ["s001"] and out["replay_calls"] >= 1
    assert "step" not in out                                   # a plan changes no step: no step line
    assert (ws.docs / doc / "recipe" / "template" / "source.yaml").read_text() == before
    assert _dirty(ws, doc) == ""
    code, o, e = jc.run_json(["template", "adopt", doc, "post", "--plan", "--json"], ws.env, ws.root)
    assert code == 2 and "--switch" in o                       # a plan is of a switch


def test_template_adopt_is_a_step_making_command(ws):
    """The switch itself changes the document: the step line, and someone else's claim refuses it under
    --respect-claims, as every other step-making command."""
    doc = "held"
    until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=4)).replace(microsecond=0).isoformat()
    since = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    claims = ws.root / ".claims"
    claims.mkdir(exist_ok=True)
    (claims / f"{doc}.yaml").write_text(yaml.safe_dump({"who": "sam", "since": since, "note": "", "expires": until}))
    try:
        code, o, e = jc.run_json(["--respect-claims", "template", "adopt", doc, "post", "--switch", "--json"],
                                 ws.env, ws.root)
        assert code == 2 and "claimed by sam" in o, (o, e)
        assert _snapshot(ws, doc)["template"] == "article"
    finally:
        (claims / f"{doc}.yaml").unlink()
    out = _js(ws, "template", "adopt", doc, "post", "--switch")
    assert out["mode"] == "switch" and out["stale"] == ["s001"] and out["step"] == "s001"
    assert out["lines"][-1] == f"step s001: {out['path']}"
    assert _snapshot(ws, doc)["template"] == "post"


def test_switch_template_shows_plan_before_switching(ws, app, monkeypatch):
    doc = "switched"
    seen = []
    real = bridge.run_cli

    def spy(argv, files=None, raise_on_error=True, **kw):
        seen.append(list(argv))
        return real(argv, files, raise_on_error, **kw)
    monkeypatch.setattr(bridge, "run_cli", spy)
    plan = _ok(post(app, f"/api/docs/{doc}/template", {"template": "post"}))
    assert seen == [["template", "adopt", doc, "post", "--switch", "--plan"]]
    assert plan == {"template": "post", "template_label": "Post", "from": "article", "from_label": "Article",
                    "stale": ["s001"], "steps": 1, "calls": plan["calls"]} and plan["calls"] >= 1
    assert _snapshot(ws, doc)["template"] == "article"         # the plan switched nothing
    seen.clear()
    out = _ok(post(app, f"/api/docs/{doc}/template", {"template": "post", "yes": True}))
    assert seen[0] == ["--respect-claims", "template", "adopt", doc, "post", "--switch"]
    assert out["template"] == "post" and out["template_label"] == "Post"
    assert _snapshot(ws, doc)["template"] == "post"
    # the same template again: nothing to switch
    r = post(app, f"/api/docs/{doc}/template", {"template": "post"})
    assert r.status == 409 and "already" in r.json()["error"]


@pytest.mark.parametrize("body, status", [({}, 400), ({"template": "-x"}, 400), ({"template": "nothing"}, 404),
                                          ({"template": "post", "yes": "please"}, 400)])
def test_switch_template_checks_its_body(ws, app, body, status):
    r = post(app, "/api/docs/noted/template", body)
    assert r.status == status, r.text
    assert _snapshot(ws, "noted")["template"] == "article"


def test_notes_say_who_claims_it(ws, app):
    """GET notes names someone else's claim, so the Notes view opens read-only."""
    assert _ok(get(app, "/api/docs/noted/notes"))["claimed"] is None
    doc = "claimed"
    until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=4)).replace(microsecond=0).isoformat()
    since = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    claims = ws.root / ".claims"
    claims.mkdir(exist_ok=True)
    (claims / f"{doc}.yaml").write_text(yaml.safe_dump({"who": "sam", "since": since, "note": "", "expires": until}))
    assert "claimed by sam" in _ok(get(app, f"/api/docs/{doc}/notes"))["claimed"]


def test_draft_an_existing_document_without_reviewers(ws, app, started):
    """The Notes view's Draft it, for a document made with "Save notes, draft later": the existing draft route,
    with or without the review round."""
    out = _ok(post(app, "/api/docs/fresh/draft", {"reviews": False}))
    (job,) = started.jobs
    assert job["calls"][1] == ["run", "fresh", "{step}", "--no-review"] and out["estimate_calls"] == 1
    started.jobs.clear()
    _ok(post(app, "/api/docs/fresh/draft", {}))
    assert started.jobs[0]["calls"][1] == ["run", "fresh", "{step}"]
    assert post(app, "/api/docs/fresh/draft", {"reviews": "no"}).status == 400


def _tree(ws, doc) -> dict:
    root = ws.docs / doc
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_adopt_plan_never_touches_the_document(ws, monkeypatch):
    """The plan is worked out in a temporary folder: the document's files and git status are byte for byte the same
    afterwards, also when counting the cost fails halfway."""
    from dockitchen import workspace
    from dockitchen.engine import template_cli
    workspace._load.cache_clear()
    doc = "planned"
    before, status = _tree(ws, doc), _dirty(ws, doc)
    res, stale, calls = template_cli._adopt_plan(doc, "post")
    assert res["mode"] == "switch" and stale == ["s001"] and calls >= 1
    assert _tree(ws, doc) == before and _dirty(ws, doc) == status
    real, n = template_cli._replay_cost, []

    def boom(d):
        n.append(d)
        if len(n) == 2:          # the count with the candidate snapshot in place
            raise RuntimeError("the cost could not be counted")
        return real(d)
    monkeypatch.setattr(template_cli, "_replay_cost", boom)
    with pytest.raises(RuntimeError):
        template_cli._adopt_plan(doc, "post")
    assert len(n) == 2 and _tree(ws, doc) == before and _dirty(ws, doc) == status
    from dockitchen.engine import templates_lib as tl
    assert tl.snapshot_dir(doc) == ws.docs / doc / "recipe" / "template"      # the override is gone


def test_adopt_plan_for_a_document_with_no_template(ws):
    before = _tree(ws, "bare")
    out = _js(ws, "template", "adopt", "bare", "article", "--plan")
    assert out["plan"] is True and out["mode"] == "baseline" and out["stale"] == [] and "from" not in out
    assert _tree(ws, "bare") == before


def test_attach_a_template_through_the_route(ws, app, monkeypatch):
    """A document with no template (on a team document a local adopt is refused) gets one from the Notes view."""
    doc = "bare-api"
    seen = []
    real = bridge.run_cli

    def spy(argv, files=None, raise_on_error=True, **kw):
        seen.append(list(argv))
        return real(argv, files, raise_on_error, **kw)
    monkeypatch.setattr(bridge, "run_cli", spy)
    plan = _ok(post(app, f"/api/docs/{doc}/template", {"template": "article"}))
    assert seen == [["template", "adopt", doc, "article", "--plan"]]
    assert plan["from"] is None and plan["steps"] == 0 and plan["template_label"] == "Article"
    assert not (ws.docs / doc / "recipe" / "template").exists()
    out = _ok(post(app, f"/api/docs/{doc}/template", {"template": "article", "yes": True}))
    assert seen[-1] == ["--respect-claims", "template", "adopt", doc, "article"]
    assert out["template"] == "article" and _snapshot(ws, doc)["template"] == "article"


def test_reuse_points_at_attach_a_template(ws):
    from dockitchen.app.api import reuse
    from dockitchen.app.routes import ApiError
    with pytest.raises(ApiError) as e:
        reuse._need_template("bare")
    assert "Attach a template on its Notes view (/docs/bare/notes)" in e.value.message


def test_redraft_plan_does_not_pull(ws, app, started, monkeypatch):
    """The Redraft plan is `replay <doc> seed` with DOCKITCHEN_SYNC=manual: planning must not pull (final review M4)."""
    seen = []
    real = bridge.run_cli
    monkeypatch.setattr(bridge, "run_cli", lambda argv, files=None, raise_on_error=True, **kw:
                        (seen.append((list(argv), kw.get("extra_env"))), real(argv, files, raise_on_error, **kw))[1])
    _ok(post(app, "/api/docs/redrafted/redraft", {}))
    assert seen == [(["replay", "redrafted", "seed"], {"DOCKITCHEN_SYNC": "manual"})]


def test_redraft_respects_another_persons_claim(ws, app, started):
    doc = "redrafted"
    until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=4)).replace(microsecond=0).isoformat()
    since = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    claims = ws.root / ".claims"
    claims.mkdir(exist_ok=True)
    (claims / f"{doc}.yaml").write_text(yaml.safe_dump({"who": "sam", "since": since, "note": "", "expires": until}))
    try:
        _ok(post(app, f"/api/docs/{doc}/redraft", {"yes": True}))
        assert started.jobs[-1]["calls"][0][0] == "--respect-claims"       # the job refuses at its first call
        code, o, e = jc.run_json(["--respect-claims", "replay", doc, "seed", "--yes", "--json"], ws.env, ws.root)
        assert code == 2 and "claimed by sam" in o, (o, e)
    finally:
        (claims / f"{doc}.yaml").unlink()
