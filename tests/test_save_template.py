"""Step 2.1, Task 11: `dockitchen save-template <doc> <template> [--input KEY=TEXT]... [--extends T] [--yes]` and
`save-template --from <d1> <d2>... <template> [--yes]`. Tmp workspaces only (conftest `template_ws`); the model is the
fake backend."""
from __future__ import annotations

import json
import subprocess

import pytest
import yaml

from dockitchen.engine import save_template
from dockitchen.engine import templates_lib as tl
from dockitchen.engine.cli import main
from dockitchen.engine.steps import list_steps

TEXT = ("<text># Pipelines that break\n\n## Why it breaks\n\nBecause.\n\n## What to do\n\nTest it.\n\n"
        "## FAQ\n\nQuestions.</text>")


def run(capsys, *argv):
    capsys.readouterr()
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out + out.err


def drafted(ws, capsys, doc: str, title: str, text: str = TEXT) -> None:
    ws["responses"].write_text(json.dumps([text]))
    assert run(capsys, "new", doc, "--template", "post", "--input", f"title={title}",
               "--input", "audience=data engineers")[0] == 0
    assert run(capsys, "add", doc, "draft", "--scope", "document", "--body", "Draft it.")[0] == 0
    sid = list_steps(doc)[-1].id
    code, out = run(capsys, "run", doc, sid, "--no-review", "--no-meta")
    assert code == 0, out


def git_log(ws) -> str:
    return subprocess.run(["git", "log", "--oneline"], cwd=ws["root"], capture_output=True, text=True).stdout


@pytest.fixture
def alpha(template_ws, capsys):
    drafted(template_ws, capsys, "alpha", "Pipelines that break")
    return template_ws


def test_save_template_inputs_replace_text(alpha, capsys):
    code, out = run(capsys, "save-template", "alpha", "breakage", "--input", "topic=Pipelines that break",
                    "--input", "reader=data engineers")
    assert code == 0, out
    shown = yaml.safe_load(out)
    assert [(i["key"], i["required"]) for i in shown["inputs"]] == [("topic", True), ("reader", True)]
    assert not (alpha["docs"] / "templates" / "breakage").exists()          # no --yes: nothing written
    before = git_log(alpha)
    code, out = run(capsys, "save-template", "alpha", "breakage", "--input", "topic=Pipelines that break",
                    "--input", "reader=data engineers", "--yes")
    assert code == 0, out
    brief = (alpha["docs"] / "templates" / "breakage" / "brief.md").read_text()
    assert "# {topic}" in brief and "A post for {reader}." in brief
    assert "Pipelines that break" not in brief and "template:" not in brief      # no seed markers
    t = tl.load("breakage")
    assert t["version"] == 1 and t["examples"] == ["alpha"]
    assert t["review"]["panel"] == ["editor"] and t["voice"] == "writers/house"
    assert [d["name"] for d in t["destinations"]] == ["site"]
    assert [s["id"] for s in t["steps"]] == ["tidy"] and tl.read_part(t["steps"][0]["body"]) == "Tidy the post.\n"
    assert len(git_log(alpha).splitlines()) == len(before.splitlines()) + 1
    assert "breakage" in git_log(alpha).splitlines()[0]
    # a new document from it fills the inputs back in
    assert run(capsys, "new", "beta", "--template", "breakage", "--input", "topic=Flaky jobs",
               "--input", "reader=analysts")[0] == 0
    seed = (alpha["docs"] / "beta" / "recipe" / "seed.md").read_text()
    assert "# Flaky jobs" in seed and "A post for analysts." in seed


def test_save_template_text_not_found(alpha, capsys):
    code, out = run(capsys, "save-template", "alpha", "breakage", "--input", "topic=Nowhere in the seed", "--yes")
    assert code == 2 and "not found" in out and "Nowhere in the seed" in out
    assert not (alpha["docs"] / "templates" / "breakage").exists()


def test_save_template_shape_from_headings(alpha, capsys):
    code, out = run(capsys, "save-template", "alpha", "breakage", "--yes")
    assert code == 0, out
    t = tl.load("breakage")
    shape = tl.read_part(t["shape"]["guidance"])
    assert t["shape"]["guidance"] == "breakage/shape.md"
    heads = [ln for ln in shape.splitlines() if "## " in ln]
    assert [h.split("## ", 1)[1].strip("` ") for h in heads] == ["Why it breaks", "What to do", "FAQ"]
    # the template's own list is empty; only what its destinations require is added, so it still loads
    assert t["shape"]["required"] == ["section:faq"]


def test_save_template_extends(alpha, capsys):
    code, out = run(capsys, "save-template", "alpha", "breakage", "--extends", "post", "--yes")
    assert code == 0, out
    assert tl.raw_template("breakage")["extends"] == "post"
    assert tl.load("breakage")["examples"] == ["alpha"]


def test_save_template_existing_refused(alpha, capsys):
    code, out = run(capsys, "save-template", "alpha", "post", "--yes")
    assert code == 2 and "already exists" in out
    assert tl.raw_template("post")["version"] == 1


def test_save_from_many_one_call(template_ws, capsys, monkeypatch):
    drafted(template_ws, capsys, "alpha", "Pipelines that break")
    drafted(template_ws, capsys, "beta", "Jobs that hang", TEXT.replace("Pipelines that break", "Jobs that hang"))
    calls = []
    answer = ("<text>\nshape: |\n  Start with why it breaks, then what to do, then an FAQ.\n"
              "rules:\n  - Name the failing job.\n  - Never blame a person.\n</text>")
    from dockitchen.backends.fake import FakeBackend

    def fake():
        b = FakeBackend([answer])
        calls.append(b)
        return b
    monkeypatch.setattr(save_template, "backend", fake)
    code, out = run(capsys, "save-template", "--from", "alpha", "beta", "breakage")
    assert code == 0, out
    assert calls == [] and "1 model call" in out and not (template_ws["docs"] / "templates" / "breakage").exists()
    code, out = run(capsys, "save-template", "--from", "alpha", "beta", "breakage", "--yes")
    assert code == 0, out
    assert len(calls) == 1 and len(calls[0].calls) == 1
    system, user, model = calls[0].calls[0]
    assert "Pipelines that break" in system + user and "Jobs that hang" in system + user
    from dockitchen.engine.runner import JUDGE_MODEL
    assert model == JUDGE_MODEL     # no defaults.models.template: the engine's judge model
    t = tl.load("breakage")
    assert t["examples"] == ["alpha", "beta"]
    assert t["rules"] == ["Name the failing job.", "Never blame a person."]
    assert "why it breaks" in tl.read_part(t["shape"]["guidance"])
    assert "breakage" in git_log(template_ws).splitlines()[0]


def test_save_from_uses_workspace_model(template_ws, capsys, monkeypatch):
    from dockitchen.workspace import FILE
    (template_ws["root"] / FILE).write_text(yaml.safe_dump({"defaults": {"models": {"template": "m-template"}}}))
    drafted(template_ws, capsys, "alpha", "Pipelines that break")
    drafted(template_ws, capsys, "beta", "Jobs that hang")
    from dockitchen.backends.fake import FakeBackend
    b = FakeBackend(["<text>\nshape: Sections.\nrules: [Be brief.]\n</text>"])
    monkeypatch.setattr(save_template, "backend", lambda: b)
    code, out = run(capsys, "save-template", "--from", "alpha", "beta", "breakage", "--yes")
    assert code == 0, out
    assert b.calls[0][2] == "m-template"


def test_save_from_needs_two_docs(template_ws, capsys):
    drafted(template_ws, capsys, "alpha", "Pipelines that break")
    code, out = run(capsys, "save-template", "--from", "alpha", "breakage", "--yes")
    assert code == 2 and "two" in out
