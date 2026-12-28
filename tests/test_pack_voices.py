"""0.7 fix: an installed pack's voice (`<pack>:writers/<name>`, identity.VOICE_RE) can be picked for a document:
`new --voice`, `add draft --voice`, a favorite voice, MCP `new_document`, the New document page (POST
/api/templates/<name>/start) and a branch version's voice in the app. The draft is written in that voice, read from the
document's own snapshot once picked (a pack removed later changes nothing). An unknown voice, or a voice of a pack that
isn't installed, is still refused, and says why."""
from __future__ import annotations

import pytest
import yaml

from dockitchen import mcp_tools, packs
from dockitchen.engine import runner
from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import list_steps
from dockitchen.packs import fetch
from test_packs import DRAFT, _call, gitcfg, seo_ws  # noqa: F401 - the seo pack fixtures

VOICE = "seo:writers/plain"
VOICE_TEXT = "Write plainly, for search."
FAVORITE = "DOCKITCHEN_FAVORITE_VOICE"


@pytest.fixture
def ws(seo_ws, monkeypatch):  # noqa: F811 - the imported fixture
    monkeypatch.delenv(FAVORITE, raising=False)
    return seo_ws


def _state(doc) -> dict:
    return yaml.safe_load(doc_paths(doc).state_file.read_text()) or {}


def _new(capsys, ws, doc, *extra):
    return _call(capsys, ws, "new", doc, "--template", "post", "--input", "title=A title", *extra)


def _draft_in_voice(capsys, ws, doc, *extra):
    """Add the document's draft and run it: the draft step, and the prompt it was written with."""
    code, out = _call(capsys, ws, "add", doc, "draft", "--scope=document", "--body", "Draft it.", *extra)
    assert code == 0, out
    st = [s for s in list_steps(doc) if s.action == "draft"][-1]
    code, out = _call(capsys, ws, "run", doc, st.id, "--no-review", "--no-steps", responses=[f"<text>{DRAFT}</text>"])
    assert code == 0, out
    return st, (runner.latest_run(doc, st.id) / "prompt.md").read_text()


def test_new_takes_a_pack_voice_and_the_draft_is_written_in_it(ws, capsys):
    code, out = _new(capsys, ws, "d1", "--voice", VOICE)
    assert code == 0, out
    assert _state("d1")["voice"] == VOICE and _state("d1")["voice_from"] == "document"
    # picked is pinned: the voice is in the document's snapshot from the start
    snap = doc_paths("d1").root / "recipe" / "packs" / "seo" / "personas" / "writers" / "plain" / "SKILL.md"
    assert snap.read_text() == VOICE_TEXT + "\n"
    st, prompt = _draft_in_voice(capsys, ws, "d1")
    assert st.persona == VOICE and st.extra["voice_from"] == "document"
    assert VOICE_TEXT in prompt


def test_a_pack_voice_is_read_from_the_snapshot_after_the_pack_goes(ws, capsys):
    code, out = _new(capsys, ws, "d2", "--voice", VOICE)
    assert code == 0, out
    packs.remove("seo", by="Test Person")
    fetch.rmtree(fetch.cache_root() / "seo")
    st, prompt = _draft_in_voice(capsys, ws, "d2", "--voice", VOICE)   # the snapshot still has it: picked again
    assert st.persona == VOICE and VOICE_TEXT in prompt
    code, out = _new(capsys, ws, "d2b", "--voice", VOICE)               # a new document has no snapshot: refused
    assert code == 2 and "pack seo is not installed" in out


def test_add_draft_takes_a_pack_voice(ws, capsys):
    code, out = _new(capsys, ws, "d3")
    assert code == 0, out
    st, prompt = _draft_in_voice(capsys, ws, "d3", "--voice", VOICE)
    assert st.persona == VOICE and st.extra["voice_from"] == "document"
    assert _state("d3")["voice"] == VOICE and VOICE_TEXT in prompt


def test_a_favorite_pack_voice_applies(ws, capsys, monkeypatch):
    monkeypatch.setenv(FAVORITE, VOICE)
    code, out = _new(capsys, ws, "d4")
    assert code == 0, out
    assert _state("d4")["voice"] == VOICE and _state("d4")["voice_from"] == "favorite"
    st, prompt = _draft_in_voice(capsys, ws, "d4")
    assert st.persona == VOICE and st.extra["voice_from"] == "favorite" and VOICE_TEXT in prompt


@pytest.mark.parametrize("voice, says", [
    ("seo:writers/nobody", "no voice seo:writers/nobody"),
    ("legal:writers/plain", "pack legal is not installed"),
    ("writers/nobody", "no voice writers/nobody"),
    ("seo:plain", "no voice seo:plain"),
])
def test_unknown_voices_are_still_refused(ws, capsys, voice, says):
    code, out = _new(capsys, ws, "d5", "--voice", voice)
    assert code == 2 and says in out, out
    assert not doc_paths("d5").root.exists()
    assert _new(capsys, ws, "d6")[0] == 0
    code, out = _call(capsys, ws, "add", "d6", "draft", "--scope=document", "--body", "x", "--voice", voice)
    assert code == 2 and says in out, out


def test_mcp_new_document_takes_a_pack_voice(ws, capsys):
    out = mcp_tools.call("new_document", {"doc": "by-mcp", "template": "post", "inputs": {"title": "M"},
                                          "voice": VOICE}, ws["root"])["structuredContent"]
    assert "error" not in out, out
    assert _state("by-mcp")["voice"] == VOICE
    st, prompt = _draft_in_voice(capsys, ws, "by-mcp")
    assert st.persona == VOICE and VOICE_TEXT in prompt
    out = mcp_tools.call("new_document", {"doc": "by-mcp-2", "template": "post", "inputs": {"title": "M"},
                                          "voice": "legal:writers/plain"}, ws["root"])["structuredContent"]
    assert "pack legal is not installed" in str(out.get("error")), out


def test_new_document_page_and_branch_take_a_pack_voice(ws, capsys):
    from app.http import get, post, running
    with running(ws["root"]) as app:
        assert VOICE in {v["name"] for v in get(app, "/api/me/voice").json()["voices"]}
        r = post(app, "/api/templates/post/start", {"inputs": {"title": "Page"}, "voice": VOICE})
        assert r.status == 200, r.body
        doc = r.json()["doc"]
        assert _state(doc)["voice"] == VOICE
        r = post(app, "/api/templates/post/start", {"inputs": {"title": "Page 2"}, "voice": "legal:writers/plain"})
        assert r.status == 400 and "pack legal is not installed" in r.json()["error"], r.body
        st, _ = _draft_in_voice(capsys, ws, doc)
        body = {"step": st.id, "then": "none", "yes": False,
                "versions": [{"name": "short", "instruction": "Make it short.", "voice": VOICE},
                             {"name": "long", "instruction": "Make it long."}]}
        r = post(app, f"/api/docs/{doc}/branch", body)
        assert r.status == 200, r.body
