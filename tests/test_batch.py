"""Step 2.1, Task 11: `dockitchen batch <template> <inputs.csv|dir/> [--draft] [--yes]`. Every workspace is a tmp
fixture (conftest `template_ws`); the model is the fake backend."""
from __future__ import annotations

import json

from dockitchen.engine import templates_lib as tl
from dockitchen.engine.cli import main
from dockitchen.engine.steps import list_steps

DRAFT = "<text># A title\n\n## Intro\n\nSome words.\n\n## FAQ\n\nA question.</text>"


def run(capsys, *argv):
    capsys.readouterr()
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out + out.err


def csv_file(tmp_path, text: str):
    f = tmp_path / "rows.csv"
    f.write_text(text)
    return f


def made(ws) -> list[str]:
    return sorted(d.name for d in ws["docs"].iterdir() if (d / "recipe" / "seed.md").is_file())


def test_batch_plan_without_yes_creates_nothing(template_ws, tmp_path, capsys):
    f = csv_file(tmp_path, "title,audience\nFirst post,engineers\nSecond post,leaders\n")
    calls = tl.call_count(tl.load("post"))["total"]
    code, out = run(capsys, "batch", "post", f, "--draft")
    assert code == 0, out
    assert f"2 documents; {2 * calls} model calls" in out
    assert "nothing created; add --yes" in out
    assert made(template_ws) == []
    code, out = run(capsys, "batch", "post", f)
    assert "2 documents; 0 model calls" in out and made(template_ws) == []


def test_batch_creates_rows(template_ws, tmp_path, capsys):
    template_ws["responses"].write_text(json.dumps([DRAFT]))
    f = csv_file(tmp_path, "doc,title,audience\nfirst,First post,engineers\n,Second Post!,leaders\n")
    code, out = run(capsys, "batch", "post", f, "--draft", "--yes")
    assert code == 0, out
    assert made(template_ws) == ["first", "second-post"]
    for doc in ("first", "second-post"):
        assert tl.read_snapshot(doc).name == "post"
        drafts = [s for s in list_steps(doc) if s.action == "draft"]
        assert len(drafts) == 1
        from dockitchen.engine import store
        assert store.latest_run(doc, drafts[0].id) is not None
    seed = (template_ws["docs"] / "first" / "recipe" / "seed.md").read_text()
    assert "# First post" in seed and "A post for engineers." in seed


def test_batch_without_draft_makes_no_steps(template_ws, tmp_path, capsys):
    f = csv_file(tmp_path, "title\nOnly one\n")
    code, out = run(capsys, "batch", "post", f, "--yes")
    assert code == 0, out
    assert made(template_ws) == ["only-one"] and list_steps("only-one") == []


def test_batch_bad_row_continues_exit1(template_ws, tmp_path, capsys):
    f = csv_file(tmp_path, "doc,title\nfirst,First post\nsecond,\nthird,Third post\n")
    code, out = run(capsys, "batch", "post", f, "--yes")
    assert code == 1, out
    assert made(template_ws) == ["first", "third"]
    assert "second" in out and "failed" in out
    assert "2 done, 1 failed" in out


def test_batch_duplicate_names_refused_first(template_ws, tmp_path, capsys):
    f = csv_file(tmp_path, "title\nSame title\nSame title\n")
    code, out = run(capsys, "batch", "post", f, "--yes")
    assert code == 2 and "same-title" in out and made(template_ws) == []
    assert run(capsys, "new", "taken", "--template", "post", "--input", "title=T")[0] == 0
    f = csv_file(tmp_path, "doc,title\nfresh,Fresh\ntaken,Taken\n")
    code, out = run(capsys, "batch", "post", f, "--yes")
    assert code == 2 and "taken" in out and "already exists" in out
    assert made(template_ws) == ["taken"]


def test_batch_dir_sources(template_ws, tmp_path, capsys):
    d = tmp_path / "calls"
    d.mkdir()
    (d / "Call One.txt").write_text("We talked about pipelines.\n")
    (d / "call-two.md").write_text("We talked about tests.\n")
    (d / ".hidden").write_text("skip me\n")
    code, out = run(capsys, "batch", "notes", d)
    assert "2 documents; 0 model calls" in out
    code, out = run(capsys, "batch", "notes", d, "--yes")
    assert code == 0, out
    assert made(template_ws) == ["call-one", "call-two"]
    seed = (template_ws["docs"] / "call-one" / "recipe" / "seed.md").read_text()
    assert "We talked about pipelines." in seed
    code, out = run(capsys, "batch", "post", d)
    assert code == 2 and "sources" in out
