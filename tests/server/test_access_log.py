"""Task 19: what the access log (uvicorn's, and the nginx example's) may not carry: query strings, the preview
capability, a bearer token."""
import logging
import shutil
import time
from pathlib import Path

import pytest
import httpx

from .harness import serving

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def served_with_logs(request, tmp_path):
    ws = request.getfixturevalue("_served_ws")
    root = tmp_path / "ws"
    shutil.copytree(ws.root, root, symlinks=True)
    lines: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    handler = Grab()
    access = logging.getLogger("uvicorn.access")
    try:
        with serving(tmp_path, root, log_level="info") as info:
            access.addHandler(handler)      # after uvicorn's logging setup, which replaces a logger's handlers
            info["lines"] = lines
            yield info
    finally:
        access.removeHandler(handler)


def _hit(info, path, headers=None):
    httpx.get(info["url"] + path, headers=headers or {}, timeout=10, follow_redirects=False)


def _logs(info) -> str:
    time.sleep(0.3)                     # uvicorn logs the line just after it sends the response
    return "\n".join(info["lines"])


def test_access_log_drops_oauth_query(served_with_logs):
    _hit(served_with_logs, "/oauth/authorize?code=abc&state=xyz")
    assert "abc" not in _logs(served_with_logs) and "/oauth/authorize" in _logs(served_with_logs)


def test_access_log_redacts_preview_capability(served_with_logs):
    _hit(served_with_logs, "/preview/c/CAPVALUE123/index.html")
    logs = _logs(served_with_logs)
    assert "CAPVALUE123" not in logs and "/preview/c/***/index.html" in logs


def test_access_log_never_has_bearer_token(served_with_logs):
    _hit(served_with_logs, "/mcp", headers={"Authorization": "Bearer dkp_TOKEN"})
    assert "dkp_TOKEN" not in _logs(served_with_logs)


def test_nginx_docs_log_no_query_and_no_capability():
    t = (ROOT / "docs" / "server" / "install.md").read_text()
    assert "log_format dockitchen" in t and "$request " not in t and "$args" not in t and "$dk_uri" in t
