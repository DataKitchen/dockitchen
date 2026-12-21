"""0.5.3 final-review minors: a think job's dollars reach the job's cost (and so the monthly cap), `template backfill
--apply` goes through the same refusal and commit as `template adopt`, and a team document without a template is
pointed to the Notes view."""
from __future__ import annotations

import csv
import os
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest
import yaml

import json_cases
from dockitchen import jobs, think, workspace

DOC = json_cases.DOC


def test_think_job_dollars_count_toward_monthly_cap(tmp_path, monkeypatch):
    """A think job has no document, so its cost is read from its own folder: the call's `cost:` line, summed into the
    job's `cost_usd` (the executor puts that in the jobs row `budgets.monthly_spend` adds up)."""
    from dockitchen import backends
    job_dir = tmp_path / "job"
    job_dir.mkdir()

    class Priced:
        def complete(self, system, user, model, read_dirs=None):
            return SimpleNamespace(text='{"items": ["One reader."]}', cost_usd=0.0421, duration_s=0.1,
                                   input_tokens=1, output_tokens=1, model=model, command=None)
    monkeypatch.setattr(backends, "resolve_model", lambda role: "m")
    monkeypatch.setattr(backends, "backend_for", lambda model: (Priced(), "m"))
    monkeypatch.setenv(jobs.JOB_DIR_ENV, str(job_dir))
    assert think.think("reader", "A title and notes.") == ["One reader."]
    assert jobs._spend(tmp_path, None, 0.0, job_dir=job_dir) == pytest.approx(0.0421)
    # the job is marked lost and run again: its second attempt's call replaces the first's line, so the first call
    # (which the executor already counted when it marked the job lost) is not counted twice
    assert think.think("reader", "A title and notes.") == ["One reader."]
    assert jobs._spend(tmp_path, None, 0.0, job_dir=job_dir) == pytest.approx(0.0421)
    assert jobs._spend(tmp_path, None, 0.0) is None                     # no folder, no document: unknown


def test_a_job_worker_tells_its_calls_the_job_folder(tmp_path):
    """The job's call runs with $DOCKITCHEN_JOB_DIR naming the job folder, which is where think writes its cost."""
    assert jobs.JOB_DIR_ENV == "DOCKITCHEN_JOB_DIR"
    import inspect
    assert "JOB_DIR_ENV: str(d)" in inspect.getsource(jobs._calls)


@pytest.fixture
def ws(tmp_path):
    f = json_cases.build(tmp_path / "w")
    for doc in ("plain", "plain2"):
        json_cases._must(["new", doc, "--template", "post", "--input", f"title={doc}"], f.env, f.root)
        shutil.rmtree(f.docs / doc / "recipe" / "template")          # a document made before every one had a template
    wf = f.root / workspace.FILE
    data = yaml.safe_load(wf.read_text()) or {}
    data["git"] = {"sync": "auto"}
    wf.write_text(yaml.safe_dump(data))
    git(f, "add", "-A")
    git(f, "commit", "-qm", "documents without templates")
    return f


def git(f, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=f.root, check=True, capture_output=True, text=True,
                          env={**os.environ, **f.env}).stdout.strip()


def cli(f, *argv: str) -> tuple[int, str, str]:
    full = {**os.environ, **f.env}
    for k in (*json_cases.UNSET, "DOCKITCHEN_SERVER", "DOCKITCHEN_SYNC"):
        full.pop(k, None)
    p = subprocess.run([sys.executable, "-m", "dockitchen", *argv], cwd=f.root, env=full, capture_output=True,
                       text=True, encoding="utf-8")
    return p.returncode, p.stdout, p.stderr


def plan_csv(f, *docs: str):
    out = f.root.parent / "backfill.csv"
    with out.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["doc", "template", "why", "published", "changes", "action"])
        w.writeheader()
        for d in docs:
            w.writerow({"doc": d, "template": "post", "why": "test", "published": "no", "changes": "", "action": "adopt"})
    return out


def set_team(f, value) -> None:
    p = f.root / workspace.FILE
    data = yaml.safe_load(p.read_text())
    data["team_documents"] = value
    p.write_text(yaml.safe_dump(data))
    git(f, "commit", "-qam", "team")


def test_backfill_apply_refuses_team_doc_and_commits(ws):
    csv_path = plan_csv(ws, "plain", "plain2")
    set_team(ws, ["plain2"])
    code, out, err = cli(ws, "template", "backfill", "--apply", "--csv", str(csv_path))
    assert code == 2 and "plain2 is a team document" in out + err, (out, err)
    assert not (ws.docs / "plain" / "recipe" / "template").exists()          # refused before anything was written
    set_team(ws, [])
    before = git(ws, "rev-parse", "HEAD")
    code, out, err = cli(ws, "template", "backfill", "--apply", "--csv", str(csv_path))
    assert code == 0, (out, err)
    assert (ws.docs / "plain" / "recipe" / "template").is_dir() and (ws.docs / "plain2" / "recipe" / "template").is_dir()
    assert git(ws, "rev-parse", "HEAD") != before                              # committed, as `template adopt` is
    assert git(ws, "status", "--porcelain", "--", "docs") == ""
    assert "template backfill" in git(ws, "log", "-1", "--format=%s")


def test_backfill_plan_still_writes_no_document(ws):
    set_team(ws, "all")
    code, out, err = cli(ws, "template", "backfill", "--plan", "--csv", str(ws.root.parent / "p.csv"))
    assert code == 0, (out, err)


def test_require_template_points_to_notes_view_on_team_doc(ws, monkeypatch):
    from dockitchen.engine import cli as engine_cli
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in ws.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("WRITER_REQUIRE_TEMPLATE", "1")
    monkeypatch.chdir(ws.root)
    workspace._load.cache_clear()
    with pytest.raises(engine_cli.BadInput, match="template adopt plain"):
        engine_cli.require_template("plain")                                    # not a team document: the command
    set_team(ws, ["plain"])
    workspace._load.cache_clear()
    with pytest.raises(engine_cli.BadInput) as e:
        engine_cli.require_template("plain")
    assert str(e.value) == "plain has no template yet. Open its Notes view and choose Attach a template."

