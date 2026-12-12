"""Step 2.3, Task 7: `dockitchen test`: template test cases made from finished documents, checked with no model.
Tmp workspaces only (conftest `template_ws`); the model is the fake backend, and checking a case makes no call."""
from __future__ import annotations

import json

import pytest
import yaml

from dockitchen.engine import template_tests as tt
from dockitchen.engine import templates_lib as tl
from dockitchen.engine.cli import main
from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import Step, new_step_path, save_step, set_current

DRAFT = "# A title\n\n## Intro\n\nSome words.\n\n## FAQ\n\nA question.\n"


def run(capsys, *argv):
    capsys.readouterr()
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out + out.err


def drafted(ws, capsys, doc: str, text: str = DRAFT, template: str = "post", title: str = "A title") -> None:
    """`doc` made from `template`, with one draft step s001 run on the fake backend (main is s001)."""
    inputs = ["--input", f"title={title}", "--input", "audience=engineers"] if template == "post" \
        else ["--input", "sources=some notes"]
    code, out = run(capsys, "new", doc, "--template", template, *inputs)
    assert code == 0, out
    save_step(Step(id="s001", after="seed", action="draft", persona="writers/house", body="Draft it for engineers.\n",
                   path=new_step_path(doc, "s001", "draft")))
    set_current(doc, "s001")      # as `dockitchen add` does: main moves to the new step
    ws["responses"].write_text(json.dumps([f"<text>{text}</text>"]))
    code, out = run(capsys, "run", doc, "s001", "--no-review", "--no-steps")
    assert code == 0, out
    ws["responses"].write_text("[]")      # from here on a model call would fail


def edit_template(ws, name: str = "post", **change) -> None:
    f = ws["docs"] / "templates" / name / "template.yaml"
    data = yaml.safe_load(f.read_text())
    for k, fn in change.items():
        data[k] = fn(data.get(k))
    f.write_text(yaml.safe_dump(data, sort_keys=False))


def case_dir(ws, template: str, case: str):
    return ws["docs"] / "templates" / template / "tests" / case


def test_add_case_from_a_document(template_ws, capsys):
    drafted(template_ws, capsys, "alpha")
    code, out = run(capsys, "test", "post", "--add", "alpha")
    assert code == 0, out
    assert "docs/templates/post/tests/alpha" in out
    d = case_dir(template_ws, "post", "alpha")
    assert {p.name for p in d.iterdir()} == {"case.yaml", "inputs.yaml", "approved.md"}
    assert (d / "inputs.yaml").read_bytes() == (doc_paths("alpha").recipe / "inputs.yaml").read_bytes()
    approved = (d / "approved.md").read_text()
    assert "<!--" not in approved and "## FAQ" in approved and "Some words." in approved
    case = yaml.safe_load((d / "case.yaml").read_text())
    assert case["from"] == "alpha" and case["step"] == "s001" and case["template_version"] == 1
    assert case["draft_note"] == "Draft it for engineers."
    assert case["checks"] == {"voice": "none"} and case["added"]
    assert tt.cases("post") == [d]
    code, out = run(capsys, "test", "post", "--add", "alpha")      # it exists: --replace to make it again
    assert code == 2 and "--replace" in out
    (doc_paths("alpha").root / "sources").mkdir()
    (doc_paths("alpha").root / "sources" / "notes.md").write_text("a source\n")
    assert tt.add_case("post", "alpha", replace=True) == d
    assert (d / "sources" / "notes.md").read_text() == "a source\n"


def test_add_case_refuses_another_templates_document(template_ws, capsys):
    drafted(template_ws, capsys, "jots", template="notes")
    with pytest.raises(tt.CaseError, match="jots is made from notes, not post"):
        tt.add_case("post", "jots")
    code, out = run(capsys, "test", "post", "--add", "jots")
    assert code == 2 and "notes" in out
    assert not (template_ws["docs"] / "templates" / "post" / "tests").exists()
    code, out = run(capsys, "new", "bare", "--template", "post", "--input", "title=Bare")
    with pytest.raises(tt.CaseError, match="no run on main"):
        tt.add_case("post", "bare")


def test_add_case_refuses_a_shape_failure(template_ws, capsys):
    drafted(template_ws, capsys, "nofaq", text="# A title\n\n## Intro\n\nSome words.\n")
    code, out = run(capsys, "test", "post", "--add", "nofaq")
    assert code == 2 and "missing section: ## Faq" in out
    assert not case_dir(template_ws, "post", "nofaq").exists()


def test_from_examples_adds_each_example(template_ws, capsys):
    drafted(template_ws, capsys, "alpha")
    drafted(template_ws, capsys, "beta")
    edit_template(template_ws, examples=lambda _: ["alpha", "beta"])
    code, out = run(capsys, "test", "post", "--from-examples")
    assert code == 0, out
    assert "docs/templates/post/tests/alpha" in out and "docs/templates/post/tests/beta" in out
    assert [p.name for p in tt.cases("post")] == ["alpha", "beta"]
    code, out = run(capsys, "test", "post", "notes", "--from-examples")     # exactly one template
    assert code == 2
    code, out = run(capsys, "test", "notes", "--from-examples")
    assert code == 2 and "no examples" in out


def test_unchanged_template_passes(template_ws, capsys):
    drafted(template_ws, capsys, "alpha")
    assert run(capsys, "test", "post", "--add", "alpha")[0] == 0
    code, out = run(capsys, "test", "post")
    assert code == 0, out
    assert "post/alpha: ok" in out and "1 cases, 0 failed" in out
    res = tt.check_case("post", case_dir(template_ws, "post", "alpha"))
    assert res == tt.CaseResult(template="post", case="alpha", ok=True, problems=[], notes=[])
    code, out = run(capsys, "test", "--all")
    assert code == 0 and "post/alpha: ok" in out and "notes: no test cases" in out


def test_new_required_section_fails(template_ws, capsys):
    drafted(template_ws, capsys, "alpha")
    assert run(capsys, "test", "post", "--add", "alpha")[0] == 0
    edit_template(template_ws, version=lambda v: v + 1,
                  shape=lambda s: {**s, "required": s["required"] + ["section:pricing"]})
    code, out = run(capsys, "test", "post")
    assert code == 1, out
    assert "post/alpha: FAIL" in out
    assert "  approved output: missing section: ## Pricing" in out
    assert "approved with v1, template now v2" in out
    assert "1 cases, 1 failed" in out


@pytest.mark.parametrize("change, said", [
    (lambda i: i + [{"key": "tone", "label": "Tone", "required": True}], "tone (Tone) is required"),
    (lambda i: [{**x, "key": "reader"} if x["key"] == "audience" else x for x in i], "unknown inputs: audience"),
    (lambda i: [{**x, "ends_with": "?"} if x["key"] == "title" else x for x in i], "title must end with '?'"),
])
def test_new_required_input_fails_with_one_sentence(template_ws, capsys, change, said):
    drafted(template_ws, capsys, "alpha")
    assert run(capsys, "test", "post", "--add", "alpha")[0] == 0
    edit_template(template_ws, inputs=change)
    code, out = run(capsys, "test", "post")
    assert code == 1, out
    assert "Traceback" not in out
    problem = next(ln.strip() for ln in out.splitlines() if ln.strip().startswith("inputs no longer fit"))
    assert problem.startswith("inputs no longer fit post: ") and said in problem
    assert "\n" not in problem


def test_voice_regression_fails_old_failure_is_a_note(template_ws, capsys):
    check = template_ws["docs"] / "personas" / "writers" / "house" / "check.py"
    check.write_text("import sys\nsys.exit(1 if 'FORBIDDEN' in open(sys.argv[1]).read() else 0)\n")
    drafted(template_ws, capsys, "alpha")
    drafted(template_ws, capsys, "beta", text=DRAFT + "\nFORBIDDEN words.\n")
    assert run(capsys, "test", "post", "--add", "alpha", "beta")[0] == 0
    assert yaml.safe_load((case_dir(template_ws, "post", "alpha") / "case.yaml").read_text())["checks"] == {"voice": "pass"}
    assert yaml.safe_load((case_dir(template_ws, "post", "beta") / "case.yaml").read_text())["checks"] == {"voice": "fail"}
    assert run(capsys, "test", "post")[1].count(": ok") == 2      # beta's old failure is a note, not a fail
    check.write_text("import sys\nsys.exit(1 if 'Some words' in open(sys.argv[1]).read() else 0)\n")
    code, out = run(capsys, "test", "post")
    assert code == 1, out
    assert "post/alpha: FAIL" in out and "voice check now fails (writers/house)" in out
    assert "post/beta: ok" in out and "voice check failed when approved (not counted)" in out
    assert "2 cases, 1 failed" in out


def test_report_appends_markdown(template_ws, capsys, tmp_path):
    drafted(template_ws, capsys, "alpha")
    drafted(template_ws, capsys, "beta")
    assert run(capsys, "test", "post", "--add", "alpha", "beta")[0] == 0
    (case_dir(template_ws, "post", "beta") / "approved.md").write_text("# A title\n\nNo sections | here.\n")
    report = tmp_path / "summary.md"
    report.write_text("earlier step\n")
    code, out = run(capsys, "test", "--all", "--report", report)
    assert code == 1, out
    text = report.read_text()
    assert text.startswith("earlier step\n")
    assert "## DocKitchen template tests" in text
    assert "| template | case | result | problems |" in text
    assert "| post | alpha | ok |  |" in text
    assert "| post | beta | FAIL | approved output: missing section: ## Faq |" in text
    assert "2 cases, 1 failed" in text


def test_json_output(template_ws, capsys):
    drafted(template_ws, capsys, "alpha")
    assert run(capsys, "test", "post", "--add", "alpha")[0] == 0
    code, out = run(capsys, "test", "post", "--json")
    assert code == 0
    data = json.loads(out)
    assert data == {"cases": [{"template": "post", "case": "alpha", "ok": True, "problems": [], "notes": []}],
                    "failed": 0}
    code, out = run(capsys, "test", "post", "--case", "alpha", "--json")
    assert code == 0 and len(json.loads(out)["cases"]) == 1
    code, out = run(capsys, "test", "post", "--case", "nosuch")
    assert code == 2 and "nosuch" in out


def test_no_cases_is_a_note(template_ws, capsys):
    code, out = run(capsys, "test", "notes")
    assert code == 0, out
    assert "notes: no test cases (dockitchen test notes --add <doc>)" in out
    assert "0 cases, 0 failed" in out
    code, out = run(capsys, "test")
    assert code == 2 and "--all" in out
    code, out = run(capsys, "test", "nosuch")
    assert code == 2 and "nosuch" in out


def test_tests_folder_changes_no_snapshot(template_ws, capsys):
    drafted(template_ws, capsys, "before")
    assert run(capsys, "test", "post", "--add", "before")[0] == 0
    (case_dir(template_ws, "post", "before") / "approved.md").write_text("changed by hand\n")
    drafted(template_ws, capsys, "after")

    def snapshot(doc):
        d = doc_paths(doc).recipe / "template"
        out = {p.relative_to(d).as_posix(): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}
        src = yaml.safe_load(out.pop("source.yaml"))
        src.pop("adopted_at")
        return out, src
    assert snapshot("before") == snapshot("after")
    assert not any("tests" in k for k in snapshot("after")[0])
    from dockitchen.engine import store
    assert (store.latest_run("before", "s001") / "inputs.yaml").read_bytes() == \
        (store.latest_run("after", "s001") / "inputs.yaml").read_bytes()
    assert "post" in tl.list_templates() and tl.load("post")      # the template still loads and lists as before
