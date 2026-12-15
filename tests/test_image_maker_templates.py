"""A template's `image_maker` survives Save document as template and is settable from a template page edit (2026-12-14)."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from dockitchen import workspace
from dockitchen.engine import template_cli as tc
from dockitchen.engine import templates_lib as tl
from dockitchen.engine.cli import main
from dockitchen.engine.config import doc_paths
from test_save_template import drafted, run

PLUGIN = Path(__file__).resolve().parent / "fixtures" / "steps_images" / "maker_step.py"


@pytest.fixture
def maker_ws(template_ws, capsys):
    root = template_ws["root"]
    d = root / "plugins" / "acme-other"
    d.mkdir(parents=True)
    (d / "maker_step.py").write_text(PLUGIN.read_text())
    (d / "plugin.yaml").write_text(yaml.safe_dump({"name": "acme-other", "api_version": 1, "kind": "step",
                                                   "command": ["{python}", "maker_step.py"],
                                                   "files": ["maker_step.py"], "timeout": 60}))
    (root / workspace.FILE).write_text(yaml.safe_dump({"plugins": {"acme-other": str(d / "plugin.yaml")}}))
    workspace._load.cache_clear()
    return template_ws


def _edit(parts):
    t = tl.resolve("post")
    return tc.apply_edit({"action": "save", "template": "post", "base_version": t["version"], "parts": parts,
                          "by": "t", "store": "test"}, git=False, rebuild=False)


def test_save_template_carries_the_image_maker(maker_ws, capsys):
    drafted(maker_ws, capsys, "alpha", "Pipelines that break")
    p = doc_paths("alpha").recipe / "template" / "template.yaml"
    t = yaml.safe_load(p.read_text())
    t["image_maker"] = "acme-other"
    p.write_text(yaml.safe_dump(t, sort_keys=False))
    code, out = run(capsys, "save-template", "alpha", "breakage", "--yes")
    assert code == 0, out
    assert tl.raw_template("breakage")["image_maker"] == "acme-other"


def test_save_template_without_a_maker_leaves_the_key_out(maker_ws, capsys):
    drafted(maker_ws, capsys, "alpha", "Pipelines that break")
    assert run(capsys, "save-template", "alpha", "breakage", "--yes")[0] == 0
    assert "image_maker" not in tl.raw_template("breakage")


def test_page_edit_sets_then_clears_the_image_maker(maker_ws):
    _edit({"image_maker": "acme-other"})
    assert tl.resolve("post")["image_maker"] == "acme-other"
    _edit({"image_maker": ""})
    assert not tl.resolve("post").get("image_maker")
    assert "image_maker" not in tl.raw_template("post")


def test_page_edit_refuses_an_unknown_plugin(maker_ws):
    with pytest.raises(Exception) as e:
        _edit({"image_maker": "acme-missing"})
    assert "image_maker must be a step plugin's name" in str(e.value)
    assert "image_maker" not in tl.raw_template("post")


LONG = {"plugin": "acme-other", "params": {"image_style": "sketch", "size": 2}}


def test_save_template_keeps_the_long_form(maker_ws, capsys):
    drafted(maker_ws, capsys, "alpha", "Pipelines that break")
    p = doc_paths("alpha").recipe / "template" / "template.yaml"
    t = yaml.safe_load(p.read_text())
    t["image_maker"] = LONG
    p.write_text(yaml.safe_dump(t, sort_keys=False))
    code, out = run(capsys, "save-template", "alpha", "breakage", "--yes")
    assert code == 0, out
    assert tl.raw_template("breakage")["image_maker"] == LONG
    assert not [e for e in tl.validate(tl.resolve("breakage")) if "image_maker" in e]


def test_page_edit_takes_the_long_form(maker_ws):
    _edit({"image_maker": LONG})
    assert tl.resolve("post")["image_maker"] == LONG
    assert tl.raw_template("post")["image_maker"] == LONG
    _edit({"image_maker": "acme-other"})
    assert tl.resolve("post")["image_maker"] == "acme-other"


@pytest.mark.parametrize("bad", [{"plugin": "acme-other", "params": {"where": "after"}},
                                 {"plugin": "acme-missing", "params": {"image_style": "x"}},
                                 {"params": {"image_style": "x"}}, ["acme-other"],
                                 {"plugin": "acme-other", "params": {"n": "true"}}])
def test_page_edit_refuses_a_bad_long_form(maker_ws, bad):
    with pytest.raises(Exception) as e:
        _edit({"image_maker": bad})
    assert "image_maker" in str(e.value)
    assert "image_maker" not in tl.raw_template("post")


def test_extends_replaces_the_setting_whole():
    """A child template's image_maker replaces its parent's whole: params never merge (0.2.11)."""
    parent = {"image_maker": {"plugin": "acme-other", "params": {"image_style": "sketch", "size": 2}}}
    assert tl.merge(parent, {"image_maker": "acme-other"})["image_maker"] == "acme-other"
    child = {"image_maker": {"plugin": "acme-other", "params": {"size": 3}}}
    assert tl.merge(parent, child)["image_maker"] == {"plugin": "acme-other", "params": {"size": 3}}
