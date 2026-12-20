"""`dockitchen set-inputs` (Task 48c): the seed is rebuilt from the document's template snapshot, so putting back the
inputs a document was made with gives `new`'s seed byte for byte, also for a template whose seed pulls in more of its
files (an include, the shape's guidance, rules) and a `type: file` input."""
from __future__ import annotations

import json

import yaml

import json_cases as jc


def _js(f, *argv) -> dict:
    code, out, err = jc.run_json([*argv, "--json"], f.env, f.root)
    assert code == 0, (argv, out, err)
    return json.loads(out)


def test_restore_is_byte_identical_with_template_files(tmp_path):
    f = jc.build(tmp_path)
    t = f.root / "org" / "templates" / "longread"
    t.mkdir()
    (t / "template.yaml").write_text(yaml.safe_dump({
        "name": "longread", "label": "Long read", "version": 1, "voice": "writers/house",
        "inputs": [{"key": "title", "label": "Working title", "required": True},
                   {"key": "brief", "label": "Notes", "type": "text"},
                   {"key": "source", "label": "Source", "type": "file"}],
        "brief": "brief.md", "include": ["house-style.md"],
        "rules": ["Name the reader.", "No hype."],
        "shape": {"guidance": "shape.md"}}, sort_keys=False))
    (t / "brief.md").write_text("# {title}\n\nNotes:\n\n{brief}\n")
    (t / "house-style.md").write_text("## House style\n\nShort sentences. Ünïcode — kept.\n")
    (t / "shape.md").write_text("## Shape\n\nIntro, three sections, FAQ.\n")
    (f.root / "source.md").write_text("A source line.\r\nAnother.\n")
    given = {"title": "Green dashboard", "brief": "Tests passed.\n\nThe numbers were wrong.", "source": "source.md"}
    inputs = tmp_path / "in.yaml"
    inputs.write_text(yaml.safe_dump(given, allow_unicode=True))
    _js(f, "new", "lr", "--template", "longread", "--inputs-file", str(inputs))
    seed = f.docs / "lr" / "recipe" / "seed.md"
    original = seed.read_bytes()
    assert b"House style" in original and b"Intro, three sections" in original and b"No hype." in original

    same = _js(f, "set-inputs", "lr", "--inputs-file", str(inputs))
    assert same["seed_changed"] is False and seed.read_bytes() == original

    edit = tmp_path / "edit.yaml"
    edit.write_text(yaml.safe_dump({"brief": "Finance found it first."}))
    out = _js(f, "set-inputs", "lr", "--inputs-file", str(edit))
    assert out["seed_changed"] is True and b"Finance found it first." in seed.read_bytes()
    assert yaml.safe_load((f.docs / "lr" / "recipe" / "inputs.yaml").read_text())["title"] == "Green dashboard"

    back = _js(f, "set-inputs", "lr", "--inputs-file", str(inputs))
    assert back["seed_changed"] is True and seed.read_bytes() == original


def test_refuses_a_document_without_template_inputs(tmp_path):
    f = jc.build(tmp_path)
    seed = f.docs / jc.DOC / "recipe" / "seed.md"
    seed.write_text("A hand-written brief.\n")
    inputs = tmp_path / "in.yaml"
    inputs.write_text("title: x\n")
    code, out, err = jc.run_json(["set-inputs", jc.DOC, "--inputs-file", str(inputs), "--json"], f.env, f.root)
    assert code == 2 and "cannot be rebuilt" in json.loads(out)["error"]
