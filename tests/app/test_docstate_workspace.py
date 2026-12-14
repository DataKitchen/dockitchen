"""Titles and last-step labels on the shared app workspace (`docs_by_state`)."""
from __future__ import annotations

import pytest

from dockitchen.app import docstate


@pytest.fixture
def in_ws(app_ws, monkeypatch):
    for k, v in app_ws.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(app_ws.root)
    return app_ws


def test_brief_only_title_skips_the_marker_comment(in_ws):
    s = docstate.state(in_ws.docs_by_state["brief-only"])
    assert s.key == "brief" and s.title == "Brief only"


def test_last_step_names_the_version_it_belongs_to(in_ws):
    d = in_ws.docs_by_state
    assert docstate.state(d["two-versions"]).last_step["label"] == "Step 2 · Revise (A)"
    assert docstate.state(d["draft-ready"]).last_step["label"] == "Step 1 · Draft"
