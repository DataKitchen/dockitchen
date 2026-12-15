"""The document state names the image maker (2026-12-14): the template's `image_maker`, else `defaults.image_maker`."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

import json_cases as jc
from dockitchen import workspace
from dockitchen.app import docstate
from dockitchen.engine import templates_lib as tl
from dockitchen.engine.config import doc_paths
from dockitchen.engine.runner import image_maker_for

PLUGIN = Path(__file__).resolve().parent.parent / "fixtures" / "steps_images" / "maker_step.py"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    f = jc.build(tmp_path)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    f.plugins = {}
    return f


def _file(f) -> Path:
    return f.root / workspace.FILE


def _register(f, name: str, **manifest) -> None:
    d = f.root / "plugins" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "maker_step.py").write_text(PLUGIN.read_text())
    base = {"name": name, "api_version": 1, "kind": "step", "command": ["{python}", "maker_step.py"],
            "files": ["maker_step.py"], "timeout": 60}
    (d / "plugin.yaml").write_text(yaml.safe_dump({**base, **manifest}, sort_keys=False))
    data = yaml.safe_load(_file(f).read_text()) or {}
    data.setdefault("plugins", {})[name] = str(d / "plugin.yaml")
    _file(f).write_text(yaml.safe_dump(data, sort_keys=False))
    _reset()


def _default(f, name) -> None:
    data = yaml.safe_load(_file(f).read_text()) or {}
    data.setdefault("defaults", {})["image_maker"] = name
    _file(f).write_text(yaml.safe_dump(data, sort_keys=False))
    _reset()


def _snapshot_maker(doc: str, name) -> None:
    p = doc_paths(doc).recipe / "template" / "template.yaml"
    t = yaml.safe_load(p.read_text())
    t["image_maker"] = name
    p.write_text(yaml.safe_dump(t, sort_keys=False))
    _reset()


def _reset() -> None:
    workspace._load.cache_clear()
    docstate.clear_cache()


def test_no_setting_means_no_maker(ws):
    assert docstate.state(jc.DOC).image_maker is None
    assert image_maker_for(jc.DOC) is None


def test_workspace_default_names_the_maker_with_its_max_calls(ws):
    _register(ws, "acme-figure", max_calls=2)
    _default(ws, "acme-figure")
    assert docstate.state(jc.DOC).image_maker == {"name": "acme-figure", "max_calls": 2}
    assert docstate.as_json(docstate.state(jc.DOC))["image_maker"] == {"name": "acme-figure", "max_calls": 2}


def test_default_naming_an_unknown_plugin_is_none(ws):
    _default(ws, "acme-nothing")
    assert docstate.state(jc.DOC).image_maker is None


def test_template_maker_beats_the_default_for_its_documents_only(ws):
    _register(ws, "acme-figure", max_calls=2)
    _register(ws, "acme-other")
    _default(ws, "acme-figure")
    jc._must(["new", "second", "--template", "post", "--input", "title=Second"], ws.env, ws.root)
    _snapshot_maker(jc.DOC, "acme-other")
    assert docstate.state(jc.DOC).image_maker == {"name": "acme-other", "max_calls": 1}
    assert docstate.state("second").image_maker == {"name": "acme-figure", "max_calls": 2}


def test_template_maker_works_without_a_workspace_default(ws):
    _register(ws, "acme-other")
    _snapshot_maker(jc.DOC, "acme-other")
    assert docstate.state(jc.DOC).image_maker == {"name": "acme-other", "max_calls": 1}


def test_template_naming_a_missing_maker_does_not_fall_back(ws):
    _register(ws, "acme-figure")
    _default(ws, "acme-figure")
    _snapshot_maker(jc.DOC, "acme-missing")
    assert docstate.state(jc.DOC).image_maker is None


def test_schema_takes_a_string_image_maker_and_refuses_other_types():
    base = {"name": "post", "label": "Post", "version": 1}
    sch = json.loads(tl.PACKAGED_SCHEMA.read_text())
    assert tl.check_schema({**base, "image_maker": "acme-figure"}, sch, "template", sch) == []
    assert tl.check_schema({**base, "image_maker": 3}, sch, "template", sch) != []


def test_validate_reports_a_template_maker_that_is_no_step_plugin(ws):
    t = tl.resolve("post")
    assert not [e for e in tl.validate(t) if "image_maker" in e]
    errs = tl.validate({**t, "image_maker": "acme-missing"})
    assert any("image_maker 'acme-missing' is not a step plugin" in e for e in errs)
    _register(ws, "acme-figure")
    assert not [e for e in tl.validate({**t, "image_maker": "acme-figure"}) if "image_maker" in e]


LONG = {"plugin": "acme-figure", "params": {"image_style": "sketch", "size": 2}}


def test_schema_takes_the_long_form_and_refuses_bad_ones():
    """0.2.11: {plugin, params} next to the plain name; other keys and a missing plugin are refused by the schema."""
    base = {"name": "post", "label": "Post", "version": 1}
    sch = json.loads(tl.PACKAGED_SCHEMA.read_text())
    assert tl.check_schema({**base, "image_maker": LONG}, sch, "template", sch) == []
    assert tl.check_schema({**base, "image_maker": {"plugin": "acme-figure"}}, sch, "template", sch) == []
    for bad in ({"params": {"image_style": "x"}}, {"plugin": "acme-figure", "params": ["x"]},
                {"plugin": "acme-figure", "style": "x"}):
        assert tl.check_schema({**base, "image_maker": bad}, sch, "template", sch) != [], bad


def test_validate_checks_the_long_form(ws):
    t = tl.resolve("post")
    _register(ws, "acme-figure")
    assert not [e for e in tl.validate({**t, "image_maker": LONG}) if "image_maker" in e]
    errs = tl.validate({**t, "image_maker": {"plugin": "acme-missing", "params": {"image_style": "x"}}})
    assert any("image_maker 'acme-missing' is not a step plugin" in e for e in errs), errs
    for bad, says in (({"plugin": "acme-figure", "params": {"where": "after"}}, "'where' is Make image's own"),
                      ({"plugin": "acme-figure", "params": {"image_style": {"a": 1}}}, "params.image_style must be"),
                      ({"plugin": "acme-figure", "params": "x"}, "params must be a mapping"),
                      ({"plugin": "acme-figure", "params": {"n": "3"}}, "params.n: '3' is ambiguous: it could read back as 3"),
                      ({"plugin": "acme-figure", "params": {"n": "null"}},
                       "params.n: 'null' is ambiguous: it could read back as None"),
                      ({"params": {"image_style": "x"}}, "plugin must be a step plugin's name")):
        errs = tl.validate({**t, "image_maker": bad})
        assert any(says in e for e in errs), (bad, errs)


def test_long_form_keeps_the_dialog_estimate(ws):
    """The app's Make image dialog reads {name, max_calls} as before; the params do not change it."""
    _register(ws, "acme-figure", max_calls=2)
    _snapshot_maker(jc.DOC, LONG)
    assert docstate.state(jc.DOC).image_maker == {"name": "acme-figure", "max_calls": 2}
