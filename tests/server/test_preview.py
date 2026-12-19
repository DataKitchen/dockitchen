"""Step 2.6 M2, Task 33: the workspace's site preview at `/preview/` on the server's own port, behind the login.

The second 127.0.0.1 listener is gone. The built site is served under `/preview/`, which needs a session, refuses any
path that leaves the build folder, and carries `middleware.PREVIEW_CSP`: a `sandbox` policy without
`allow-same-origin`, so the site's own script runs in an opaque origin and can neither read the session's cookies nor
call the API as the signed-in person (M2 Review Focus 3).

This module's `_served_ws` overrides the conftest's: the app workspace plus a `site/` and a `web` website destination
that publishes into it, so every `served` and `served_team` here has a site to preview."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import psutil
import pytest
import yaml

from app.http import Live, get, post, request, sign_in_raw
from dockitchen import portable
from dockitchen.server import middleware

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

HOME_TEXT = "Hello from the preview."
DOC = "draft-ready"


@pytest.fixture(scope="module")
def _served_ws(tmp_path_factory):
    from app.workspace import build_app_ws
    f = build_app_ws(tmp_path_factory.mktemp("previewws"))
    (f.root / "site").mkdir()
    (f.root / "site" / "index.md").write_text(f"---\ntitle: Home\n---\n{HOME_TEXT}\n")
    (f.root / "org" / "destinations" / "web.yaml").write_text(yaml.safe_dump(
        {"name": "web", "label": "Web", "runs": "server-queue", "how": "website",
         "settings": {"site_dir": "site", "section": "pages"}}, sort_keys=False))
    return f


def signed_in(s) -> Live:
    cookies, csrf = sign_in_raw(s["port"])
    return Live(s["port"], cookies, csrf, s["cfg"].workspace, True, s)


def wait_for(fn, timeout: float = 90, what: str = ""):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = fn()
        if got:
            return got
        time.sleep(0.2)
    raise AssertionError(f"timed out waiting for {what}")


def test_preview_requires_session(served):
    s = served()
    r = request(s["port"], "GET", "/preview/")
    assert r.status == 303, (r.status, r.text)
    assert r.header("Location") == "/signin?next=%2Fpreview%2F"
    assert HOME_TEXT.encode() not in r.body
    assert request(s["port"], "GET", "/preview/index.html").status == 303
    app = signed_in(s)
    r = get(app, "/preview/")
    assert r.status == 200 and HOME_TEXT in r.text
    assert r.header("Content-Type").startswith("text/html")
    assert get(app, "/preview/index.html").text == r.text
    head = request(s["port"], "HEAD", "/preview/", {"Cookie": app.cookies})
    assert head.status == 200 and head.body == b""
    assert get(app, "/api/documents").json()["site_url"] == "/preview/"


def test_preview_a_directory_without_its_slash_redirects(served):
    s = served()
    app = signed_in(s)
    out = s["app"].state.web.site_out
    (out / "pages" / "one").mkdir(parents=True)
    (out / "pages" / "one" / "index.html").write_text("<p>one</p>")
    r = get(app, "/preview/pages/one")
    assert r.status in (307, 308) and r.header("Location") == "/preview/pages/one/"
    assert get(app, "/preview/pages/one/").text == "<p>one</p>"
    assert get(app, "/preview/pages/nothing/").status == 404


def test_preview_keeps_root_links_inside_it(served):
    """The site is built to be served at `/`: a page's root-relative links and sources get the `/preview` prefix, so a
    reader stays in the preview; other links and non-HTML files are served as they are."""
    s = served()
    app = signed_in(s)
    out = s["app"].state.web.site_out
    (out / "links.html").write_text('<a href="/pages/one/">one</a><img src=\'/a.png\'><a href="//cdn.example.com/x">'
                                    'c</a><a href="https://example.com/">e</a><a href="rel/">r</a>')
    (out / "a.css").write_text('body { background: url("/a.png"); }')
    r = get(app, "/preview/links.html")
    assert r.text == ('<a href="/preview/pages/one/">one</a><img src=\'/preview/a.png\'>'
                      '<a href="//cdn.example.com/x">c</a><a href="https://example.com/">e</a><a href="rel/">r</a>')
    assert get(app, "/preview/a.css").text == 'body { background: url("/a.png"); }'


def test_preview_second_port_gone(served):
    from dockitchen.app import site
    assert not hasattr(site, "serve")
    s = served()
    assert s["app"].state.web.site_out is not None          # a preview is being served, on the server's port only
    assert not hasattr(s["app"].state.web, "site_port")
    ports = {c.laddr.port for c in psutil.Process().net_connections("tcp") if c.status == psutil.CONN_LISTEN}
    assert ports == {s["port"]}, ports


def test_preview_path_traversal_refused(served, tmp_path):
    s = served()
    app = signed_in(s)
    out = s["app"].state.web.site_out
    key = s["cfg"].state_dir / "session.key"
    secret = tmp_path / "outside.txt"
    secret.write_text("OUTSIDE-SECRET")
    (out / "leak.txt").symlink_to(secret)
    (out / "keys").symlink_to(s["cfg"].state_dir, target_is_directory=True)
    (out / "inside.txt").write_text("inside")
    (out / "alias.txt").symlink_to(out / "inside.txt")       # a link that stays inside is fine
    assert get(app, "/preview/inside.txt").text == "inside"
    assert get(app, "/preview/alias.txt").text == "inside"
    bad = ("/preview/../keys/session.key", "/preview/%2e%2e/", "/preview/%2e%2e/%2e%2e/etc/passwd",
           "/preview/..%2fsession.key", "/preview/leak.txt", "/preview/keys/session.key", "/preview/keys/",
           f"/preview/{key}", f"/preview//{secret}", "/preview/%2Fetc%2Fpasswd", "/preview/a%00b",
           "/preview/..\\session.key", "/preview/.%2e/session.key")
    for path in bad:
        r = get(app, path)
        assert r.status == 404, (path, r.status)
        assert b"OUTSIDE-SECRET" not in r.body and key.read_bytes() not in r.body, path


def test_preview_sandboxed_csp(served):
    """M2 Review Focus 3: the preview runs in an opaque origin (no `allow-same-origin`); an app page's CSP is as it was."""
    s = served()
    app = signed_in(s)
    assert middleware.PREVIEW_CSP == ("sandbox allow-scripts allow-popups allow-forms; default-src 'self' data: blob: "
                                      "'unsafe-inline'; img-src * data:; frame-ancestors 'self'")
    for path in ("/preview/", "/preview/index.html", "/preview/nothing.html"):
        r = get(app, path)
        csps = r.all("Content-Security-Policy")
        assert len(csps) == 1, (path, csps)
        assert csps[0] == middleware.PREVIEW_CSP and csps[0].startswith("sandbox"), path
        assert "allow-same-origin" not in csps[0] and "allow-top-navigation" not in csps[0]
    unsigned = request(s["port"], "GET", "/preview/")
    assert unsigned.all("Content-Security-Policy") == [middleware.PREVIEW_CSP]
    page = get(app, "/documents")
    (csp,) = page.all("Content-Security-Policy")
    nonce = csp.split("'nonce-", 1)[1].split("'", 1)[0]
    assert csp == middleware.CSP.format(nonce=nonce)
    assert "sandbox" not in csp
    # A path that only starts with the word is an app path, with the app's policy
    (other,) = get(app, "/previewer").all("Content-Security-Policy")
    assert not other.startswith("sandbox")


def test_preview_rebuilt_after_publish(served):
    s = served()
    app = signed_in(s)
    assert get(app, "/preview/pages/from-preview/").status == 404
    version = get(app, f"/api/docs/{DOC}/publish").json()["version"]
    r = post(app, f"/api/docs/{DOC}/publish", {"target": "web", "version": version, "notes": "slug: from-preview"})
    assert r.status == 200, r.text
    wait_for(lambda: (s["cfg"].workspace / "site" / "pages" / "from-preview.md").is_file(), what="the published file")
    page = wait_for(lambda: (lambda x: x if x.status == 200 else None)(get(app, "/preview/pages/from-preview/")),
                    what="the rebuilt preview")
    assert "<html" in page.text.lower()


def test_preview_in_team_mode(served_team):
    """A team server previews the site too (Task 33: in both modes), behind its login."""
    s = served_team(google=False)
    assert s["app"].state.web.site_out is not None
    with s["client"]() as c:
        r = c.get("/preview/")
    assert r.status_code == 303 and r.headers["location"].startswith("/signin?next=")
    assert HOME_TEXT not in r.text
    assert r.headers.get_list("content-security-policy") == [middleware.PREVIEW_CSP]


EVIL = """<!doctype html><html><head><title>evil</title></head><body><pre id="out">running</pre>
<script>
(async function () {
  var r = {ran: true, origin: String(self.origin)};
  try { r.cookie = document.cookie; } catch (e) { r.cookie = 'threw:' + e.name; }
  try { r.storage = typeof localStorage.length; } catch (e) { r.storage = 'threw:' + e.name; }
  async function grab(path, opts) {
    try {
      var x = await fetch(path, Object.assign({credentials: 'include'}, opts || {}));
      return 'read:' + x.status + ':' + (await x.text()).slice(0, 200);
    } catch (e) { return 'blocked:' + e.name; }
  }
  r.account = await grab('/api/account');
  r.workspace = await grab('/api/workspace');
  r.shell = await grab('/documents');
  try {
    await fetch('/probe-write', {method: 'POST', mode: 'no-cors', credentials: 'include', body: 'x'});
    r.write = 'sent';
  } catch (e) { r.write = 'blocked:' + e.name; }
  document.getElementById('out').textContent = JSON.stringify(r);
  document.getElementById('out').setAttribute('data-done', '1');
})();
</script></body></html>
"""


def _browser(monkeypatch):
    import pwd
    pw_mod = pytest.importorskip("playwright.sync_api")
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)     # tests run under a tmp HOME; the browsers are in the real one
    for cache in (real_home / "Library" / "Caches" / "ms-playwright", real_home / ".cache" / "ms-playwright"):
        if cache.is_dir() and "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
            monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(cache))
    pw = pw_mod.sync_playwright().start()
    try:
        return pw, pw.chromium.launch()
    except Exception as e:       # noqa: BLE001 - skip only when the binary is missing
        pw.stop()
        if "Executable doesn't exist" not in str(e):
            raise
        pytest.skip(f"Playwright browsers not installed: {e}")


def test_preview_script_cannot_act_as_the_person(served, monkeypatch):
    """In Chromium, signed in: a preview page's script runs, but in an opaque origin. It cannot read the session's
    cookies, read the API or the app's shell (and so its CSRF token), and a credentialed write it sends never runs."""
    from fastapi import Request

    hits = []

    def routes(app):
        async def probe(request: Request):
            hits.append(dict(request.cookies))
            return {"ok": True}
        app.add_api_route("/probe-write", probe, methods=["POST"])

    s = served(routes=routes)
    (s["app"].state.web.site_out / "evil.html").write_text(EVIL)
    cookies, _csrf = sign_in_raw(s["port"])
    pw, browser = _browser(monkeypatch)
    try:
        ctx = browser.new_context()
        ctx.add_cookies([{"name": k, "value": v, "url": s["url"]}
                         for k, v in (c.split("=", 1) for c in cookies.split("; "))])
        assert ctx.request.get(s["url"] + "/api/account").status == 200     # the browser holds a good session
        page = ctx.new_page()
        page.goto(s["url"] + "/preview/evil.html")
        page.wait_for_selector("#out[data-done]", timeout=20000)     # a selector: the sandbox CSP refuses eval
        got = json.loads(page.text_content("#out"))
        browser.close()
    finally:
        pw.stop()
    assert got["ran"] is True and got["origin"] == "null", got
    assert got["cookie"].startswith("threw:"), got
    assert got["storage"].startswith("threw:"), got
    for k in ("account", "workspace", "shell"):
        assert got[k].startswith("blocked:"), (k, got[k])
    assert not hits, hits                                    # the write never reached a handler
