"""0.6.2 G, your own voice: the voice a writing step uses is the voice picked for the document, else the person's
favorite, else the template's, else the workspace default. A template with `voice_locked: true` keeps its voice
whatever was picked. The step records which voice it used and where that came from (`voice_from`)."""
from __future__ import annotations

import pytest
import yaml

from dockitchen.engine import templates_lib as tl
from dockitchen.engine.cli import main
from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import list_steps

FAVORITE = "DOCKITCHEN_FAVORITE_VOICE"


def run(capsys, *argv):
    capsys.readouterr()
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out + out.err


@pytest.fixture
def ws(template_ws, monkeypatch):
    monkeypatch.delenv(FAVORITE, raising=False)
    for name in ("mine", "other"):
        d = template_ws["docs"] / "personas" / "writers" / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"{name} voice\n")
    return template_ws


def _lock(ws, template="post", locked=True):
    f = ws["docs"] / "templates" / template / "template.yaml"
    t = yaml.safe_load(f.read_text())
    t["voice_locked"] = locked
    f.write_text(yaml.safe_dump(t, sort_keys=False))


def _draft(capsys, doc, *extra):
    code, out = run(capsys, "add", doc, "draft", "--scope=document", "--body", "Draft it.", *extra)
    assert code == 0, out
    return [s for s in list_steps(doc) if s.action == "draft"][-1]


def _state(doc):
    return yaml.safe_load(doc_paths(doc).state_file.read_text()) or {}


def test_picked_voice_wins(ws, capsys, monkeypatch):
    from dockitchen.engine.cli import writer_choice, writer_for
    monkeypatch.setenv(FAVORITE, "writers/other")
    code, out = run(capsys, "new", "d1", "--template", "post", "--input", "title=T", "--voice", "writers/mine")
    assert code == 0, out
    assert _state("d1")["voice"] == "writers/mine" and _state("d1")["voice_from"] == "document"
    assert writer_for("d1") == "writers/mine"
    assert writer_choice("d1") == ("writers/mine", "document")
    st = _draft(capsys, "d1")
    assert st.persona == "writers/mine" and st.extra["voice_from"] == "document"


def test_favorite_when_nothing_picked(ws, capsys, monkeypatch):
    from dockitchen.engine.cli import writer_choice
    monkeypatch.setenv(FAVORITE, "writers/other")
    assert run(capsys, "new", "d2", "--template", "post", "--input", "title=T")[0] == 0
    assert writer_choice("d2") == ("writers/other", "favorite")
    monkeypatch.delenv(FAVORITE)        # the favorite is recorded when the document starts: someone else runs it on
    st = _draft(capsys, "d2")
    assert st.persona == "writers/other" and st.extra["voice_from"] == "favorite"


def test_template_voice_then_workspace_default(ws, capsys):
    from dockitchen.engine.cli import writer_choice
    (ws["root"] / "dockitchen.workspace.yaml").write_text(yaml.safe_dump({"defaults": {"voice": "writers/other"}}))
    assert run(capsys, "new", "d3", "--template", "post", "--input", "title=T")[0] == 0
    assert "voice" not in _state("d3")
    assert writer_choice("d3") == ("writers/house", "template")
    assert _draft(capsys, "d3").extra["voice_from"] == "template"
    f = ws["docs"] / "templates" / "notes" / "template.yaml"
    t = yaml.safe_load(f.read_text())
    del t["voice"]
    f.write_text(yaml.safe_dump(t, sort_keys=False))
    assert run(capsys, "new", "d4", "--template", "notes", "--input", "sources=x")[0] == 0
    assert writer_choice("d4") == ("writers/other", "workspace")


def test_a_favorite_that_is_gone_is_skipped(ws, capsys, monkeypatch):
    from dockitchen.engine.cli import writer_choice
    monkeypatch.setenv(FAVORITE, "writers/deleted")
    assert run(capsys, "new", "d5", "--template", "post", "--input", "title=T")[0] == 0
    assert writer_choice("d5") == ("writers/house", "template")


def test_unknown_picked_voice_is_refused(ws, capsys):
    code, out = run(capsys, "new", "d6", "--template", "post", "--input", "title=T", "--voice", "writers/nobody")
    assert code == 2 and "no voice writers/nobody" in out
    assert not doc_paths("d6").root.exists()


def test_locked_template_keeps_its_voice(ws, capsys, monkeypatch):
    from dockitchen.engine.cli import writer_choice
    _lock(ws)
    code, out = run(capsys, "new", "d7", "--template", "post", "--input", "title=T", "--voice", "writers/mine")
    assert code == 2 and "locks its voice" in out and "writers/house" in out
    assert not doc_paths("d7").root.exists()
    # picking the template's own voice is fine; a favorite is passed over without a word
    assert run(capsys, "new", "d8", "--template", "post", "--input", "title=T", "--voice", "writers/house")[0] == 0
    monkeypatch.setenv(FAVORITE, "writers/other")
    assert run(capsys, "new", "d9", "--template", "post", "--input", "title=T")[0] == 0
    assert writer_choice("d9") == ("writers/house", "locked")
    st = _draft(capsys, "d9")
    assert st.persona == "writers/house" and st.extra["voice_from"] == "locked"
    code, out = run(capsys, "add", "d9", "draft", "--scope=document", "--body", "x", "--voice", "writers/mine")
    assert code == 2 and "locks its voice" in out


def test_draft_picks_a_voice(ws, capsys):
    from dockitchen.engine.cli import writer_choice
    assert run(capsys, "new", "d10", "--template", "post", "--input", "title=T")[0] == 0
    st = _draft(capsys, "d10", "--voice", "writers/mine")
    assert st.persona == "writers/mine" and st.extra["voice_from"] == "document"
    assert writer_choice("d10") == ("writers/mine", "document")      # later writing steps keep it
    code, out = run(capsys, "add", "d10", "review", "--scope=document", "--voice", "writers/mine")
    assert code == 2 and "--voice" in out


def test_voice_locked_needs_a_voice(ws):
    errs = tl.validate({"name": "x", "label": "X", "version": 1, "voice_locked": True})
    assert any("voice_locked" in e for e in errs)
    assert not any("voice_locked" in e for e in tl.validate({"name": "x", "label": "X", "version": 1,
                                                               "voice": "writers/house", "voice_locked": True}))


def test_template_lock_in_snapshot_and_choices(ws, capsys):
    _lock(ws)
    assert run(capsys, "new", "d11", "--template", "post", "--input", "title=T")[0] == 0
    assert tl.read_snapshot("d11").voice_locked is True
    assert "writers/mine" in tl.voice_choices()
