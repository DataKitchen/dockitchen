"""0.0.9: meta-review honours the configured backend; a fresh workspace has no canvases and no docs yet."""
import json
import os
import stat

import yaml

from test_check_replay import DOC, META, recorded  # noqa: F401  (recorded is a fixture)


def _claude_stub(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "claude-was-called"
    stub = bin_dir / "claude"
    stub.write_text(f"#!/bin/sh\ntouch {marker}\nexit 97\n")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return marker


def test_meta_review_uses_the_fake_backend_not_claude(recorded, tmp_path, monkeypatch, capsys):  # noqa: F811
    from dockitchen import meta_review
    from dockitchen.engine.steps import list_steps
    marker = _claude_stub(tmp_path, monkeypatch)
    review = next(s.id for s in list_steps(DOC) if s.action == "review")
    (tmp_path / "responses.json").write_text(json.dumps([META]))
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(tmp_path / "responses.json"))
    assert meta_review.main([DOC, review]) == 0
    assert not marker.exists()
    assert "1 points picked" in capsys.readouterr().out


def _bare(tmp_path, monkeypatch, docs=False):
    from dockitchen import workspace
    root = tmp_path / "fresh"
    root.mkdir()
    (root / workspace.FILE).write_text(yaml.safe_dump({"defaults": {"voice": "writers/x"}}))
    if docs:
        (root / "docs").mkdir()
    monkeypatch.setenv("DOCKITCHEN_WORKSPACE", str(root))
    monkeypatch.delenv("WRITER_DOCS", raising=False)
    workspace._load.cache_clear()
    return root


def test_library_build_without_a_state_folder(tmp_path, monkeypatch):
    from dockitchen import library, workspace
    root = _bare(tmp_path, monkeypatch, docs=True)
    assert not (root / ".dockitchen").exists()
    library.build()                       # no flow_canvases.json: no canvases yet
    assert isinstance(library.stale(), bool)
    workspace._load.cache_clear()


def test_template_list_without_a_docs_folder(tmp_path, monkeypatch, capsys):
    from dockitchen import workspace
    from dockitchen.engine.cli import main
    root = _bare(tmp_path, monkeypatch)
    assert not (root / "docs").exists()
    assert main(["template", "list"]) == 0
    assert "Traceback" not in capsys.readouterr().err
    workspace._load.cache_clear()


def test_no_canvas_warning_in_a_fresh_workspace(recorded, capsys):  # noqa: F811
    """A clone of a workspace with documents has no .dockitchen/flow_canvases.json yet: the Library build and a
    delete dry run read it as "no canvases" instead of failing on the missing file."""
    from dockitchen import library
    from dockitchen.engine.cli import main
    (recorded / ".dockitchen" / "flow_canvases.json").unlink(missing_ok=True)
    capsys.readouterr()
    library.build()
    assert DOC in {r["doc"] for r in json.loads((library._out() / "data.json").read_text())["docs"]}
    assert main(["delete", DOC]) == 0                 # no --yes: says what it would delete, deletes nothing
    out, err = capsys.readouterr()
    assert "would delete" in out and (recorded / "docs" / DOC).is_dir()
    assert "flow_canvases" not in err and "No such file" not in err and "Traceback" not in err
