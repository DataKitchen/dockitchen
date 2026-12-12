"""The template schema ships in the package; a workspace's own templates/schema.json still wins."""
import json

import pytest
import yaml

from dockitchen.engine import templates_lib as tl

PACKAGED = tl.PACKAGED_SCHEMA
ACME = {"name": "acme", "label": "Acme", "version": 1, "voice": "writers/acme-writer",
        "inputs": [{"key": "title", "label": "Title", "required": True}], "brief": "brief.md"}


def _workspace(tmp_workspace, template: dict, schema: dict | None = None):
    root = tmp_workspace()
    (root / "templates" / "acme").mkdir(parents=True)
    (root / "templates" / "acme" / "template.yaml").write_text(yaml.safe_dump(template, sort_keys=False))
    (root / "templates" / "acme" / "brief.md").write_text("# {title}\n")
    if schema is not None:
        (root / "templates" / "schema.json").write_text(json.dumps(schema))
    return root


def test_schema_falls_back_to_packaged(tmp_workspace):
    _workspace(tmp_workspace, ACME)
    assert tl.raw_template("acme")["name"] == "acme"
    assert tl.schema() == json.loads(PACKAGED.read_text())


def test_workspace_schema_wins(tmp_workspace):
    tpl = {**ACME, "kind": {"site": "main", "type": "blog"}}
    _workspace(tmp_workspace, tpl)
    assert tl.raw_template("acme")["kind"]["type"] == "blog"           # the packaged schema takes it
    strict = json.loads(PACKAGED.read_text())
    strict["properties"]["kind"]["properties"]["type"] = {"enum": ["essay"]}
    _workspace(tmp_workspace, tpl, strict)
    with pytest.raises(tl.TemplateError, match="one of essay"):
        tl.raw_template("acme")
    assert tl.schema() == strict != json.loads(PACKAGED.read_text())


def test_packaged_schema_is_neutral():
    text = PACKAGED.read_text().lower()
    assert "pharma" not in text and "chris" not in text and "org/datakitchen" not in text
    sch = json.loads(text)
    assert sch["properties"]["kind"]["properties"]["site"] == {"type": "string"}
    assert sch["properties"]["steps"]["items"]["properties"]["pick"]["enum"] == ["human", "judge"]


def test_plugin_step_and_any_venv_name():
    sch = json.loads(PACKAGED.read_text())
    step = sch["properties"]["steps"]["items"]
    ok = {"id": "count", "label": "Count", "action": "plugin", "plugin": "word-count", "secrets": ["X_TOKEN"],
          "params": {"n": 1}}
    assert tl.check_schema(ok, step, "step", sch) == []
    assert tl.check_schema({"id": "img", "label": "Images", "action": "python", "run": "plugins/x.py",
                            "venv": "any-name"}, step, "step", sch) == []
