import shutil

import pytest

from dockitchen.engine.config import docs_root
from dockitchen.engine.personas import load_persona, run_check
from engine_helpers import PERSONAS

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)

REPO_WRITING = PERSONAS.parent      # tests/fixtures: its personas/ are the neutral ones


@pytest.fixture(autouse=True)
def real_personas(monkeypatch):
    monkeypatch.setenv("WRITER_DOCS", str(REPO_WRITING))


@pytest.fixture
def tmp_personas(monkeypatch, tmp_path):
    shutil.copytree(REPO_WRITING / "personas", tmp_path / "personas")
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))
    return docs_root() / "personas"


def test_writer_persona_includes_true_stories():
    p = load_persona("writers/acme-writer")
    stories = (REPO_WRITING / "personas/writers/acme-writer/references/true-stories.md").read_text()
    assert p.kind == "writer"
    assert "\n# references/true-stories.md\n" in p.text
    assert stories in p.text
    assert p.check_script is not None and p.check_script.name == "check.py"


def test_reviewer_persona_loads_and_hashes():
    p = load_persona("reviewers/skeptical-data-engineer")
    assert p.kind == "reviewer" and len(p.hash) == 12
    assert p.check_script is None


def test_illustrator_persona_loads():
    p = load_persona("illustrators/acme-brand")
    assert p.kind == "illustrator" and "#1F5FBF" in p.text


def test_unknown_ref_names_path():
    with pytest.raises(FileNotFoundError, match="nope"):
        load_persona("reviewers/nope")


def test_hash_changes_when_file_changes(tmp_personas):
    before = load_persona("reviewers/writing-editor")
    f = tmp_personas / "reviewers/writing-editor.md"
    f.write_text(f.read_text() + "\nExtra.\n")
    after = load_persona("reviewers/writing-editor")
    assert after.hash != before.hash


def test_run_check_flags_em_dash():
    ok, report = run_check(load_persona("writers/acme-writer"), "A — B")
    assert not ok and "em dash" in report.lower()


def test_run_check_passes_clean_text():
    ok, _ = run_check(load_persona("writers/acme-writer"), "We ran the tests. They passed.\n")
    assert ok


def test_run_check_without_script():
    assert run_check(load_persona("reviewers/writing-editor"), "x") == (True, "no check script")


# ---- Step 2.2b Task 11: a voice's reference files come from the workspace's `voice_references` --------------------

def _house_voice(tmp_workspace, **keys):
    root = tmp_workspace(**keys)
    folder = root / "personas" / "writers" / "house"
    (folder / "references").mkdir(parents=True)
    (folder / "SKILL.md").write_text("# House voice\n\nWrite plainly.\n")
    (folder / "references" / "true-stories.md").write_text("Story one.\nStory two.\n")
    return folder


def test_voice_references_text_is_byte_identical(tmp_workspace, monkeypatch):
    """Replay: with `voice_references: [references/true-stories.md]` the writer text and hash are 2.2a's (the hash
    pinned from the 2.2a code on these exact bytes)."""
    monkeypatch.delenv("WRITER_DOCS")
    _house_voice(tmp_workspace, voice_references=["references/true-stories.md"])
    p = load_persona("writers/house")
    assert p.text == "# House voice\n\nWrite plainly.\n\n\n# references/true-stories.md\nStory one.\nStory two.\n"
    assert p.hash == "4c994b81da02"


def test_no_voice_references_no_appended_files(tmp_workspace, monkeypatch):
    monkeypatch.delenv("WRITER_DOCS")
    _house_voice(tmp_workspace)
    assert load_persona("writers/house").text == "# House voice\n\nWrite plainly.\n"


def test_voice_references_in_order_missing_skipped(tmp_workspace, monkeypatch):
    monkeypatch.delenv("WRITER_DOCS")
    folder = _house_voice(tmp_workspace, voice_references=["notes.md", "gone.md", "references/true-stories.md"])
    (folder / "notes.md").write_text("N\n")
    assert load_persona("writers/house").text == ("# House voice\n\nWrite plainly.\n\n\n# notes.md\nN\n"
                                                   "\n\n# references/true-stories.md\nStory one.\nStory two.\n")
