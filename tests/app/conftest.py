"""Fixtures for the app's tests: one workspace with a document in each state (`app_ws`), and the browser fixtures
(`page`, `proc`). A machine without Playwright or Chromium skips the browser tests."""
from __future__ import annotations

import pytest

from .browser import _chromium, page, proc  # noqa: F401 - fixtures
from .workspace import build_app_ws


@pytest.fixture(scope="session")
def app_ws(tmp_path_factory):
    return build_app_ws(tmp_path_factory.mktemp("appws"))
