"""Step 2.3, Task 7: `dockitchen test`: template test cases made from finished documents, checked with no model.
Tmp workspaces only (conftest `template_ws`); the model is the fake backend, and checking a case makes no call."""
from __future__ import annotations

import json
import sys
import time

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


# -- fix round 1 (task-7-review.md) ------------------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform == "win32", reason="making a symlink on Windows needs developer mode or admin rights")
def test_add_refuses_symlinks_in_sources(template_ws, capsys, tmp_path):
    drafted(template_ws, capsys, "alpha")
    drafted(template_ws, capsys, "beta")
    secret = tmp_path / "outside.txt"
    secret.write_text("not for the repo\n")
    src = doc_paths("alpha").root / "sources"
    (src / "deep").mkdir(parents=True)
    (src / "notes.md").write_text("a source\n")
    (src / "deep" / "out").symlink_to(secret)
    (src / "dangling").symlink_to(tmp_path / "nothing-here")
    code, out = run(capsys, "test", "post", "--add", "alpha", "beta")
    assert code == 2, out
    assert "Traceback" not in out
    line = next(ln for ln in out.splitlines() if ln.startswith("error: alpha/sources holds symlinks"))
    assert "sources/dangling" in line and "sources/deep/out" in line
    assert not case_dir(template_ws, "post", "alpha").exists()
    assert case_dir(template_ws, "post", "beta").is_dir()          # the next document is still added
    assert [p.name for p in (template_ws["docs"] / "templates" / "post" / "tests").iterdir()] == ["beta"]
    assert "not for the repo" not in "".join(p.read_text() for p in case_dir(template_ws, "post", "beta").rglob("*")
                                             if p.is_file())


def test_voice_check_timeout_is_a_failed_check(template_ws, capsys, monkeypatch):
    from dockitchen.engine import personas
    check = template_ws["docs"] / "personas" / "writers" / "house" / "check.py"
    check.write_text("import sys\nsys.exit(0)\n")
    drafted(template_ws, capsys, "alpha")
    drafted(template_ws, capsys, "beta")
    assert run(capsys, "test", "post", "--add", "alpha", "beta")[0] == 0
    check.write_text("import sys, time\nif 'alpha' in sys.argv[1] or True:\n    time.sleep(60)\n")
    monkeypatch.setattr(personas, "CHECK_TIMEOUT", 1)
    ok, report = personas.run_check(personas.load_persona("writers/house"), "text")
    assert (ok, report) == (False, "check.py timed out after 1 s")
    start = time.monotonic()
    code, out = run(capsys, "test", "post")
    assert time.monotonic() - start < 30
    assert code == 1 and "Traceback" not in out
    assert out.count("approved output: the voice check timed out (writers/house, 1 s)") == 2      # both cases ran
    assert "2 cases, 2 failed" in out


def test_broken_cases_are_reported_and_the_others_still_run(template_ws, capsys):
    for d in ("alpha", "beta", "gamma", "delta"):
        drafted(template_ws, capsys, d)
    assert run(capsys, "test", "post", "--add", "alpha", "beta", "gamma", "delta")[0] == 0
    (case_dir(template_ws, "post", "beta") / "case.yaml").write_text("from: [beta\n")
    (case_dir(template_ws, "post", "gamma") / "approved.md").unlink()
    (case_dir(template_ws, "post", "delta") / "approved.md").write_bytes(b"# A title\n\n\xff\xfe broken\n")
    (case_dir(template_ws, "post", "half")).mkdir()
    code, out = run(capsys, "test", "post")
    assert code == 1 and "Traceback" not in out, out
    assert "post/alpha: ok" in out
    for case in ("beta", "gamma", "delta", "half"):
        assert f"post/{case}: FAIL" in out
    assert "the case's files do not parse" in out and "approved.md is missing" in out
    assert "case could not be checked: UnicodeDecodeError" in out and "case.yaml is missing" in out
    assert "5 cases, 4 failed" in out
    res = tt.check_case("post", case_dir(template_ws, "post", "beta"))
    assert len(res.problems) == 1 and "\n" not in res.problems[0]

    dest = template_ws["docs"] / "destinations" / "site.yaml"
    good = dest.read_text()
    dest.write_text("name: [site\n")          # a destination that does not parse: every case says so, none crashes
    code, out = run(capsys, "test", "post", "--case", "alpha")
    assert code == 1 and "Traceback" not in out and "post/alpha: FAIL" in out
    assert "case could not be checked:" in out
    dest.write_text(good)

    (template_ws["docs"] / "templates" / "post" / "template.yaml").write_text("name: [post\n")
    code, out = run(capsys, "test", "post")
    assert code == 1 and "Traceback" not in out
    assert out.count("template post does not load") == 1         # alpha reaches the template; the rest stop earlier
    assert "5 cases, 5 failed" in out


def test_replace_keeps_the_old_case_when_the_new_one_fails(template_ws, capsys, monkeypatch):
    drafted(template_ws, capsys, "alpha")
    assert run(capsys, "test", "post", "--add", "alpha")[0] == 0
    before = (case_dir(template_ws, "post", "alpha") / "approved.md").read_bytes()

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(tt.shutil, "copyfile", boom)
    code, out = run(capsys, "test", "post", "--add", "alpha", "--replace")
    assert code == 2 and "disk full" in out and "Traceback" not in out
    assert (case_dir(template_ws, "post", "alpha") / "approved.md").read_bytes() == before
    assert [p.name for p in (template_ws["docs"] / "templates" / "post" / "tests").iterdir()] == ["alpha"]


def test_report_into_a_missing_folder_is_one_line(template_ws, capsys, tmp_path):
    code, out = run(capsys, "test", "notes", "--report", tmp_path / "no" / "such" / "summary.md")
    assert code == 2 and "can't write the report" in out and "Traceback" not in out


# -- fix round 2 -----------------------------------------------------------------------------------------------------

def test_voice_check_timeout_kills_the_checks_children(template_ws, monkeypatch, tmp_path):
    """A check.py that starts a grandchild holding its stdout: after the timeout run_check returns at once (EOF comes
    only when the grandchild is dead too) and the grandchild is gone."""
    from dockitchen.engine import personas
    pid_file = tmp_path / "grandchild.pid"
    check = template_ws["docs"] / "personas" / "writers" / "house" / "check.py"
    check.write_text(
        "import subprocess, sys, time\n"
        "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(g.pid))\n"
        "time.sleep(60)\n")
    monkeypatch.setattr(personas, "CHECK_TIMEOUT", 2)
    start = time.monotonic()
    ok, report = personas.run_check(personas.load_persona("writers/house"), "text")
    assert (ok, report) == (False, "check.py timed out after 2 s")
    assert time.monotonic() - start < 8          # 2 s timeout; a surviving grandchild would hold stdout far longer
    if sys.platform != "win32":                  # signal 0 asks whether the pid exists (on Windows os.kill terminates)
        import os
        pid = int(pid_file.read_text())
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            pytest.fail(f"grandchild {pid} still runs")


def test_replace_restores_the_old_case_when_the_swap_fails(template_ws, capsys, monkeypatch):
    import pathlib
    drafted(template_ws, capsys, "alpha")
    assert run(capsys, "test", "post", "--add", "alpha")[0] == 0
    before = (case_dir(template_ws, "post", "alpha") / "approved.md").read_bytes()
    real = pathlib.Path.rename

    def rename(self, target):
        if self.name == ".alpha.new":
            raise OSError("rename refused")
        return real(self, target)
    monkeypatch.setattr(pathlib.Path, "rename", rename)
    code, out = run(capsys, "test", "post", "--add", "alpha", "--replace")
    assert code == 2 and "rename refused" in out and "Traceback" not in out
    assert (case_dir(template_ws, "post", "alpha") / "approved.md").read_bytes() == before
    assert [p.name for p in (template_ws["docs"] / "templates" / "post" / "tests").iterdir()] == ["alpha"]
