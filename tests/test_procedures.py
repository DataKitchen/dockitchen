"""Step 2.1 Task 14: the pages and the Library hook name the workspace's procedure files (`procedures:` in
dockitchen.workspace.yaml) instead of one workspace's paths.

The canvas's request texts ("... Follow <canvas procedure> "Loop from here".") and the hook's "See <library
procedure>." come from the workspace; with no `procedures:` key they name no file."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import dockitchen
from dockitchen.workspace import FILE

SRC = Path(dockitchen.__file__).resolve().parent
PAGES = ("flow_canvas.html", "library.html", "template_viewer.html")
PROCS = {"canvas": "rules/canvas.md", "library": "rules/library.md"}


@pytest.mark.parametrize("page", PAGES)
def test_pages_name_no_workspace_folder(page):
    text = (SRC / page).read_text()
    assert "writer/" not in text and "writer.py" not in text and "flow_canvas.py" not in text


def test_canvas_request_texts_come_from_procedures():
    """Every "Follow ..." the canvas sends is built by one helper from D.procedures.canvas."""
    text = (SRC / "flow_canvas.html").read_text()
    assert "flow-canvas.md" not in text
    calls = re.findall(r"follow\('([^']+)'\)", text)
    assert set(calls) == {"Delete from here", "Loop from here", "Branch from here", "Pick this version", "Publish",
                          "Review this draft"}
    helper = re.search(r"const follow = .*", text).group(0)
    assert "D.procedures" in helper and ".canvas" in helper


def _doc(root: Path, name="d"):
    d = root / "docs" / name
    (d / "recipe" / "steps").mkdir(parents=True)
    (d / "recipe" / "code").mkdir(parents=True)
    (d / "recipe" / "seed.md").write_text("# Seed\n")
    return name


def test_pages_take_procedures(tmp_workspace):
    """flow_canvas.build and library.build put the workspace's procedures in data.json, as paths relative to the
    workspace root (what a session there can open); without the key they put an empty map."""
    from dockitchen import flow_canvas, library
    root = tmp_workspace(docs="docs", state="st", procedures=PROCS)
    (root / "st").mkdir()
    (root / "st" / "flow_canvases.json").write_text("{}")
    doc = _doc(root)
    assert flow_canvas.build(doc)["procedures"] == PROCS
    assert library.build()["procedures"] == PROCS
    assert json.loads((root / "st" / "library" / "data.json").read_text())["procedures"] == PROCS

    root = tmp_workspace(docs="docs", state="st")
    (root / "st").mkdir()
    (root / "st" / "flow_canvases.json").write_text("{}")
    doc = _doc(root)
    assert flow_canvas.build(doc)["procedures"] == {}
    assert library.build()["procedures"] == {}


def _run(args, cwd, stdin=""):
    env = {k: v for k, v in os.environ.items() if k not in ("DOCKITCHEN_WORKSPACE", "WRITER_DOCS")}
    return subprocess.run([sys.executable, "-m", "dockitchen", *args], cwd=cwd, env=env, input=stdin,
                          capture_output=True, text=True)


def _library_ready(root: Path, **keys) -> Path:
    root.mkdir(parents=True)
    (root / FILE).write_text(yaml.safe_dump({"docs": "writing", "state": "st", **keys}))
    (root / "writing").mkdir()
    (root / "st").mkdir()
    (root / "st" / "flow_canvases.json").write_text("{}")
    (root / "st" / "library.json").write_text(json.dumps({"url": "https://example.invalid/lib"}))
    return root


def test_hook_names_the_library_procedure(tmp_path):
    """Carry T12-c2: the hook's republish message points at the workspace's library procedure, or at none."""
    event = json.dumps({"session_id": "s1"})
    r = _run(["hook", "library"], _library_ready(tmp_path / "a", procedures=PROCS), stdin=event)
    msg = json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
    assert msg.endswith("See rules/library.md.") and "writer/" not in msg
    r = _run(["hook", "library"], _library_ready(tmp_path / "b"), stdin=event)
    msg = json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "See " not in msg and "writer/" not in msg and msg.endswith("`dockitchen library --published`.")


def test_procedure_is_relative_or_none(tmp_workspace, tmp_path):
    """What messages name: the procedure relative to the workspace root, an outside one as is, none without the key."""
    from dockitchen.workspace import procedure
    outside = tmp_path / "elsewhere" / "geo.md"
    tmp_workspace(procedures={**PROCS, "geo": str(outside)})
    assert (procedure("canvas"), procedure("geo"), procedure("nope")) == ("rules/canvas.md", str(outside), None)
    tmp_workspace()
    assert procedure("library") is None


def test_check_shape_names_the_geo_procedure(tmp_workspace, capsys, monkeypatch):
    """check-shape's suggested GEO command uses `procedures.geo`, and with none it names no file."""
    from types import SimpleNamespace

    from dockitchen.engine import store, template_cli
    from dockitchen.engine.document import Document
    monkeypatch.setattr(store, "latest_document", lambda doc, step: Document([]))
    monkeypatch.setattr(template_cli, "shape_for_doc", lambda doc: (["faq"], []))
    monkeypatch.setattr(template_cli.tl, "shape_problems", lambda text, req, checks: ["no FAQ"])
    for keys, want in (({"procedures": {"geo": "rules/geo.md"}}, "--body-file rules/geo.md"),
                       ({}, "--body-file <the GEO step's instruction>")):
        tmp_workspace(docs="docs", **keys)
        template_cli.cmd_check_shape(SimpleNamespace(doc="d", step="s001"))
        out = capsys.readouterr().out
        assert want in out and "writer/" not in out, out
