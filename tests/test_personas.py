"""Persona lookup in a sandbox (engine/personas.py)."""
import pytest

from dockitchen.engine.personas import load_persona


def test_unknown_ref_names_path(monkeypatch, tmp_path):
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))   # a sandbox with no personas/
    with pytest.raises(FileNotFoundError, match="nope"):
        load_persona("reviewers/nope")
