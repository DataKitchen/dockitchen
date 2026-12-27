"""The `wordpress` destination against a real WordPress on this computer, in Docker (0.7 P5, P7): publish a draft with
an image, update it live, unpublish it, a bad login, and a site with Plain permalinks (and `rest_route: true`).

Skipped unless DOCKITCHEN_E2E_DOCKER=1, and only run with the `docker_services` marker selected:

    DOCKITCHEN_E2E_DOCKER=1 uv run pytest -m docker_services tests/test_wordpress_docker.py

It needs Docker running; the first run pulls wordpress:6-apache, wordpress:cli and mariadb:11. It starts
tests/docker/wordpress/compose.yaml on 127.0.0.1:$DOCKITCHEN_E2E_WP_PORT (default 8089), sets the site up with WP-CLI
(an admin user and an application password made for this run), and takes it all down, volumes too, at the end.
CI does not run it: the recorded-HTTP tests in test_wordpress.py do, with no Docker and no account."""
from __future__ import annotations

import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest

from dockitchen.engine.document import Document
from dockitchen.publishers import net, service
from dockitchen.publishers.wordpress import WordPressDestination

pytestmark = [
    pytest.mark.docker_services,
    pytest.mark.skipif(os.environ.get("DOCKITCHEN_E2E_DOCKER") != "1",
                       reason="a local WordPress in Docker: set DOCKITCHEN_E2E_DOCKER=1 to run it"),
]

COMPOSE = Path(__file__).parent / "docker" / "wordpress" / "compose.yaml"
PORT = os.environ.get("DOCKITCHEN_E2E_WP_PORT", "8089")
SITE = f"http://localhost:{PORT}/"
ADMIN = "dockitchen"


# Tests swap HOME for a temp folder; docker must keep reading the real one's context (Docker Desktop's socket).
DOCKER_CONFIG = os.environ.get("DOCKER_CONFIG") or str(Path.home() / ".docker")


def _compose(*args: str, check: bool = True, timeout: float = 600) -> subprocess.CompletedProcess:
    env = {**os.environ, "DOCKITCHEN_E2E_WP_PORT": PORT, "DOCKER_CONFIG": DOCKER_CONFIG}
    return subprocess.run(["docker", "compose", "-f", str(COMPOSE), *args], capture_output=True, text=True,
                          check=check, timeout=timeout, env=env)


def _wp(*args: str, check: bool = True) -> str:
    r = _compose("run", "--rm", "cli", "wp", *args, check=False)
    if check and r.returncode:
        raise AssertionError(f"wp {' '.join(args)} failed ({r.returncode}): {r.stderr.strip()[-800:]}")
    return r.stdout.strip()


def _wait_for_site(seconds: float = 180) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            with urllib.request.urlopen(SITE + "wp-login.php", timeout=5):
                return
        except Exception:  # noqa: BLE001 - not up yet
            time.sleep(2)
    pytest.fail(f"WordPress did not answer at {SITE} in {seconds:.0f} s")


@pytest.fixture(scope="module")
def wordpress():
    if shutil.which("docker") is None or subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
        pytest.skip("Docker is not installed or not running")
    _compose("up", "-d", "db", "wordpress")
    try:
        _wait_for_site()
        for _ in range(30):         # the database may still be starting
            if _wp("core", "install", f"--url={SITE.rstrip('/')}", "--title=DocKitchen test", f"--admin_user={ADMIN}",
                   "--admin_password=not-used-by-the-test", "--admin_email=test@example.com", "--skip-email",
                   check=False):
                break
            time.sleep(2)
        _wp("rewrite", "structure", "/%postname%/", "--hard")
        password = _wp("user", "application-password", "create", ADMIN, "dockitchen-e2e", "--porcelain")
        assert password, "WP-CLI made no application password"
        yield password
    finally:
        _compose("down", "-v", check=False)


@pytest.fixture
def setup(wordpress, monkeypatch, tmp_path):
    monkeypatch.setenv("PUBLISH_WORDPRESS", wordpress)
    for k in ("DOCKITCHEN_SERVER", "DOCKITCHEN_SERVER_JOB", net.ENV_SECRET_HOSTS, net.ENV_LAPTOP):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(service, "SLEEP", lambda s: None)
    (tmp_path / "images").mkdir()
    png = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
           b"\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa7\x35\x81\x84\x00\x00\x00\x00IEND\xaeB`\x82")
    (tmp_path / "images" / "dot.png").write_bytes(png)
    return {"url": SITE, "user": ADMIN, "secret": "PUBLISH_WORDPRESS", "doc_root": str(tmp_path)}


def _get(settings: dict, route: str) -> dict:
    client = WordPressDestination().client(settings)
    return client.json("GET", f"wp-json/wp/v2/{route}")


def test_draft_with_an_image_update_and_unpublish(setup):
    d = WordPressDestination()
    doc = Document.parse("# Docker check\n\nA paragraph.\n\n![A dot](images/dot.png)\n")
    rec = d.publish(doc, setup).record
    assert rec["status"] == "draft" and rec["draft_url"].endswith(f"post.php?post={rec['id']}&action=edit")
    post = _get(setup, f"posts/{rec['id']}?context=edit")
    assert post["status"] == "draft" and "/wp-content/uploads/" in post["content"]["raw"]

    rec2 = d.update(doc, {**setup, "draft": "false"}, rec).record
    assert rec2["id"] == rec["id"] and rec2["status"] == "publish" and rec2["url"].startswith(SITE)
    assert d.update(doc, {**setup, "draft": "false"}, rec2).record["uploads"] == rec["uploads"]   # not uploaded again

    gone = d.unpublish(doc, setup, rec2).record
    assert gone["status"] == "trash"
    assert _get(setup, f"posts/{rec['id']}?context=edit")["status"] == "trash"


def test_bad_login(setup, monkeypatch):
    monkeypatch.setenv("PUBLISH_WORDPRESS", "wrong wrong wrong wrong wrong wrong")
    with pytest.raises(ValueError, match=r"refused the login \(401\)"):
        WordPressDestination().publish(Document.parse("# No\n\nNo.\n"), setup)


def test_plain_permalinks_and_rest_route(setup):
    _wp("option", "update", "permalink_structure", "")
    try:
        doc = Document.parse("# Plain\n\nPlain permalinks.\n")
        # With an .htaccess still routing /wp-json/, WordPress answers even on plain permalinks; without one it 404s.
        # Either way the default path must not fail with anything but the permalink advice.
        try:
            WordPressDestination().publish(doc, setup)
        except ValueError as e:
            assert "Settings > Permalinks" in str(e), e
        rec = WordPressDestination().publish(doc, {**setup, "rest_route": "true"}).record
        assert rec["status"] == "draft"
    finally:
        _wp("rewrite", "structure", "/%postname%/", "--hard")
