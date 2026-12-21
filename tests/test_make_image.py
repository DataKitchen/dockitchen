"""`dockitchen make-image` (0.2.10): add the document's image maker's step without knowing the maker's name. It
resolves `runner.image_maker_for(doc)`, refuses when there is none, takes the scope from the target (img:... an image,
else a paragraph) and the default `where` from it (replace an image, after a paragraph), and adds the plugin step;
`dockitchen run` then runs it. The app's Make image route and the `make_image` MCP tool run it."""
from __future__ import annotations

import json

import pytest

import json_cases
from json_cases import DOC


@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    f = json_cases.build(tmp_path_factory.mktemp("makeimage"))
    json_cases.add_image_maker(f)
    json_cases._must(["new", "plain", "--template", "post", "--input", "title=Plain"], f.env, f.root)
    return f


@pytest.fixture(autouse=True)
def _env(ws, monkeypatch):
    from dockitchen import workspace
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in ws.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(ws.root)
    workspace._load.cache_clear()


def _cli(ws, *argv):
    code, out, err = json_cases.run_json([*argv, "--json"], ws.env, ws.root)
    return code, json.loads(out), err


def _steps(ws, doc=DOC):
    code, obj, _ = _cli(ws, "status", doc)
    assert code == 0
    return obj


def test_make_image_adds_the_makers_step(ws):
    code, obj, err = _cli(ws, "make-image", DOC, "--target", "p1", "--body", "A bar chart of sales")
    assert code == 0, (obj, err)
    from dockitchen.engine.steps import list_steps
    st = {s.id: s for s in list_steps(DOC)}[obj["step"]]
    assert st.action == "plugin" and st.plugin == json_cases.MAKER and st.scope == "paragraph" and st.target == "p1"
    assert st.extra.get("params") == {"where": "after"} and st.body.strip() == "A bar chart of sales"
    assert obj["lines"][-1].startswith(f"step {obj['step']}: ")
    code, ran, err = _cli(ws, "run", DOC, obj["step"])
    assert code == 0, (ran, err)
    from dockitchen.engine.store import latest_document
    imgs = [e for e in latest_document(DOC, obj["step"]).elements if e.kind == "image"]
    assert imgs and imgs[-1].image.alt == "A bar chart of sales"


def test_make_image_target_must_be_in_the_draft(ws, tmp_path):
    body = tmp_path / "d.md"
    body.write_text("A hero picture\n")
    before = [s["id"] for s in _steps(ws)["steps"]]
    code, obj, err = _cli(ws, "make-image", DOC, "--target", "img:figure", "--body-file", str(body))
    # img:figure is not in the draft: refused before a step is added (img:hero is the one exception, 0.5.2:
    # its placeholder goes under the title first; tests/test_image_maker_params.py)
    assert code == 2 and obj["error"] == "target img:figure is not in the current draft", obj
    assert [s["id"] for s in _steps(ws)["steps"]] == before


def test_make_image_where_and_scope(ws):
    code, obj, err = _cli(ws, "make-image", DOC, "--target", "p1", "--where", "replace", "--body", "A figure")
    assert code == 0, (obj, err)
    from dockitchen.engine.steps import list_steps
    st = {s.id: s for s in list_steps(DOC)}[obj["step"]]
    assert st.extra.get("params") == {"where": "replace"} and st.scope == "paragraph"
    _cli(ws, "drop", DOC, obj["step"])


def test_make_image_without_a_maker_is_refused(ws):
    before = [s["id"] for s in _steps(ws, "plain")["steps"]]
    code, obj, _ = _cli(ws, "make-image", "plain", "--target", "p1", "--body", "A figure")
    assert code == 2 and obj["error"] == "this document has no image maker"
    assert [s["id"] for s in _steps(ws, "plain")["steps"]] == before


def test_make_image_on_a_stale_draft_is_refused(ws):
    before = [s["id"] for s in _steps(ws)["steps"]]
    code, obj, _ = _cli(ws, "make-image", DOC, "--target", "p1", "--after", "seed", "--body", "A figure")
    assert code == 2 and obj["error"].startswith("the draft changed: seed is not the current version")
    assert [s["id"] for s in _steps(ws)["steps"]] == before


def test_make_image_needs_a_description(ws):
    code, obj, _ = _cli(ws, "make-image", DOC, "--target", "p1")
    assert code == 2 and "description" in obj["error"]


@pytest.mark.trust_gate
def test_make_image_with_an_unapproved_maker_adds_no_step(ws):
    """The maker's code is checked before the step is added: a refusal leaves no un-run current step behind."""
    before = [s["id"] for s in _steps(ws)["steps"]]
    current = _steps(ws)["current"]
    code, obj, _ = _cli(ws, "make-image", DOC, "--target", "p1", "--body", "A figure")
    assert code == 2 and "unapproved code" in obj["error"], obj
    assert [s["id"] for s in _steps(ws)["steps"]] == before and _steps(ws)["current"] == current


def test_make_image_no_draft_message_names_an_unrun_step(ws):
    code, obj, _ = _cli(ws, "add", DOC, "revise", "--body", "Shorter.")
    assert code == 0, obj
    try:
        code, err, _ = _cli(ws, "make-image", DOC, "--target", "p1", "--body", "A figure")
        assert code == 2 and err["error"].startswith(f"the current step {obj['step']} has not run yet"), err
    finally:
        _cli(ws, "drop", DOC, obj["step"])


@pytest.mark.trust_gate
def test_make_image_bad_target_is_refused_before_the_trust_gate(ws):
    """A bad target never asks for the maker's approval (nothing is pending for it)."""
    pending = ws.root / ".dockitchen" / "trust" / "pending"
    before = sorted(p.name for p in pending.glob("*")) if pending.is_dir() else []
    code, obj, _ = _cli(ws, "make-image", DOC, "--target", "p99", "--body", "A figure")
    assert code == 2 and obj["error"] == "target p99 is not in the current draft", obj
    assert (sorted(p.name for p in pending.glob("*")) if pending.is_dir() else []) == before


def test_failed_make_drops_its_hero_placeholder(tmp_path, monkeypatch):
    """A Make image job on a draft with no hero adds the hero's place first. When the maker fails, the job puts the draft
    back as it was: the place and the maker's step are both gone (UI review M1)."""
    import time

    from dockitchen import jobs, workspace
    f = json_cases.build(tmp_path / "w")
    json_cases.add_image_maker(f)
    (f.root / "plugins" / json_cases.MAKER / "figure_step.py").write_text(
        "from dockitchen import step_api\n\n\ndef run(doc, ctx):\n    raise RuntimeError('the maker broke')\n\n\n"
        "if __name__ == '__main__':\n    step_api.run(run)\n")
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    workspace._load.cache_clear()
    before = jobs.step_ids(f.root, DOC)
    started = jobs.start(f.root, "image.make", DOC,
                         [["make-image", DOC, "--target=img:hero", "--body-file={file:description.md}"],
                          ["run", DOC, "{step}"]], {"description.md": "A title card"}, 2, stop_on=1)
    end = time.monotonic() + 90
    while jobs.status(started["job"], f.root)["status"] == "running" and time.monotonic() < end:
        time.sleep(0.1)
    st = jobs.status(started["job"], f.root)
    assert st["status"] in ("done", "failed") and st["code"] != 0, st      # the step failed (exit 1)
    assert jobs.step_ids(f.root, DOC) == before
    code, out, err = json_cases.run_json(["status", DOC, "--json"], f.env, f.root)
    assert "hero-placeholder" not in out
