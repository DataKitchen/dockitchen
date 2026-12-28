"""The ghost destination against a real Ghost 5 in Docker (the `ghost:5` image), on this computer: no account.

Skipped unless DOCKITCHEN_E2E_DOCKER=1 (and `docker` is on the PATH). It pulls `ghost:5` the first time (several
hundred MB), starts it on 127.0.0.1 with SQLite, makes the owner and an integration through Ghost's own setup API, then
publishes through the destination with the integration's Admin API key: a draft with an image, an update, a live
publish, and Unpublish. The container is removed at the end.

    DOCKITCHEN_E2E_DOCKER=1 python -m pytest -m docker tests/test_ghost_docker.py

DOCKITCHEN_GHOST_IMAGE picks another image (default ghost:5); DOCKITCHEN_GHOST_PORT a fixed port (default: a free
one). Run it before a release (the 0.7 plan's P7 pre-release run); CI does not run it."""
import http.cookiejar
import json
import os
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
import uuid

import pytest

# Docker Desktop's context lives in the real home's ~/.docker; tests swap HOME, so read it now, at import.
DOCKER_CONFIG = os.environ.get("DOCKER_CONFIG") or os.path.join(os.path.expanduser("~"), ".docker")

pytest.importorskip("dockitchen_ghost")

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(os.environ.get("DOCKITCHEN_E2E_DOCKER") != "1", reason="set DOCKITCHEN_E2E_DOCKER=1 to run "
                       "against a local Ghost in Docker"),
    pytest.mark.skipif(shutil.which("docker") is None, reason="docker is not on the PATH"),
]

from dockitchen.engine.document import Document  # noqa: E402

from dockitchen_ghost.plugin import DESTINATION  # noqa: E402

IMAGE = os.environ.get("DOCKITCHEN_GHOST_IMAGE", "ghost:5")
READY_S = 240
OWNER = {"name": "Test Owner", "email": "owner@example.com", "password": "dockitchen-e2e-" + uuid.uuid4().hex[:12],
         "blogTitle": "DocKitchen e2e"}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Admin:
    """Ghost's Admin API with a staff session (cookie), only to set the site up and to read posts back."""

    def __init__(self, base: str):
        self.base = base
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(self, method: str, path: str, body=None) -> dict:
        req = urllib.request.Request(f"{self.base}/ghost/api/admin/{path}", method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Accept-Version": "v5.0",
                                              "Origin": self.base})
        with self.opener.open(req, timeout=30) as resp:
            raw = resp.read()
            kind = resp.headers.get("Content-Type", "")
        # session/ answers 201 with the text "Created", not JSON
        return json.loads(raw) if raw.strip() and "json" in kind else {}


@pytest.fixture(scope="module")
def ghost():
    env = {**os.environ, "DOCKER_CONFIG": DOCKER_CONFIG}
    port = int(os.environ.get("DOCKITCHEN_GHOST_PORT") or _free_port())
    base = f"http://localhost:{port}"
    name = f"dockitchen-ghost-e2e-{uuid.uuid4().hex[:8]}"
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1:{port}:2368",
                    "-e", "NODE_ENV=development", "-e", f"url={base}",
                    "-e", "security__staffDeviceVerification=false", IMAGE], check=True, capture_output=True, env=env)
    try:
        admin = Admin(base)
        deadline = time.monotonic() + READY_S
        while True:
            try:
                admin.call("GET", "authentication/setup/")
                break
            except (urllib.error.URLError, ConnectionError, OSError, ValueError):  # ValueError: a booting page, not JSON
                if time.monotonic() > deadline:
                    logs = subprocess.run(["docker", "logs", "--tail", "40", name], capture_output=True, text=True,
                                          env=env)
                    pytest.fail(f"Ghost did not start in {READY_S}s:\n{logs.stdout}{logs.stderr}")
                time.sleep(2)
        admin.call("POST", "authentication/setup/", {"setup": [OWNER]})
        admin.call("POST", "session/", {"username": OWNER["email"], "password": OWNER["password"]})
        made = admin.call("POST", "integrations/?include=api_keys", {"integrations": [{"name": "DocKitchen e2e"}]})
        k = next(k for k in made["integrations"][0]["api_keys"] if k["type"] == "admin")
        # Ghost 5's integrations API gives `secret` as the whole Admin API key, id:secret, as its UI shows it
        key = k["secret"] if ":" in k["secret"] else f"{k['id']}:{k['secret']}"
        yield base, key, admin
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, env=env)


def test_draft_update_live_and_unpublish_against_a_real_ghost(ghost, tmp_path, monkeypatch):
    base, key, admin = ghost
    monkeypatch.setenv("PUBLISH_GHOST_KEY", key)
    (tmp_path / "images").mkdir()
    # the smallest valid PNG: Ghost checks what it is sent
    (tmp_path / "images" / "dot.png").write_bytes(bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000b49444154789c63600002000005"
        "00017a5eab3f0000000049454e44ae426082"))
    settings = {"url": base, "secret": "PUBLISH_GHOST_KEY", "doc_root": str(tmp_path), "tags": "e2e"}
    doc = Document.parse("# Hello from DocKitchen\n\nA first paragraph.\n\n![A dot](images/dot.png)\n")
    d = DESTINATION()

    first = d.publish(doc, settings).record
    assert first["status"] == "draft" and first["draft_url"] == f"{base}/ghost/#/editor/post/{first['id']}"
    post = admin.call("GET", f"posts/{first['id']}/?formats=html")["posts"][0]
    assert post["status"] == "draft" and post["title"] == "Hello from DocKitchen"
    assert first["uploads"]["images/dot.png"]["url"] in post["html"]

    changed = Document.parse("# Hello again\n\nA changed paragraph.\n\n![A dot](images/dot.png)\n")
    second = d.update(changed, settings, first).record
    assert second["id"] == first["id"]
    assert admin.call("GET", f"posts/{first['id']}/")["posts"][0]["title"] == "Hello again"

    live = d.update(changed, {**settings, "draft": "false"}, second).record
    assert live["status"] == "published" and live["url"].startswith(base)
    with pytest.raises(ValueError, match="a draft publish would take it off"):
        d.update(changed, settings, live)

    down = d.unpublish(changed, settings, live).record
    assert down["status"] == "draft"
    assert admin.call("GET", f"posts/{first['id']}/")["posts"][0]["status"] == "draft"
