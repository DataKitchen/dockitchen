"""Step 2.3, Task 8: `dockitchen test --live`: a changed template run once more on each case's frozen inputs, in a temp
copy of the workspace. The model is the fake backend (a responses file); the real workspace is never touched."""
from __future__ import annotations

import json
import subprocess

import yaml

from dockitchen.engine import template_tests as tt
from dockitchen.engine.cli import main

from test_template_tests import DRAFT, case_dir, drafted, edit_template

NEW = "# A title\n\n## Intro\n\nSome other words, more of them.\n\n## FAQ\n\nA question.\n"
REVIEW = '1. [high] "Some other words" is vague.\n2. [low] Say more.\n3. [low] Say less.'


def run(capsys, *argv):
    capsys.readouterr()
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out + out.err


def with_case(ws, capsys, doc="alpha"):
    drafted(ws, capsys, doc)
    code, out = run(capsys, "test", "post", "--add", doc)
    assert code == 0, out


def answers(ws, *texts):
    ws["responses"].write_text(json.dumps(list(texts)))


def git_status(ws) -> str:
    return subprocess.run(["git", "status", "--porcelain", "--ignored"], cwd=ws["root"], capture_output=True,
                          text=True, check=True).stdout


def test_live_needs_yes_and_prints_the_cost(template_ws, capsys):
    with_case(template_ws, capsys)
    with_case(template_ws, capsys, "beta")
    assert tt.live_calls("post") == 2          # the draft + the one model reviewer of the panel
    answers(template_ws)                       # a model call would fail
    code, out = run(capsys, "test", "post", "--live")
    assert code == 0, out
    assert "live test of 2 cases costs 4 model calls; add --yes" in out
    assert "words" not in out
    assert not [d for d in (template_ws["docs"]).iterdir() if d.name.startswith("t-")]


def test_live_reports_diff_points_and_shape(template_ws, capsys, tmp_path):
    with_case(template_ws, capsys)
    answers(template_ws, f"<text>{NEW}</text>", f"<text>\n{REVIEW}\n</text>")
    rep = tmp_path / "report.md"
    code, out = run(capsys, "test", "post", "--live", "--yes", "--report", rep)
    assert code == 0, out
    assert "post/alpha" in out
    assert f"words {len(DRAFT.split())} -> {len(NEW.split())}" in out
    assert "shape: ok" in out
    assert "editor: high 1, medium 0, low 2" in out
    assert "-Some words." in out and "+Some other words, more of them." in out
    md = rep.read_text()
    assert "alpha" in md and "editor" in md and "```diff" in md and "Some other words" in md


def test_live_result_fields(template_ws, capsys, tmp_path):
    with_case(template_ws, capsys)
    answers(template_ws, f"<text>{NEW}</text>", f"<text>\n{REVIEW}\n</text>")
    r = tt.live_case("post", tt.cases("post")[0], tmp_path)
    assert r.error is None and r.case == "alpha"
    assert r.words == (len(DRAFT.split()), len(NEW.split()))
    assert r.shape == [] and r.voice_ok is None
    assert r.points == {"editor": {"high": 1, "medium": 0, "low": 2}}
    assert "+Some other words" in r.diff and len(r.diff) <= 4000


def test_live_shape_problem_exits_one(template_ws, capsys):
    with_case(template_ws, capsys)
    answers(template_ws, "<text># A title\n\n## Intro\n\nNo FAQ here.\n</text>", "<text>No changes needed</text>")
    code, out = run(capsys, "test", "post", "--live", "--yes")
    assert code == 1, out
    assert "shape:" in out and "faq" in out.lower()


def test_live_leaves_the_workspace_untouched(template_ws, capsys):
    with_case(template_ws, capsys)
    before = git_status(template_ws)
    docs_before = sorted(p.name for p in template_ws["docs"].iterdir())
    answers(template_ws, f"<text>{NEW}</text>", f"<text>\n{REVIEW}\n</text>")
    code, out = run(capsys, "test", "post", "--live", "--yes")
    assert code == 0, out
    assert git_status(template_ws) == before
    assert sorted(p.name for p in template_ws["docs"].iterdir()) == docs_before
    assert not (template_ws["docs"] / "t-alpha").exists()


def test_live_backend_error_is_per_case(template_ws, capsys):
    with_case(template_ws, capsys)
    with_case(template_ws, capsys, "beta")
    f = case_dir(template_ws, "post", "alpha") / "inputs.yaml"
    f.write_text(yaml.safe_dump({"audience": "engineers"}))        # no title: `new` refuses this case
    answers(template_ws, f"<text>{NEW}</text>", f"<text>\n{REVIEW}\n</text>")
    code, out = run(capsys, "test", "post", "--live", "--yes")
    assert code == 0, out
    assert "post/alpha" in out and "error:" in out
    assert "post/beta" in out and "shape: ok" in out


def test_live_every_case_erroring_exits_one(template_ws, capsys):
    with_case(template_ws, capsys)
    answers(template_ws)                       # the backend has no answer for the draft
    code, out = run(capsys, "test", "post", "--live", "--yes")
    assert code == 1, out
    assert "error:" in out


def test_live_runs_the_changed_template(template_ws, capsys):
    with_case(template_ws, capsys)
    edit_template(template_ws, version=lambda v: 2)
    subprocess.run(["git", "commit", "-qam", "v2"], cwd=template_ws["root"], check=True, capture_output=True)
    answers(template_ws, f"<text>{NEW}</text>", f"<text>\n{REVIEW}\n</text>")
    code, out = run(capsys, "test", "post", "--live", "--yes", "--json")
    assert code == 0, out
    data = json.loads(out[out.index("{"):])
    assert data["live"][0]["case"] == "alpha" and data["live"][0]["error"] is None


def test_live_uses_untracked_new_template_files(template_ws, capsys, tmp_path):
    with_case(template_ws, capsys)
    f = template_ws["docs"] / "templates" / "post" / "brief2.md"
    f.write_text("# {title}\n\nUNTRACKED-MARKER for {audience}.\n")        # new, never `git add`ed
    edit_template(template_ws, brief=lambda v: "brief2.md")
    answers(template_ws, f"<text>{NEW}</text>", f"<text>\n{REVIEW}\n</text>")
    r = tt.live_case("post", tt.cases("post")[0], tmp_path)
    assert r.error is None
    found = [p for p in (tmp_path / "ws").rglob("*.md") if "UNTRACKED-MARKER" in p.read_text()]
    assert any(p.name == "prompt.md" for p in found), found       # the draft's prompt holds the new brief


def test_live_cost_matches_calls_for_a_template_without_a_panel(template_ws, capsys, tmp_path):
    from dockitchen.engine import replaycheck
    (template_ws["docs"] / "personas" / "reviewers" / "critic.md").write_text("a critic\n")
    with_case(template_ws, capsys)
    edit_template(template_ws, review=lambda v: {})
    subprocess.run(["git", "add", "-A"], cwd=template_ws["root"], check=True, capture_output=True)
    subprocess.run(["git", "commit", "-qm", "no panel"], cwd=template_ws["root"], check=True, capture_output=True)
    answers(template_ws, f"<text>{NEW}</text>", f"<text>\n{REVIEW}\n</text>", f"<text>\n{REVIEW}\n</text>")
    code, out = run(capsys, "test", "post", "--live")
    assert "costs 3 model calls" in out, out
    r = tt.live_case("post", tt.cases("post")[0], tmp_path)
    assert r.error is None and sorted(r.points) == ["critic", "editor"]
    assert replaycheck._calls_made(replaycheck._runs(tmp_path / "ws" / "docs" / "t-alpha")) == 3
