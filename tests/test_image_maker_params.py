"""An image maker setting carries params (0.2.11): `image_maker: {plugin: <name>, params: {image_style: x}}` next to
the short `image_maker: <name>`, in a template and in `defaults.image_maker`. Make image passes the params as `--set`
on the plugin step it adds (before `where`), so the maker reads them in ctx.params and the recorded step replays the
same; status shows them as `image_maker_params`."""
from __future__ import annotations

import json

import pytest
import yaml

import json_cases
from json_cases import DOC, MAKER
from dockitchen.engine import image_maker as im

LONG = {"plugin": MAKER, "params": {"image_style": "sketch", "size": 2, "bold": True}}


# -- the two forms ------------------------------------------------------------------------------------------------------

def test_both_forms_split_into_name_and_params():
    assert im.split("acme-figure") == ("acme-figure", {})
    assert im.split({"plugin": "acme-figure"}) == ("acme-figure", {})
    assert im.split({"plugin": "acme-figure", "params": {"image_style": "x", "n": 1.5}}) == \
        ("acme-figure", {"image_style": "x", "n": 1.5})
    assert im.split(None) is None and im.split("") is None
    assert im.name_of({"plugin": "acme-figure", "params": {}}) == "acme-figure"


@pytest.mark.parametrize("value, says", [
    ({"params": {"image_style": "x"}}, "image_maker.plugin must be a step plugin's name"),
    ({"plugin": ""}, "image_maker.plugin must be a step plugin's name"),
    ({"plugin": "acme-figure", "params": ["x"]}, "image_maker.params must be a mapping"),
    ({"plugin": "acme-figure", "params": "image_style=x"}, "image_maker.params must be a mapping"),
    ({"plugin": "acme-figure", "params": {"image_style": {"a": 1}}}, "image_maker.params.image_style must be"),
    ({"plugin": "acme-figure", "params": {"image_style": ["a"]}}, "image_maker.params.image_style must be"),
    ({"plugin": "acme-figure", "params": {"image_style": None}}, "image_maker.params.image_style must be"),
    ({"plugin": "acme-figure", "params": {"where": "after"}}, "'where' is Make image's own"),
    ({"plugin": "acme-figure", "params": {"Image Style": "x"}}, "is not a param name"),
    ({"plugin": "acme-figure", "style": "x"}, "unknown key 'style'"),
    (3, "must be a step plugin's name or a mapping"),
])
def test_bad_long_forms_are_refused(value, says):
    errs = im.errors(value)
    assert any(says in e for e in errs), errs
    assert im.split(value) is None


def test_describe_and_set_values():
    assert im.describe("acme-figure", {}) == "acme-figure"
    assert im.describe("acme-figure", {"image_style": "sketch", "bold": True}) == \
        "acme-figure (image_style=sketch, bold=true)"
    assert [im.set_value(v) for v in ("x", 2, 1.5, False)] == ["x", "2", "1.5", "false"]


# -- make-image and status ----------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    f = json_cases.build(tmp_path_factory.mktemp("makerparams"))
    json_cases.add_image_maker(f)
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
    yield
    _snapshot(ws, MAKER)         # each test starts from the short form in the snapshot and no defaults
    _defaults(ws, None)


def _cli(ws, *argv):
    code, out, err = json_cases.run_json([*argv, "--json"], ws.env, ws.root)
    return code, json.loads(out), err


def _snapshot(ws, value, doc=DOC):
    p = ws.docs / doc / "recipe" / "template" / "template.yaml"
    t = yaml.safe_load(p.read_text())
    if value is None:
        t.pop("image_maker", None)
    else:
        t["image_maker"] = value
    p.write_text(yaml.safe_dump(t, sort_keys=False))


def _defaults(ws, value):
    from dockitchen import workspace
    p = ws.root / workspace.FILE
    data = yaml.safe_load(p.read_text()) or {}
    d = data.setdefault("defaults", {})
    if value is None:
        d.pop("image_maker", None)
    else:
        d["image_maker"] = value
    p.write_text(yaml.safe_dump(data, sort_keys=False))
    workspace._load.cache_clear()


def _step(obj):
    from dockitchen.engine.steps import list_steps
    return {s.id: s for s in list_steps(DOC)}[obj["step"]]


def _step_file(ws, obj) -> str:
    return _step(obj).path.read_text()


def test_short_form_records_exactly_what_it_did(ws):
    """An existing short-form document is unchanged: the step file holds only `where` in its params."""
    code, obj, err = _cli(ws, "make-image", DOC, "--target", "p1", "--body", "A figure")
    assert code == 0, (obj, err)
    try:
        assert _step(obj).extra["params"] == {"where": "after"}
        text = _step_file(ws, obj)
        assert "where: after" in text and "image_style" not in text
    finally:
        _cli(ws, "drop", DOC, obj["step"])


def test_long_form_params_reach_the_step_and_ctx_params(ws):
    _snapshot(ws, LONG)
    code, obj, err = _cli(ws, "make-image", DOC, "--target", "p1", "--body", "A bar chart")
    assert code == 0, (obj, err)
    try:
        params = _step(obj).extra["params"]
        assert params == {"image_style": "sketch", "size": 2, "bold": True, "where": "after"}
        assert list(params)[-1] == "where"          # the params come first, where last
        code, ran, err = _cli(ws, "run", DOC, obj["step"])
        assert code == 0, (ran, err)
        from dockitchen.engine.store import latest_document
        imgs = [e for e in latest_document(DOC, obj["step"]).elements if e.kind == "image"]
        assert imgs[-1].image.alt == "A bar chart [style: sketch]"
    finally:
        _cli(ws, "drop", DOC, obj["step"])


def test_where_option_wins(ws):
    _snapshot(ws, LONG)
    code, obj, err = _cli(ws, "make-image", DOC, "--target", "p1", "--where", "replace", "--body", "A figure")
    assert code == 0, (obj, err)
    try:
        assert _step(obj).extra["params"]["where"] == "replace"
    finally:
        _cli(ws, "drop", DOC, obj["step"])


def test_a_setting_with_a_where_param_is_no_maker(ws):
    """Validation refuses it; a snapshot written by hand anyway reads as no maker, so Make image adds nothing."""
    _snapshot(ws, {"plugin": MAKER, "params": {"where": "replace"}})
    code, obj, _ = _cli(ws, "make-image", DOC, "--target", "p1", "--body", "A figure")
    assert code == 2 and obj["error"] == "this document has no image maker"


def test_defaults_long_form_and_template_wins_whole(ws):
    from dockitchen.engine.runner import image_maker_for, image_maker_setting
    _defaults(ws, {"plugin": MAKER, "params": {"image_style": "company"}})
    _snapshot(ws, None)
    assert image_maker_setting(DOC) == (MAKER, {"image_style": "company"})
    assert image_maker_for(DOC) == MAKER
    _snapshot(ws, MAKER)            # the template's short form wins whole: no params from the defaults
    assert image_maker_setting(DOC) == (MAKER, {})
    _snapshot(ws, {"plugin": MAKER, "params": {"size": 3}})
    assert image_maker_setting(DOC) == (MAKER, {"size": 3})
    _snapshot(ws, {"plugin": "acme-missing", "params": {"size": 3}})     # a missing maker never falls back
    assert image_maker_setting(DOC) is None and image_maker_for(DOC) is None


def test_status_shows_the_params(ws):
    code, obj, _ = _cli(ws, "status", DOC)
    assert code == 0 and obj["image_maker"] == MAKER and obj["image_maker_params"] == {}
    _snapshot(ws, LONG)
    code, obj, _ = _cli(ws, "status", DOC)
    assert obj["image_maker"] == MAKER and obj["image_maker_params"] == LONG["params"]
    code, out, _ = json_cases.run_json(["status", DOC], ws.env, ws.root)
    assert f"image maker: {MAKER} (image_style=sketch, size=2, bold=true; up to 2 model calls)" in out
    _snapshot(ws, None)
    code, obj, _ = _cli(ws, "status", DOC)
    assert obj["image_maker"] is None and obj["image_maker_params"] == {}


def test_workspace_refuses_a_bad_defaults_maker(ws):
    _defaults(ws, {"plugin": MAKER, "params": {"where": "after"}})
    code, obj, _ = _cli(ws, "status", DOC)
    assert code != 0 and "defaults.image_maker.params: 'where'" in obj["error"], obj


def test_a_text_param_that_would_change_type_is_refused(ws):
    """`--set n=3` records the number 3: a text "3" in the setting would replay as another value, so nothing is added."""
    from dockitchen.engine.steps import list_steps
    before = [s.id for s in list_steps(DOC)]
    _snapshot(ws, {"plugin": MAKER, "params": {"n": "3"}})
    code, obj, _ = _cli(ws, "make-image", DOC, "--target", "p1", "--body", "A figure")
    assert code == 2 and "param n = '3' would be recorded as 3" in obj["error"], obj
    assert [s.id for s in list_steps(DOC)] == before
