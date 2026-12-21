"""Step 2.4, Task 2: every step-making command ends with `step <id>: <folder>` (Design call 3), its `--json` object
carries `doc`, `step` and `path`, and the two internal callers that read a command's output read its `--json`."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import jsonschema
import pytest
import yaml

import json_cases
from dockitchen.cli import main
from dockitchen.engine import stepcmd

DRAFT = "# A title\n\n## Intro\n\nSome words.\n\n## FAQ\n\nA question.\n"
SCHEMAS = Path(__file__).resolve().parents[1] / "src" / "dockitchen" / "schemas" / "json"


@pytest.fixture
def ws(template_ws, monkeypatch):
    """template_ws with the old `s001` step ids (as engine_env's), so a step line is known in advance."""
    from dockitchen.engine import ids

    def step_id(doc, user=None, now=None):
        nums = [k[1] for k in map(ids.order_key, ids._taken(doc)) if k[0] == 0]
        return f"s{max(nums, default=0) + 1:03d}"
    monkeypatch.setattr(ids, "new_step_id", step_id)
    return template_ws


def call(capsys, ws, *args, responses=None):
    ws["responses"].write_text(json.dumps(responses or []))
    capsys.readouterr()
    code = main([str(a) for a in args])
    out = capsys.readouterr()
    return code, out.out, out.err


def step_lines(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.startswith("step ")]


def last(text: str) -> str:
    return text.rstrip("\n").splitlines()[-1]


def new_demo(capsys, ws):
    code, out, err = call(capsys, ws, "new", "demo", "--template", "post", "--input", "title=A title")
    assert code == 0, out + err
    return out


def drafted(capsys, ws):
    new_demo(capsys, ws)
    assert call(capsys, ws, "add", "demo", "draft", "--body", "Draft it.")[0] == 0
    code, out, err = call(capsys, ws, "run", "demo", "s001", "--no-review", "--no-steps",
                          responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err


def test_new_step_seed_line(capsys, ws):
    assert last(new_demo(capsys, ws)) == "step seed: docs/demo/recipe"


def test_add_prints_path_then_step_line(capsys, ws):
    from dockitchen.engine.steps import list_steps
    new_demo(capsys, ws)
    code, out, _ = call(capsys, ws, "add", "demo", "draft", "--body", "Draft it.")
    lines = out.rstrip("\n").splitlines()
    assert code == 0
    assert lines[-2] == str(list_steps("demo")[0].path)
    assert lines[-1] == "step s001: docs/demo/build/s001"


def test_run_ends_with_step_line(capsys, ws):
    drafted(capsys, ws)
    assert call(capsys, ws, "add", "demo", "revise", "--body", "Shorter.")[0] == 0
    code, out, err = call(capsys, ws, "run", "demo", "s002", responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    assert last(out) == "step s002: docs/demo/build/s002"
    assert not step_lines(err)


def test_run_chain_links_the_current_step(capsys, ws, monkeypatch):
    """A draft with its review round: draft s001, review s002, the meta-reviewer's picks applied as s003. The line
    names s003, the step that is current after the command."""
    from dockitchen import meta_review
    from dockitchen.engine.steps import get_current, list_steps
    monkeypatch.setenv("WRITER_AUTO_REVIEW", "1")
    monkeypatch.setattr(meta_review, "pick", lambda doc, review, backend=None: (
        ["1. [high] The intro is thin."], "one point"))
    new_demo(capsys, ws)
    assert call(capsys, ws, "add", "demo", "draft", "--body", "Draft it.")[0] == 0
    code, out, err = call(capsys, ws, "run", "demo", "s001", "--no-steps", responses=[
        f"<text>{DRAFT}</text>", "<text>\n1. [high] The intro is thin.\n</text>", f"<text>{DRAFT}</text>"])
    assert code == 0, out + err
    assert [s.action for s in list_steps("demo")] == ["draft", "review", "apply-review"]
    assert get_current("demo") == "s003"
    assert last(out) == "step s003: docs/demo/build/s003"
    assert step_lines(out) == ["step s003: docs/demo/build/s003"]       # one line, from the outermost command
    root = ws["docs"] / "demo"                    # never in a recorded file (prompt.md, call.md, document.md, ...)
    for f in [*(root / "recipe").rglob("*"), *(root / "build").rglob("*")]:
        if f.is_file():
            assert not step_lines(f.read_text(errors="replace")), f


def test_stop_still_prints_the_step_line(capsys, ws):
    drafted(capsys, ws)
    assert call(capsys, ws, "add", "demo", "revise", "--body", "Shorter.")[0] == 0
    code, out, _ = call(capsys, ws, "run", "demo", "s002", responses=["no text tags at all"])
    assert code == 1
    assert "STOP s002" in out
    assert last(out) == "step s002: docs/demo/build/s002"


def test_error_prints_no_step_line(capsys, ws):
    new_demo(capsys, ws)
    code, out, err = call(capsys, ws, "run", "demo", "s009")
    assert code == 2 and "no step s009" in out
    assert not step_lines(out + err)
    code, out, err = call(capsys, ws, "new", "demo", "--template", "post", "--input", "title=Again")
    assert code == 2 and "already exists" in out and not step_lines(out + err)


def test_step_folder_outside_root_is_absolute(capsys, ws, tmp_path, monkeypatch):
    from dockitchen.engine.stepcmd import step_folder
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.setenv("WRITER_DOCS", str(outside))
    code, out, err = call(capsys, ws, "new", "demo")
    assert code == 0, out + err
    assert last(out) == f"step seed: {(outside / 'demo' / 'recipe').resolve().as_posix()}"
    folder = step_folder("demo", "s004")
    assert Path(folder).is_absolute()
    assert Path(folder) == (outside / "demo" / "build" / "s004").resolve()


def test_delete_puts_deleted_and_prints_no_line(capsys, ws):
    new_demo(capsys, ws)
    code, out, _ = call(capsys, ws, "delete", "demo")              # the plan only: the document stays
    assert code == 0 and last(out) == "step seed: docs/demo/recipe"
    code, out, _ = call(capsys, ws, "delete", "demo", "--yes")
    assert code == 0 and not step_lines(out)


def test_batch_links_its_one_document(capsys, ws, tmp_path):
    rows = tmp_path / "rows.csv"
    rows.write_text("doc,title\nbeta,Beta\n")
    code, out, _ = call(capsys, ws, "batch", "post", rows, "--yes")
    assert code == 0 and last(out) == "step seed: docs/beta/recipe"
    assert step_lines(out) == ["step seed: docs/beta/recipe"]       # the nested `new` prints no line of its own
    rows.write_text("doc,title\ngamma,Gamma\ndelta,Delta\n")
    code, out, _ = call(capsys, ws, "batch", "post", rows, "--yes")
    assert code == 0 and not step_lines(out)                        # two documents: no one step to link


# -- --json ----------------------------------------------------------------------------------------------------------

STEP_CASES = sorted(stepcmd.STEP_MAKING.keys() - {"publish"}) + sorted(json_cases.PUBLISH_FORMS)


@pytest.mark.parametrize("name", STEP_CASES)
def test_step_json_keys(tmp_path, name):
    f = json_cases.build(tmp_path)
    argv = {**json_cases.CASES, **json_cases.PUBLISH_FORMS}[name](f)
    code, out, err = json_cases.run_json(argv, f.env, f.root)
    assert code in (0, 1), out + err
    obj = json.loads(out)
    schema = json.loads((SCHEMAS / f"{name.split()[0] if name in json_cases.PUBLISH_FORMS else name.replace(' ', '-')}.json").read_text())
    jsonschema.validate(obj, schema)
    if name == "delete":
        assert obj["deleted"] is True and "step" not in obj
        return
    if name == "template backfill":                 # any number of documents (--plan: none), so no one step line
        assert obj["csv"] and "step" not in obj and "path" not in obj
        return
    if name == "batch":
        assert obj["created"] == ["beta"]
    assert obj["lines"][-1] == f"step {obj['step']}: {obj['path']}"
    assert not Path(obj["path"]).is_absolute() and obj["path"].startswith("docs/")
    if name.startswith("publish"):
        assert obj["record"]["path"] and obj["target"]


def test_add_and_publish_reads_json(tmp_path):
    """A queued publish (publish --pending runs `add ... --json` and `publish <doc> <step> --json` as subprocesses)
    records the step, `path` and `copied` as before; the step line is in no request file."""
    from dockitchen.engine.ids import is_step_id
    f = json_cases.build(tmp_path)
    json_cases.add_page_destination(f)
    code, out, err = json_cases.run_json(["publish-queue", "request", json_cases.DOC, "page", "--by", "pat"], f.env,
                                         f.root)
    assert code == 0, out + err
    code, out, err = json_cases.run_json(["publish", "--pending", "--no-pull", "--no-push", "--json"], f.env, f.root)
    assert code == 1, out + err                                     # the fixture's `blog` request fails (no site_draft)
    by_target = {r["target"]: r for r in json.loads(out)}
    page = by_target["page"]
    assert page["status"] == "done", page
    assert page["path"] == "out/alpha.md" and (f.root / "out" / "alpha.md").is_file()
    assert page["copied"] == [] and page["webp_note"] is None and page["overwrote"] is None
    assert is_step_id(page["step"])
    blog = by_target["blog"]
    assert blog["status"] == "failed" and blog["error"].startswith("error: publish s") and "{" not in blog["error"]
    for req in (f.docs / json_cases.DOC / "publish_requests").glob("*.yaml"):
        assert not any(ln.startswith("step ") for ln in req.read_text().splitlines())


def test_add_and_publish_failure_says_why(tmp_path, monkeypatch):
    from dockitchen import publish_queue
    f = json_cases.build(tmp_path)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    out = publish_queue._add_and_publish(json_cases.DOC, "no-such-publisher", {}, "s001", dict(os.environ),
                                         {"file": None})
    assert out["status"] == "failed" and "error: " in out["error"] and "{" not in out["error"]


def test_live_case_reads_add_json(ws, monkeypatch, tmp_path):
    """`test --live` adds the draft step with `add --json` and runs the step named by its `step` key."""
    from dockitchen.engine import template_tests as tt
    seen = []
    real = tt._dockitchen_json

    def spy(copy, rel, tmp, *argv):
        ok, obj, out = real(copy, rel, tmp, *argv)
        seen.append((argv[0], ok, obj))
        return ok, obj, out
    monkeypatch.setattr(tt, "_dockitchen_json", spy)
    case = ws["docs"] / "templates" / "post" / "tests" / "one"
    case.mkdir(parents=True)
    (case / "inputs.yaml").write_text("title: A title\n")
    (case / "approved.md").write_text(DRAFT)
    (case / "case.yaml").write_text("draft_note: Draft it.\n")
    ws["responses"].write_text(json.dumps([f"<text>{DRAFT}</text>", "<text>\nNo changes needed.\n</text>"]))
    r = tt.live_case("post", case, tmp_path / "live")
    assert r.error is None, r.error
    assert r.draft.strip() == DRAFT.strip()
    assert [(cmd, ok) for cmd, ok, _ in seen] == [("new", True), ("add", True), ("run", True)]
    added, ran = seen[1][2], seen[2][2]
    assert added["step"] and added["path"].endswith(f"/build/{added['step']}")
    assert ran["path"] == f"{ran['path'].rsplit('/', 1)[0]}/{ran['step']}"   # run's step: current after its review


def test_live_case_error_tail_has_no_step_line(ws, tmp_path):
    """A draft that stops (exit 1) is reported with the STOP line at the end of its tail, not the step line."""
    from dockitchen.engine import template_tests as tt
    case = ws["docs"] / "templates" / "post" / "tests" / "one"
    case.mkdir(parents=True)
    (case / "inputs.yaml").write_text("title: A title\n")
    (case / "approved.md").write_text(DRAFT)
    (case / "case.yaml").write_text("draft_note: Draft it.\n")
    ws["responses"].write_text(json.dumps(["no text tags at all"]))
    r = tt.live_case("post", case, tmp_path / "live")
    assert r.error.startswith("run: ") and "STOP" in r.error
    assert "step s" not in r.error.split("STOP", 1)[1]              # the STOP ends the tail


# -- fix round 1 -------------------------------------------------------------------------------------------------------

BAD_ROWS = "doc,title\nbeta,Beta\ngamma,\nzeta,Zeta\n"          # gamma lacks its required title


@pytest.mark.parametrize("as_json", [False, True])
def test_batch_bad_middle_row_same_with_and_without_json(tmp_path, as_json):
    """A row that fails inside batch is reported and the batch carries on, with --json exactly as without it."""
    f = json_cases.build(tmp_path)
    rows = tmp_path / "rows.csv"
    rows.write_text(BAD_ROWS)
    code, out, err = json_cases.run_json(["batch", "post", rows, "--yes", *(["--json"] if as_json else [])],
                                         f.env, f.root)
    assert code == 1, out + err
    made = sorted(d.name for d in f.docs.iterdir() if (d / "state.yaml").exists())
    assert made == ["alpha", "beta", "zeta"]
    text = "\n".join(json.loads(out)["lines"]) if as_json else out
    assert "2 done, 1 failed: gamma" in text
    if as_json:
        obj = json.loads(out)
        jsonschema.validate(obj, json.loads((SCHEMAS / "batch.json").read_text()))
        assert obj["created"] == ["beta", "zeta"] and obj["failed"] == ["gamma"]


FAIL_SCRIPT = """import sys
sys.stdin.read()
for n in range(5):
    print(f"line {n}", file=sys.stderr)
print("Fatal: the real reason", file=sys.stderr)
sys.exit(3)
"""


def test_queued_publish_records_the_whole_error(tmp_path):
    """A publisher's multi-line error (the command publisher's `exited N: <stderr tail>`) is recorded whole in the
    request result, as before 0.1.0, not cut to the error object's first line."""
    f = json_cases.build(tmp_path)
    script = tmp_path / "fail.py"
    script.write_text(FAIL_SCRIPT)
    dest = {"name": "hook", "label": "Hook", "runs": "server-queue", "how": "command",
            "settings": {"argv": [sys.executable, str(script)]}}
    (f.root / "org" / "destinations" / "hook.yaml").write_text(yaml.safe_dump(dest, sort_keys=False))
    code, out, err = json_cases.run_json(["publish", json_cases.DOC, "--to", "hook", "--json"], f.env, f.root)
    assert code == 1, out + err
    rec = json.loads(out)["record"]
    assert rec["status"] == "failed"
    assert "exited 3: line 0" in rec["error"] and rec["error"].rstrip().endswith("Fatal: the real reason")


def test_json_error_object_stays_one_sentence_and_stderr_has_it_all(tmp_path):
    f = json_cases.build(tmp_path)
    code, out, err = json_cases.run_json(["status", "nosuch", "--json"], f.env, f.root)
    obj = json.loads(out)
    assert code == 2 and set(obj) == {"error", "code"} and "\n" not in obj["error"]
    assert err.rstrip().splitlines()[-1] == f"error: {obj['error']}"


def test_finish_failure_is_a_warning_not_an_exit_code(capsys, ws, monkeypatch):
    from dockitchen.engine import stepcmd as sc

    def boom(doc, step):
        raise OSError("disk gone")
    new_demo(capsys, ws)
    monkeypatch.setattr(sc, "step_folder", boom)
    code, out, err = call(capsys, ws, "add", "demo", "draft", "--body", "Draft it.")
    assert code == 0 and not step_lines(out)
    assert "warning: no step line: OSError: disk gone" in err
