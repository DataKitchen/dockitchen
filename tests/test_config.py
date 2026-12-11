
from dockitchen.engine.config import doc_paths, docs_root
import pytest

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)


def test_docs_root_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))
    assert docs_root() == tmp_path


def test_doc_paths_layout(monkeypatch, tmp_path):
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))
    p = doc_paths("ten-minute-profiling")
    assert p.seed == tmp_path / "ten-minute-profiling/recipe/seed.md"
    assert p.steps_dir == tmp_path / "ten-minute-profiling/recipe/steps"
    assert p.build == tmp_path / "ten-minute-profiling/build"
    assert p.state_file == tmp_path / "ten-minute-profiling/state.yaml"
    (tmp_path / "ten-minute-profiling").mkdir()
    (tmp_path / "ten-minute-profiling/writer.yaml").write_text("")     # not migrated yet: read the old name
    assert doc_paths("ten-minute-profiling").state_file == tmp_path / "ten-minute-profiling/writer.yaml"
