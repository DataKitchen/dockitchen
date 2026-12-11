"""Step 2.1, Task 11: `dockitchen example add|remove <template> <doc>` and `example suggest <template>`. Tmp
workspaces only (conftest `template_ws`)."""
from __future__ import annotations

import subprocess

import yaml

from dockitchen.engine import store
from dockitchen.engine import templates_lib as tl
from dockitchen.engine.cli import main
from dockitchen.engine.steps import Step, new_step_path, save_step


def run(capsys, *argv):
    capsys.readouterr()
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out + out.err


def new(capsys, doc: str, template: str = "post") -> None:
    args = ["new", doc, "--template", template]
    args += ["--input", f"title={doc}"] if template == "post" else ["--input", "sources=some notes"]
    code, out = run(capsys, *args)
    assert code == 0, out


def scored(doc: str, step_id: str, total) -> None:
    """A score step with one run whose scores.yaml has this total."""
    st = Step(id=step_id, after="seed", action="score", body="", path=new_step_path(doc, step_id, "score"))
    save_step(st)
    rd = store.new_run(doc, step_id)
    (rd / "scores.yaml").write_text(yaml.safe_dump({"total": total, "criteria": {}}))
    store.commit_run(doc, step_id, rd, {})


def head_subject(ws) -> str:
    return subprocess.run(["git", "log", "-1", "--format=%s"], cwd=ws["root"], capture_output=True,
                          text=True).stdout.strip()


def test_example_add_bumps_version(template_ws, capsys):
    new(capsys, "alpha")
    code, out = run(capsys, "example", "add", "post", "alpha")
    assert code == 0, out
    raw = tl.raw_template("post")
    assert raw["version"] == 2 and raw["examples"] == ["alpha"]
    assert head_subject(template_ws).startswith("Template: post v2 (examples)")
    code, out = run(capsys, "example", "add", "post", "alpha")
    assert code == 2 and "already" in out
    code, out = run(capsys, "example", "remove", "post", "alpha")
    assert code == 0, out
    raw = tl.raw_template("post")
    assert raw["version"] == 3 and raw.get("examples") == []
    code, out = run(capsys, "example", "remove", "post", "alpha")
    assert code == 2 and "not an example" in out


def test_example_add_wrong_template_refused(template_ws, capsys):
    new(capsys, "jots", template="notes")
    code, out = run(capsys, "example", "add", "post", "jots")
    assert code == 2 and "notes" in out
    assert tl.raw_template("post")["version"] == 1 and "examples" not in tl.raw_template("post")


def test_example_suggest_by_score(template_ws, capsys, monkeypatch):
    new(capsys, "old")
    scored("old", "s001", 3.5)
    assert run(capsys, "example", "add", "post", "old")[0] == 0
    for doc, total in (("better", 4.0), ("same", 3.5), ("worse", 2.0), ("unscored", None)):
        new(capsys, doc)
        if total is not None:
            scored(doc, "s001", total)
    scored("worse", "s002", 4.5)       # the latest score step counts, not the first
    new(capsys, "other", template="notes")
    scored("other", "s001", 5.0)       # made from another template
    new(capsys, "ancient")
    scored("ancient", "s001", 5.0)     # made before the newest example: not newer
    src = template_ws["docs"] / "ancient" / "recipe" / "template" / "source.yaml"
    src.write_text(yaml.safe_dump({**yaml.safe_load(src.read_text()), "adopted_at": "2000-01-01T00:00:00+00:00"}))
    before = head_subject(template_ws)
    template_ws["responses"].write_text("[]")      # a model call would fail: suggest makes none
    code, out = run(capsys, "example", "suggest", "post")
    assert code == 0, out
    listed = [ln.split()[0] for ln in out.splitlines() if ln.startswith("  ")]
    assert listed == ["worse", "better", "same"]       # by score, best first; old is already an example
    assert "3.5" in out
    assert head_subject(template_ws) == before and tl.raw_template("post")["version"] == 2


def test_example_remove_deleted_doc(template_ws, capsys):
    import shutil
    new(capsys, "alpha")
    new(capsys, "beta")
    assert run(capsys, "example", "add", "post", "alpha")[0] == 0
    assert run(capsys, "example", "add", "post", "beta")[0] == 0
    shutil.rmtree(template_ws["docs"] / "alpha")
    code, out = run(capsys, "example", "remove", "post", "beta")      # alpha is gone but stays listed
    assert code == 0, out
    code, out = run(capsys, "example", "remove", "post", "alpha")
    assert code == 0, out
    assert tl.raw_template("post")["examples"] == []
