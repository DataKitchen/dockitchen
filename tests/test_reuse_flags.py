"""Step 2.5, Task 13: `again --inputs-file`, `save-template --inputs-file` and `template rule add --rule-file` give the
same bytes as the flags they replace (--input, --input, the positional rule). Tmp workspaces only (conftest
`template_ws`); the fake backend."""
from __future__ import annotations

import json
import subprocess

import pytest
import yaml

from dockitchen.engine.cli import main
from dockitchen.engine.steps import list_steps

TEXT = "<text># Pipelines that break\n\n## Why it breaks\n\nBecause.\n\n## FAQ\n\nQuestions.</text>"
TRICKY = "Never say \"always\"; $(not run) 'quoted' — and a\nsecond line"


def run(capsys, *argv):
    capsys.readouterr()
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out + out.err


def git(ws, *argv) -> str:
    return subprocess.run(["git", *argv], cwd=ws["root"], capture_output=True, text=True, check=True).stdout


def drafted(ws, capsys, doc: str) -> None:
    ws["responses"].write_text(json.dumps([TEXT]))
    assert run(capsys, "new", doc, "--template", "post", "--input", "title=Pipelines that break",
               "--input", "audience=data engineers")[0] == 0
    assert run(capsys, "add", doc, "draft", "--scope", "document", "--body", "Draft it.")[0] == 0
    code, out = run(capsys, "run", doc, list_steps(doc)[-1].id, "--no-review", "--no-meta")
    assert code == 0, out


def recipe(ws, doc: str) -> dict:
    d = ws["docs"] / doc
    return {p.name: p.read_bytes() for p in [d / "recipe" / "inputs.yaml", d / "recipe" / "seed.md"] if p.exists()} | \
        {"seed": (d / "steps" / "seed.md").read_bytes() if (d / "steps" / "seed.md").exists() else b""}


def test_again_inputs_file_equals_input_flags(template_ws, capsys, tmp_path):
    drafted(template_ws, capsys, "alpha")
    flags = ["--input", "title=A new title", "--input", f"audience={TRICKY}"]
    assert run(capsys, "again", "alpha", "by-flags", *flags)[0] == 0
    f = tmp_path / "in.yaml"
    f.write_text(yaml.safe_dump({"title": "A new title", "audience": TRICKY}, allow_unicode=True))
    code, out = run(capsys, "again", "alpha", "by-file", "--inputs-file", str(f))
    assert code == 0, out
    a, b = recipe(template_ws, "by-flags"), recipe(template_ws, "by-file")
    assert a and a == b
    assert yaml.safe_load(a["inputs.yaml"])["audience"] == TRICKY


def test_again_inputs_file_keeps_title_rule_and_flag_wins(template_ws, capsys, tmp_path):
    drafted(template_ws, capsys, "alpha")
    f = tmp_path / "in.yaml"
    f.write_text(yaml.safe_dump({"audience": "ops"}))
    code, out = run(capsys, "again", "alpha", "fails", "--inputs-file", str(f))     # title not copied, none given
    assert code == 2 and "title" in out
    f.write_text(yaml.safe_dump({"title": "From file", "audience": "ops"}))
    assert run(capsys, "again", "alpha", "both", "--inputs-file", str(f), "--input", "audience=flag")[0] == 0
    got = yaml.safe_load((template_ws["docs"] / "both" / "recipe" / "inputs.yaml").read_text())
    assert got == {"title": "From file", "audience": "flag"}


def test_inputs_file_must_be_a_text_map(template_ws, capsys, tmp_path):
    drafted(template_ws, capsys, "alpha")
    f = tmp_path / "in.yaml"
    f.write_text("- not\n- a map\n")
    code, out = run(capsys, "again", "alpha", "x", "--inputs-file", str(f))
    assert code == 2 and "must be a YAML map" in out
    code, out = run(capsys, "again", "alpha", "x", "--inputs-file", str(tmp_path / "missing.yaml"))
    assert code == 2 and "cannot read" in out


def test_save_template_inputs_file_equals_input_flags(template_ws, capsys, tmp_path):
    drafted(template_ws, capsys, "alpha")
    pairs = {"topic": "Pipelines that break", "reader": "data engineers"}
    flags = [x for k, v in pairs.items() for x in ("--input", f"{k}={v}")]
    code, plan_flags = run(capsys, "save-template", "alpha", "by-flags", *flags, "--yes")
    assert code == 0, plan_flags
    f = tmp_path / "in.yaml"
    f.write_text(yaml.safe_dump(pairs, sort_keys=False))
    code, plan_file = run(capsys, "save-template", "alpha", "by-file", "--inputs-file", str(f), "--yes")
    assert code == 0, plan_file
    root = template_ws["docs"] / "templates"
    for name in ("template.yaml", "brief.md", "shape.md"):
        a = (root / "by-flags" / name).read_text().replace("by-flags", "NAME").replace("By flags", "LABEL")
        b = (root / "by-file" / name).read_text().replace("by-file", "NAME").replace("By file", "LABEL")
        assert a == b, name
    assert "{topic}" in (root / "by-file" / "brief.md").read_text()


def test_save_template_inputs_file_text_not_in_seed(template_ws, capsys, tmp_path):
    drafted(template_ws, capsys, "alpha")
    f = tmp_path / "in.yaml"
    f.write_text(yaml.safe_dump({"topic": "Nothing like this"}))
    code, out = run(capsys, "save-template", "alpha", "nope", "--inputs-file", str(f), "--yes")
    assert code == 2 and "not found" in out
    assert not (template_ws["docs"] / "templates" / "nope").exists()


def test_rule_file_equals_positional(template_ws, capsys, tmp_path):
    rule = "Never promise a date"
    code, out = run(capsys, "template", "rule", "add", "post", rule, "--by", "pat", "--no-git", "--no-rebuild")
    assert code == 0, out
    flags_yaml = (template_ws["docs"] / "templates" / "post" / "template.yaml").read_bytes()
    git(template_ws, "checkout", "--", ".")
    f = tmp_path / "rule.md"
    f.write_text(rule + "\n")
    code, out = run(capsys, "template", "rule", "add", "post", "--rule-file", str(f), "--by", "pat", "--no-git",
                    "--no-rebuild")
    assert code == 0, out
    assert (template_ws["docs"] / "templates" / "post" / "template.yaml").read_bytes() == flags_yaml
    assert rule in yaml.safe_load(flags_yaml)["rules"]


@pytest.mark.parametrize("argv", [["Rule", "--rule-file", "x"], []])
def test_rule_needs_exactly_one_source(template_ws, capsys, tmp_path, argv):
    (tmp_path / "x").write_text("a rule")
    argv = [str(tmp_path / "x") if a == "x" else a for a in argv]
    code, out = run(capsys, "template", "rule", "add", "post", *argv, "--no-git", "--no-rebuild")
    assert code == 2 and "not both and not neither" in out


def test_rule_file_empty_or_missing(template_ws, capsys, tmp_path):
    f = tmp_path / "r.md"
    f.write_text("\n")
    code, out = run(capsys, "template", "rule", "add", "post", "--rule-file", str(f), "--no-git")
    assert code == 2 and "empty" in out
    code, out = run(capsys, "template", "rule", "add", "post", "--rule-file", str(tmp_path / "no"), "--no-git")
    assert code == 2 and "cannot read" in out


def test_inputs_file_reads_like_the_flags(template_ws, capsys, tmp_path):
    drafted(template_ws, capsys, "alpha")
    f = tmp_path / "in.yaml"
    f.write_text("' title ': A new title\naudience:\n")                    # a padded key; an empty value
    assert run(capsys, "again", "alpha", "by-file", "--inputs-file", str(f))[0] == 0
    assert run(capsys, "again", "alpha", "by-flags", "--input", " title =A new title", "--input", "audience=")[0] == 0
    a, b = recipe(template_ws, "by-flags"), recipe(template_ws, "by-file")
    assert a and a == b
    assert yaml.safe_load(a["inputs.yaml"]) == {"title": "A new title", "audience": ""}


def test_inputs_file_key_with_equals_is_refused(template_ws, capsys, tmp_path):
    drafted(template_ws, capsys, "alpha")
    f = tmp_path / "in.yaml"
    f.write_text(yaml.safe_dump({"a=b": "Because."}))
    for argv in (["save-template", "alpha", "nope", "--inputs-file", str(f), "--yes"],
                 ["again", "alpha", "nope", "--inputs-file", str(f)]):
        code, out = run(capsys, *argv)
        assert code == 2 and "holds '='" in out, out
    assert not (template_ws["docs"] / "templates" / "nope").exists()
