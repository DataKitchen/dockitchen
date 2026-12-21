"""0.5.3 Task 11: laptop mode serves the demo site at `/site/`, read only, for the signed-in owner, under a policy
that lets no script run; it is built once at start. Off laptop `/site/` is a 404."""
from __future__ import annotations

import os

import httpx
import pytest

from dockitchen import portable

from .test_laptop_mode import _sign_in, laptop_server  # noqa: F401 - the fixture

POSIX = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

PAGE = "---\ntitle: Hello world\ndate: 2026-12-21\n---\n\nMy first post.\n\n![a dot](dot.png)\n"


def _site(root):
    site = root / "site"
    (site / "posts" / "hello-world").mkdir(parents=True)
    (site / "_layout.html").write_text("<!doctype html><html><head><title>{{title}}</title></head>"
                                       "<body><main>{{content}}</main></body></html>")
    (site / "index.md").write_text("---\ntitle: My site\n---\n\n# My site\n")
    (site / "posts" / "hello-world.md").write_text(PAGE)
    (site / "posts" / "hello-world" / "dot.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (site / "style.css").write_text("body{background:url(/bg.png)}")
    # an upper-case extension too; not Evil.JS, which beside evil.js is a case clash the site build refuses on Linux
    for name in ("evil.js", "evil.mjs", "evil.wasm", "evil.cjs", "Shout.JS"):
        (site / name).write_text("fetch('/api/workspace')")


@pytest.fixture
def laptop_client(laptop_server):  # noqa: F811 - the fixture imported above
    s = laptop_server(prep=_site)
    with s["client"]() as c:
        assert _sign_in(c, s["state_dir"]).status_code == 303
        yield c, s


@POSIX
def test_site_route_serves_build_read_only_on_laptop(laptop_client):
    c, s = laptop_client
    assert os.environ["DOCKITCHEN_SITE_OUT"] == str(s["state_dir"] / "site")
    assert os.environ["DOCKITCHEN_PUBLIC_URL"] == s["url"] and os.environ["DOCKITCHEN_LAPTOP"] == "1"
    home = c.get("/site/")
    assert home.status_code == 200 and "My site" in home.text
    assert 'href="/site/posts/hello-world/"' in home.text        # root-relative links stay inside /site/
    csp = home.headers["content-security-policy"]
    assert "script-src 'none'" in csp and csp.startswith("sandbox ") and "allow-scripts" not in csp
    assert "form-action 'none'" in csp and "connect-src 'none'" in csp
    assert home.headers["x-content-type-options"] == "nosniff"
    post = c.get("/site/posts/hello-world/")
    assert post.status_code == 200 and "Hello world" in post.text and 'src="dot.png"' in post.text
    assert c.get("/site/posts/hello-world/dot.png").content.startswith(b"\x89PNG")
    assert c.get("/site/style.css").text == "body{background:url(/site/bg.png)}"
    slash = c.get("/site/posts/hello-world")
    assert slash.status_code == 307 and slash.headers["location"] == "/site/posts/hello-world/"
    assert c.get("/site").status_code == 307
    assert c.head("/site/").status_code == 200
    assert c.post("/site/", json={}, headers={"origin": s["url"]}).status_code == 405
    assert c.get("/site/%2e%2e/secrets.env").status_code == 404           # no way out of the build folder
    assert c.get("/site/..%2f..%2fsecrets.env").status_code == 404
    assert c.get("/site/.dockitchen-site").status_code == 404            # no dot-files
    assert c.get("/site/posts/").status_code == 404                       # no listing of a folder
    assert c.get("/site/nope/").status_code == 404


@POSIX
def test_site_route_needs_sign_in(laptop_server):  # noqa: F811
    s = laptop_server(prep=_site)
    with s["client"]() as c:
        r = c.get("/site/")
        assert r.status_code == 303 and r.headers["location"].startswith("/signin?next=")
        assert c.get("/site/posts/hello-world/dot.png", headers={"accept": "image/png"}).status_code in (303, 401)


@POSIX
def test_a_rebuild_into_the_served_folder_shows_on_site(laptop_client):
    """A rebuild into `DOCKITCHEN_SITE_OUT` (what a `local-site` publish does; the worker path itself is covered by
    tests/app/test_publish_box.py) shows at once at `/site/`."""
    c, s = laptop_client
    from dockitchen.publishers.local_site import rebuild_site
    root = s["cfg"].workspace
    (root / "site" / "posts" / "second.md").write_text("---\ntitle: Second post\ndate: 2026-12-22\n---\n\nTwo.\n")
    rebuild_site(root / "site", os.environ["DOCKITCHEN_SITE_OUT"])
    assert "Second post" in c.get("/site/posts/second/").text
    assert "Second post" in c.get("/site/").text


@POSIX
def test_site_route_absent_off_laptop(served):
    s = served()
    with httpx.Client(base_url=s["url"], follow_redirects=False, timeout=30) as team_client:
        assert team_client.get("/site/").status_code == 404
        r = team_client.get("/site/x")
        assert r.status_code == 404 and "script-src 'none'" not in r.headers["content-security-policy"]
    assert "DOCKITCHEN_LAPTOP" not in os.environ


@POSIX
def test_site_never_serves_a_script(laptop_client):
    c, s = laptop_client
    for name in ("evil.js", "evil.mjs", "evil.wasm", "evil.cjs", "Shout.JS"):
        r = c.get(f"/site/{name}")
        assert r.status_code == 404 and "fetch(" not in r.text, name
        assert c.head(f"/site/{name}").status_code == 404
    assert c.get("/site/style.css").status_code == 200
