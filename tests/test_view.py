"""`dockitchen view <doc>`: the step graph as a text tree, the canvas page in a temp folder, or the Mermaid text.
Read-only: nothing in the workspace changes. Documents here are synthetic: step files, runs and writer.yaml written
the way the engine writes them (save_step, new_run/commit_run, heads in writer.yaml, loop records)."""
import json
import re
import webbrowser
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

import pytest
import yaml

from dockitchen import cli, view
from dockitchen.engine import store
from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import Step, new_step_path, save_step

D = "demo"


@pytest.fixture
def ws(tmp_workspace):
    return tmp_workspace(docs="docs", defaults={"voice": "writers/house"})


def new_doc(name=D, template=None):
    p = doc_paths(name)
    p.steps_dir.mkdir(parents=True)
    p.seed.write_text("# Seed\n")
    p.state_file.write_text("")
    if template:
        d = p.recipe / "template"
        d.mkdir()
        (d / "source.yaml").write_text(yaml.safe_dump({"template": template, "version": 2}))
        (d / "template.yaml").write_text(yaml.safe_dump({"name": template, "version": 2}))


def step(id, after, action="revise", doc=D, calls=1, run=True, stopped=None, **kw):
    reviewers = kw.pop("reviewers", ["writing-editor"] if action == "review" else [])
    extra = kw.pop("extra", {})
    st = Step(id=id, after=after, action=action, reviewers=reviewers, extra=extra,
              from_review=kw.pop("from_review", None), body="x\n",
              path=new_step_path(doc, id, action), **kw)
    save_step(st)
    if run or stopped:
        rd = store.new_run(doc, id)
        head = f"# {id} run {rd.name}: {action}\n\n" + (f"STOPPED: {stopped}\n\nit broke\n\n" if stopped else "")
        lines = "".join(f"call {n}: backend fake\n  model: m\n" for n in range(1, calls + 1))
        (rd / "call.md").write_text(head + lines)
        if not stopped:
            (rd / "document.md").write_text(f"# T\n\n<!-- p1 -->\ntext of {id}\n")
            store.commit_run(doc, id, rd, {})
    return st


def state(doc=D, **keys):
    f = doc_paths(doc).state_file
    s = yaml.safe_load(f.read_text()) or {}
    s.update(keys)
    f.write_text(yaml.safe_dump(s, sort_keys=False))


def run_view(capsys, *args):
    code = cli.main(["view", *args])
    out, err = capsys.readouterr()
    return code, out, err


def snapshot(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def straight():
    new_doc(template="dk-blog")
    step("s001", "seed", "draft")
    step("s002", "s001", "review", calls=3)
    step("s003", "s002", "apply-review", from_review="s002")
    state(current="s003")


def branched():
    straight()
    for i, (name, ids) in enumerate((("short", ("s004", "s005")), ("warm", ("s006", "s007")))):
        step(ids[0], "s003", extra={"branch": "s003", "version": name})
        step(ids[1], ids[0])
    state(current="s005", heads={
        "short": {"step": "s005", "label": "Short", "destination": None, "slug": D, "trail": ["s004", "s005"],
                  "picked": True},
        "warm": {"step": "s007", "label": "Warm", "destination": None, "slug": f"{D}-warm",
                 "trail": ["s006", "s007"], "picked": False}})


def test_straight_document(ws, capsys):
    straight()
    before = snapshot(ws)
    code, out, err = run_view(capsys, D, "--ascii")
    assert code == 0, err
    lines = out.splitlines()
    assert lines[0] == "demo  (dk-blog)"
    assert lines[1] == "seed"
    assert "s001 draft" in out and "s002 review (3)" in out and "s003 apply-review" in out
    assert "* current" in out and "* current" in [ln for ln in lines if "s003" in ln][0]
    assert "|-" not in out           # no fork in a straight document
    assert snapshot(ws) == before


def test_unicode_by_default_no_colour_off_tty(ws, capsys):
    straight()
    code, out, _ = run_view(capsys, D)
    assert code == 0
    assert "● current" in out and "└" in out
    assert "\x1b[" not in out        # capsys is not a TTY


def test_branch_two_versions_and_pick(ws, capsys):
    branched()
    code, out, _ = run_view(capsys, D)
    assert code == 0
    fork = [ln for ln in out.splitlines() if "s004" in ln or "s006" in ln]
    assert len(fork) == 2
    assert fork[0].lstrip(" │").startswith("├─ s004 revise (1) → s005 revise (1)")
    assert fork[1].lstrip(" │").startswith("└─ s006 revise (1) → s007 revise (1)")
    assert "[short ✓ picked]" in fork[0] and "● current" in fork[0]
    assert "[warm, not picked]" in fork[1]
    # the branch point ends its run line; the versions hang under it
    s003 = [ln for ln in out.splitlines() if "s003" in ln][0]
    assert "s004" not in s003 and "s002" not in s003


def test_published_version(ws, capsys):
    branched()
    (doc_paths(D).root / "published.json").write_text(json.dumps({
        "gdoc@short": {"step": "s005", "head": "short", "at": "2026-12-10T10:00"},
        "site_draft@short": {"step": "s005", "head": "short", "at": "2026-12-10T11:00"}}))
    code, out, _ = run_view(capsys, D)
    line = [ln for ln in out.splitlines() if "s005" in ln][0]
    assert "published: gdoc, site_draft" in line
    assert "published" not in [ln for ln in out.splitlines() if "s007" in ln][0]


def test_stopped_and_never_ran(ws, capsys):
    straight()
    step("s004", "s003", "revise", run=False, stopped="backend-error")
    step("s005", "s004", "revise", run=False)
    code, out, _ = run_view(capsys, D, "--ascii")
    assert code == 0
    assert "s004 revise (1)  x stopped: backend-error" in out
    assert "s005 revise  o never ran" in out


def test_loop_folds_into_one_line(ws, capsys):
    straight()
    tag = lambda n: {"loop": "l001", "round": n}  # noqa: E731
    sap = ["sapling"]
    step("s004", "s003", "review", reviewers=sap, calls=0, extra=tag(0))               # measure the start
    step("s005", "s003", "review", calls=3, extra=tag(1))
    step("s006", "s005", "apply-review", from_review="s005", extra=tag(1))
    step("s007", "s006", "review", reviewers=sap, calls=0, extra=tag(1))
    step("s008", "s006", "review", calls=3, extra=tag(2))
    step("s009", "s008", "apply-review", from_review="s008", extra=tag(2))
    step("s010", "s009", "review", reviewers=sap, calls=0, extra=tag(2))
    step("s011", "s009", "revise")                                                       # after the loop
    loops = doc_paths(D).recipe / "loops"
    loops.mkdir()
    (loops / "l001.yaml").write_text(yaml.safe_dump({
        "id": "l001", "kind": "loop", "start": "s003", "until": "ai_score < 0.3", "before": 0.52,
        "rounds": [{"round": 1, "review": "s005", "apply": "s006", "measure": "s007", "value": 0.41},
                   {"round": 2, "review": "s008", "apply": "s009", "measure": "s010", "value": 0.28}],
        "after": 0.28, "stopped": "target", "best": "s009", "calls": 8}))
    state(current="s011")
    code, out, _ = run_view(capsys, D, "--ascii")
    assert code == 0
    loop = [ln for ln in out.splitlines() if "loop" in ln]
    assert len(loop) == 1, out
    assert "loop l001 x2" in loop[0]
    assert "AI score 0.52 -> 0.41 -> 0.28" in loop[0] and "stopped: target" in loop[0] and "(8)" in loop[0]
    for sid in ("s005", "s006", "s007", "s008", "s009", "s010"):
        assert sid not in out.replace("best s009", "")
    assert "s011 revise" in out and "|-" not in out      # the loop's measures do not show up as forks


def test_unknown_doc(ws, capsys):
    new_doc()
    code, out, err = run_view(capsys, "nope")
    assert code == 2
    assert out == "" and len(err.strip().splitlines()) == 1 and "nope" in err
    assert "Traceback" not in out + err


def test_outside_a_workspace(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code, out, err = run_view(capsys, "x")
    assert code == 2 and len(err.strip().splitlines()) == 1 and "Traceback" not in err


def test_mermaid_matches_graph_md(ws, capsys):
    branched()
    from dockitchen.engine import cli as engine_cli
    assert engine_cli.main(["graph", D]) == 0
    capsys.readouterr()
    g = doc_paths(D).graph_md
    want = g.read_text()
    g.unlink()
    before = snapshot(ws)
    code, out, _ = run_view(capsys, D, "--mermaid")
    assert code == 0
    assert out == want
    assert not g.exists() and snapshot(ws) == before


def test_open_writes_only_to_a_temp_dir(ws, capsys, monkeypatch, tmp_path):
    branched()
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: opened.append(url) or True)
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr(view.tempfile, "tempdir", str(tmp))
    before = snapshot(ws)
    code, out, _ = run_view(capsys, D, "--open")
    assert code == 0
    assert snapshot(ws) == before
    assert len(opened) == 1 and opened[0].startswith("file://")
    page = Path(url2pathname(urlparse(opened[0]).path))
    assert tmp in page.parents and ws not in page.parents
    assert page.name == "index.html" and (page.parent / "data.json").is_file()
    data = json.loads((page.parent / "data.json").read_text())
    assert data["doc"] == D
    html = page.read_text()
    assert "<title>Demo · DocKitchen</title>" in html and "__DK_VIEW_DATA__" in html
    assert str(page) in out
    assert page.parent == tmp / "dockitchen-view" / D
    (page.parent / "stale.txt").write_text("old")
    assert run_view(capsys, D, "--open")[0] == 0
    assert opened[1] == opened[0] and not (page.parent / "stale.txt").exists()      # one folder, replaced each run
    assert [p.name for p in (tmp / "dockitchen-view").iterdir()] == [D]


def test_long_runs_and_long_version_names_fit_the_width(ws, capsys):
    """A 40-step document and a 70-character version name: every line stays within the width (100 off a TTY); the
    name is cut with … (its start kept) and the steps wrap onto continuation lines under the same fork."""
    new_doc(template="dk-blog")
    step("s001", "seed", "draft")
    prev = "s001"
    for i in range(2, 41):
        step(f"s{i:03d}", prev, "apply-review" if i % 3 == 0 else "revise", calls=1)
        prev = f"s{i:03d}"
    long_a = "the-six-seinfeld-quotes-about-data-teams-that-dont-care-about-quality"[:70].ljust(70, "x")
    long_b = "the-six-seinfeld-quotes-about-data-teams-that-describe-teams-who-care"[:70].ljust(70, "y")
    for i, ids in enumerate((("s041", "s042", "s043"), ("s044", "s045", "s046"))):
        name = (long_a, long_b)[i]
        step(ids[0], "s040", extra={"branch": "s040", "version": name})
        step(ids[1], ids[0])
        step(ids[2], ids[1])
    state(current="s043", heads={
        long_a: {"step": "s043", "label": "A", "slug": D, "trail": ["s041", "s042", "s043"], "picked": True},
        long_b: {"step": "s046", "label": "B", "slug": f"{D}-b", "trail": ["s044", "s045", "s046"], "picked": False}})
    (doc_paths(D).root / "published.json").write_text(json.dumps({f"gdoc@{long_a}": {"step": "s043", "head": long_a}}))
    code, out, _ = run_view(capsys, D)
    assert code == 0
    lines = out.splitlines()
    assert max(len(ln) for ln in lines) <= 100, "\n".join(ln for ln in lines if len(ln) > 100)
    for sid in [f"s{i:03d}" for i in range(1, 47)]:
        assert re.search(rf"\b{sid}\b", out), sid
    a = next(ln for ln in lines if "✓ picked" in ln)
    assert "[the-six-seinfeld" in a and "…" in a and long_a not in out
    assert "published: gdoc" in out and "● current" in out
    # the first version's wrapped steps stay under its fork: a │ continues it down to the second version's └─
    i = next(n for n, ln in enumerate(lines) if "├─ s041" in ln)
    j = next(n for n, ln in enumerate(lines) if "└─ s044" in ln)
    assert all(ln.startswith("  │") for ln in lines[i + 1:j])


def test_older_improve_loop_folds(ws, capsys):
    """An improve loop (engine.improve: record keyed `loop:`, steps not tagged) folds by the steps its record names."""
    straight()
    step("s004", "s003", "score", calls=1, extra={"rubric": "blog-post"})
    step("s005", "s003", "review", calls=3)
    step("s006", "s003", "revise")
    step("s007", "s006", "guard", calls=0, against="s003")
    step("s008", "s003", "revise")                                                    # after, not in the loop
    loops = doc_paths(D).recipe / "loops"
    loops.mkdir()
    (loops / "l001.yaml").write_text(yaml.safe_dump({
        "loop": "l001", "doc": D, "start": "s003", "params": {"rounds": 1},
        "rounds": [{"round": 1, "incumbent": "s003", "score": {"step": "s004"}, "reviews": [{"step": "s005"}],
                    "candidates": {"A": {"step": "s006", "guard": {"step": "s007", "ok": False}}}}],
        "stopped": "no-winner", "incumbent": "s003", "runner_up": None, "calls": 5, "error": None}))
    state(current="s008")
    code, out, _ = run_view(capsys, D, "--ascii")
    assert code == 0
    loop = [ln for ln in out.splitlines() if "improve" in ln]
    assert len(loop) == 1 and "improve l001 x1" in loop[0] and "stopped: no-winner" in loop[0] and "(5)" in loop[0]
    for sid in ("s004", "s005", "s006", "s007"):
        assert sid not in out
    assert "s008 revise" in out
