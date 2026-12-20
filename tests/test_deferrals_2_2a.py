"""Step 2.2a, Task 2: the six deferrals from Step 2.1 (dockitchen 0.0.8)."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from dockitchen import publish_queue as pq
from dockitchen.engine.cli import _parser
from dockitchen.engine.config import doc_paths

from test_batch import run as batch_run
from test_current import D, two, ws       # noqa: F401  (two and ws are fixtures)

SKILL = Path(__file__).resolve().parents[1] / "skills" / "dockitchen" / "SKILL.md"


def test_request_reads_requested_by_env(two, monkeypatch):  # noqa: F811
    run, s1, s2 = two
    monkeypatch.setattr(pq, "targets", lambda: {"blog": ("fake-publisher", {})})
    monkeypatch.setenv("DOCKITCHEN_REQUESTED_BY", "Dana from Slack")
    req = pq.request(D, "blog", {})
    assert yaml.safe_load(req.read_text())["requested_by"] == "Dana from Slack"
    req2 = pq.request(D, "blog", {}, by="Chris")          # an explicit --by still wins
    assert yaml.safe_load(req2.read_text())["requested_by"] == "Chris"


def test_warns_writer_yaml_beside_state_yaml(two, capsys):  # noqa: F811
    run, s1, s2 = two
    root = doc_paths(D).root
    (root / "writer.yaml").write_text("current: seed\n")
    assert (root / "state.yaml").exists()
    code, out = run("status", D)
    assert code == 0
    assert "writer.yaml" in out and "state.yaml" in out
    assert "ignored" in out


def test_unknown_step_prints_id(two, monkeypatch):  # noqa: F811
    run, s1, s2 = two
    monkeypatch.setattr(pq, "targets", lambda: {"blog": ("fake-publisher", {})})
    with pytest.raises(SystemExit) as e:
        pq.request(D, "blog", {}, step="s999")
    assert "s999" in str(e.value)
    code, out = run("publish", D, "s999")
    assert code != 0 and "s999" in out


def test_publish_step_has_description(capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")                 # argparse wraps help at the terminal width
    with pytest.raises(SystemExit):
        _parser().parse_args(["publish", "--help"])
    out = capsys.readouterr().out
    line = next(l for l in out.splitlines() if "step" in l.lower() and l.strip().startswith("step"))
    assert "publish" in line.lower() and len(line.split()) > 3          # described, not just the bare name


def test_batch_csv_with_bom(template_ws, tmp_path, capsys):
    f = tmp_path / "rows.csv"
    f.write_bytes("\ufefftitle,audience\nA title,devs\n".encode("utf-8"))        # Excel's "CSV UTF-8"
    code, out = batch_run(capsys, "batch", "post", f, "--yes")
    assert code == 0, out
    assert "\ufeff" not in out
    assert sorted(d.name for d in template_ws["docs"].iterdir() if (d / "recipe" / "seed.md").is_file()) == ["a-title"]


def test_skill_names_template_edit():
    """Task 49: neither the MCP nor the web app edits a template: the skill says templates are changed in the
    content repo and checked with `dockitchen test`, and that voices, reviewers and image styles are edited in Settings."""
    text = SKILL.read_text()
    assert "content repo" in text and "`dockitchen test`" in text and "(**Settings**)" in text
    assert "template viewer" not in text
