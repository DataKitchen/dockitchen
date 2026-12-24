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


def test_add_persona_respects_the_lock(ws, capsys):
    """0.6.2 review: `add --persona` on a writing step is the voice too, and a locked template refuses another."""
    _lock(ws)
    assert run(capsys, "new", "d12", "--template", "post", "--input", "title=T")[0] == 0
    code, out = run(capsys, "add", "d12", "draft", "--scope=document", "--body", "x", "--persona", "writers/mine")
    assert code == 2 and "locks its voice" in out
    assert not [s for s in list_steps("d12") if s.action == "draft"]
    st = _draft(capsys, "d12", "--persona", "writers/house")
    assert st.persona == "writers/house"


def test_a_version_voice_respects_the_lock(ws, capsys):
    """0.6.2 review: a branch's version voice becomes its writer, so a locked template refuses another at plan time."""
    from dockitchen.engine import branches
    _lock(ws)
    assert run(capsys, "new", "d13", "--template", "post", "--input", "title=T")[0] == 0
    vs = [branches.Version("short", "", "Make it short.", voice="writers/mine"),
          branches.Version("long", "", "Make it long.")]
    with pytest.raises(ValueError, match="locks its voice"):
        branches.plan_branch("d13", "seed", vs)
    ok = [branches.Version("short", "", "Make it short.", voice="writers/house"), vs[1]]
    assert branches.plan_branch("d13", "seed", ok).versions[0].voice == "writers/house"      # the lock's own voice


def test_a_draft_that_does_not_save_records_no_voice(ws, capsys):
    """0.6.2 review: `add draft --voice` writes the voice to state.yaml only once its step is saved."""
    assert run(capsys, "new", "d14", "--template", "post", "--input", "title=T")[0] == 0
    code, out = run(capsys, "add", "d14", "draft", "--scope=paragraph", "--body", "x", "--voice", "writers/mine")
    assert code != 0, out
    assert "voice" not in _state("d14")
