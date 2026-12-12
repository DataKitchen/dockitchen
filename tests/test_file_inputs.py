"""Step 2.3, Task 9: `type: file` template inputs. The value is a workspace-relative POSIX path; the seed holds the
file's text, so a document never reads the outside file again; line, text and list inputs are unchanged byte for byte."""
from __future__ import annotations

import json

import pytest
import yaml

from dockitchen.engine import templates_lib as tl
from dockitchen.engine.cli import main
from dockitchen.engine.config import doc_paths


def run(capsys, *argv):
    capsys.readouterr()
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out + out.err


def add_spec_template(ws) -> None:
    """A `spec` template whose `source` input is a file in the workspace, used in its brief too."""
    t = ws["docs"] / "templates" / "spec"
    t.mkdir()
    (t / "template.yaml").write_text(yaml.safe_dump({
        "name": "spec", "label": "Spec", "version": 2, "voice": "writers/house",
        "inputs": [{"key": "title", "label": "Title", "required": True},
                   {"key": "source", "label": "Source file", "type": "file", "required": True}],
        "brief": "brief.md"}, sort_keys=False))
    (t / "brief.md").write_text("Write about {title}, from:\n\n{source}\n")


def test_file_input_text_in_seed(template_ws, capsys):
    add_spec_template(template_ws)
    (template_ws["root"] / "notes").mkdir()
    (template_ws["root"] / "notes" / "api.md").write_text("The API has two calls.\n")
    code, out = run(capsys, "new", "doc1", "--template", "spec", "--input", "title=The API",
                    "--input", "source=notes/api.md")
    assert code == 0, out
    seed = doc_paths("doc1").seed.read_text()
    assert seed == ("<!-- template:spec@2 part:brief -->\n"
                    "Write about The API, from:\n\nThe API has two calls.\n\n"
                    "<!-- template:spec@2 part:inputs -->\n## Inputs\n\n"
                    "Source file (notes/api.md):\n\nThe API has two calls.\n")
    inputs = yaml.safe_load((doc_paths("doc1").recipe / "inputs.yaml").read_text())
    assert inputs == {"title": "The API", "source": "notes/api.md"}      # the path, not the text
    assert tl.read_input_file("notes/api.md") == "The API has two calls.\n"


@pytest.mark.parametrize("path", ["../outside.md", "/etc/hosts", "notes", "missing.md", "notes/../../outside.md"])
def test_file_input_outside_workspace_refused(template_ws, capsys, path):
    add_spec_template(template_ws)
    (template_ws["root"] / "notes").mkdir()
    (template_ws["root"].parent / "outside.md").write_text("secret\n")
    t = tl.load("spec")
    with pytest.raises(tl.TemplateError, match=f"source: {path} is not a file in the workspace"):
        tl.check_inputs(t, {"title": "x", "source": path})
    with pytest.raises(tl.TemplateError, match="is not a file in the workspace"):
        tl.read_input_file(path)
    code, out = run(capsys, "new", "doc2", "--template", "spec", "--input", "title=x", "--input", f"source={path}")
    assert code == 2 and "is not a file in the workspace" in out and "secret" not in out
    assert not doc_paths("doc2").root.exists()


def test_file_input_symlink_out_of_the_workspace_refused(template_ws):
    add_spec_template(template_ws)
    (template_ws["root"].parent / "outside.md").write_text("secret\n")
    try:
        (template_ws["root"] / "link.md").symlink_to(template_ws["root"].parent / "outside.md")
    except OSError:     # Windows without the symlink privilege: no such link can be made there, nothing to refuse
        return
    with pytest.raises(tl.TemplateError, match="source: link.md is not a file in the workspace"):
        tl.check_inputs(tl.load("spec"), {"title": "x", "source": "link.md"})


MIXED = {"name": "mixed", "version": 3, "brief": "brief.md", "rules": ["Be short."],
         "inputs": [{"key": "title", "label": "Title", "required": True},
                    {"key": "notes", "label": "Notes", "type": "text"},
                    {"key": "links", "label": "Links", "type": "list"},
                    {"key": "tone", "label": "Tone", "default": "dry"}]}
# assemble_seed's output for MIXED before file inputs existed (dockitchen 1e40251), byte for byte
MIXED_SEED = ("<!-- template:mixed@3 part:brief -->\n# A title\n\nFor a.example, b.example, c.example; tone dry; "
              "{other}.\n\n<!-- template:mixed@3 part:rules -->\n## Rules\n\n- Be short.\n\n"
              "<!-- template:mixed@3 part:inputs -->\n## Inputs\n\nNotes:\n\nline one\nline two\n\nLinks:\n\n"
              "- a.example\n- b.example\n- c.example\n\nTone: dry\n")


def test_other_input_types_seed_byte_identical():
    given = {"title": "  A title ", "notes": "line one\nline two\n", "links": "a.example, b.example\nc.example"}
    inputs = tl.check_inputs(MIXED, given)
    assert inputs == {"title": "A title", "notes": "line one\nline two",
                      "links": ["a.example", "b.example", "c.example"], "tone": "dry"}
    brief = "# {title}\n\nFor {links}; tone {tone}; {other}.\n"
    seed = tl.assemble_seed(MIXED, inputs, files={"brief.md": brief})
    assert seed.encode() == MIXED_SEED.encode()
    assert tl.fill(brief, inputs) == tl.fill(brief, inputs, MIXED)


def test_packaged_schema_takes_a_file_input():
    sch = json.loads(tl.PACKAGED_SCHEMA.read_text())
    ok = {"name": "spec", "label": "Spec", "version": 1,
          "inputs": [{"key": "source", "label": "Source", "type": "file"}]}
    assert tl.check_schema(ok, sch) == []
    bad = {**ok, "inputs": [{"key": "source", "label": "Source", "type": "folder"}]}
    assert tl.check_schema(bad, sch)


def test_non_utf8_file_input_refused_in_one_sentence(template_ws, capsys):
    add_spec_template(template_ws)
    (template_ws["root"] / "blob.bin").write_bytes(b"\xff\xfe\x00 not text")
    with pytest.raises(tl.TemplateError, match=r"^source: blob.bin is not UTF-8 text$"):
        tl.check_inputs(tl.load("spec"), {"title": "x", "source": "blob.bin"})
    with pytest.raises(tl.TemplateError, match=r"^blob.bin is not UTF-8 text$"):
        tl.read_input_file("blob.bin")
    code, out = run(capsys, "new", "doc3", "--template", "spec", "--input", "title=x", "--input", "source=blob.bin")
    assert code == 2 and "source: blob.bin is not UTF-8 text" in out and "Traceback" not in out


def test_unreadable_file_input_refused_in_one_sentence(template_ws, monkeypatch, capsys):
    add_spec_template(template_ws)
    (template_ws["root"] / "locked.md").write_text("text\n")
    real = tl.Path.read_bytes

    def deny(self):
        if self.name == "locked.md":
            raise PermissionError(13, "Permission denied")
        return real(self)
    monkeypatch.setattr(tl.Path, "read_bytes", deny)
    with pytest.raises(tl.TemplateError, match=r"^source: locked.md can't be read \(PermissionError\)$"):
        tl.check_inputs(tl.load("spec"), {"title": "x", "source": "locked.md"})
    code, out = run(capsys, "new", "doc4", "--template", "spec", "--input", "title=x", "--input", "source=locked.md")
    assert code == 2 and "can't be read (PermissionError)" in out and "Traceback" not in out


def test_large_file_input_refused(template_ws, capsys):
    add_spec_template(template_ws)
    (template_ws["root"] / "big.md").write_text("x" * (tl.MAX_INPUT_FILE_BYTES + 1))
    (template_ws["root"] / "ok.md").write_text("x" * tl.MAX_INPUT_FILE_BYTES)
    assert tl.MAX_INPUT_FILE_BYTES == 1_000_000
    msg = f"source: big.md is {tl.MAX_INPUT_FILE_BYTES + 1} bytes; a file input holds at most 1000000"
    with pytest.raises(tl.TemplateError, match=f"^{msg}$"):
        tl.check_inputs(tl.load("spec"), {"title": "x", "source": "big.md"})
    assert tl.check_inputs(tl.load("spec"), {"title": "x", "source": "ok.md"})["source"] == "ok.md"
    code, out = run(capsys, "new", "doc5", "--template", "spec", "--input", "title=x", "--input", "source=big.md")
    assert code == 2 and msg in out


def test_crlf_file_input_reads_as_lf(template_ws):
    (template_ws["root"] / "win.md").write_bytes("café — one\r\ntwo\r\n".encode())
    assert tl.read_input_file("win.md") == "café — one\ntwo\n"
