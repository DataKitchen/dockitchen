"""LEGACY: the old `dockitchen app` gate, kept until the old app is retired (Task 25b), where this file is deleted. The web
app on `dockitchen serve` has its own: tests/server/test_web_security.py.

The app's security gate (Step 2.5, Design call 1): raw requests against a server on 127.0.0.1:0 with a known
token. Each test forges what a hostile page or a DNS-rebinding attack would send."""
from __future__ import annotations

import errno
import re
import socket

import pytest

from dockitchen.app import security

from .legacy_http import TOKEN, cookie, get, post, request, running, static_dir, write_headers

CSP = ("default-src 'self'; script-src 'self' 'nonce-{n}'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'")


@pytest.fixture
def app(tmp_workspace, tmp_path):
    with running(tmp_workspace(), static=static_dir(tmp_path)) as a:
        yield a


def test_bootstrap_sets_cookie_and_redirects(app):
    r = request(app.port, "GET", f"/?t={TOKEN}")
    assert r.status == 303
    assert r.header("Location") == "/"
    assert TOKEN not in r.header("Location")
    c = r.header("Set-Cookie")
    assert c.startswith(f"dk_{app.port}={TOKEN};")
    assert "HttpOnly" in c and "SameSite=Strict" in c and "Path=/" in c
    assert r.header("Cache-Control") == "no-store"
    assert get(app, "/").status == 200          # the cookie opens the shell


def test_wrong_token_bootstrap_401(app):
    for q in ("?t=nope", f"?t={TOKEN}x", "?t=", f"?t={TOKEN}&t={TOKEN}"):
        r = request(app.port, "GET", "/" + q)
        assert r.status == 401, q
        assert r.header("Set-Cookie") is None
        assert TOKEN not in r.text


def test_no_cookie_401_page_says_open_the_link(app):
    r = request(app.port, "GET", "/documents")
    assert r.status == 401
    assert r.header("Content-Type").startswith("text/html")
    assert "Open the app with the link <code>dockitchen app</code> printed." in r.text
    assert TOKEN not in r.text
    r = request(app.port, "GET", "/api/workspace", {"Cookie": f"dk_{app.port}=wrong"})
    assert r.status == 401 and r.json() == {"error": security.OPEN_THE_LINK}
    r = request(app.port, "GET", "/api/workspace", {"Cookie": f"dk_{app.port + 1}={TOKEN}"})    # another app's cookie
    assert r.status == 401


@pytest.mark.parametrize("host", ["evil.example:{port}", "127.0.0.1:{other}", "127.0.0.1", "localhost.evil:{port}",
                                  "localhost", "[::1]:{port}", None])
def test_bad_host_421(app, host):
    h = None if host is None else host.format(port=app.port, other=app.port + 1)
    for path in ("/", f"/?t={TOKEN}", "/api/workspace", "/static/core.js"):
        r = request(app.port, "GET", path, cookie(app), host=h)
        assert r.status == 421, (h, path)
        assert r.header("Set-Cookie") is None
    assert request(app.port, "GET", "/api/workspace", cookie(app), host=f"localhost:{app.port}").status == 200


def test_repeated_host_400(app):
    r = request(app.port, "GET", "/api/workspace", [("Host", "evil.example"), *cookie(app).items()],
                host=f"127.0.0.1:{app.port}")
    assert r.status == 400


def test_cross_origin_get_403(app):
    for origin in ("http://evil.example", f"http://127.0.0.1:{app.port + 1}", "null", f"https://127.0.0.1:{app.port}"):
        r = get(app, "/api/workspace", headers={"Origin": origin})
        assert r.status == 403, origin
    assert get(app, "/api/workspace", headers={"Origin": f"http://localhost:{app.port}"}).status == 200


def test_sec_fetch_site_cross_site_403(app):
    for site in ("cross-site", "same-site"):
        assert get(app, "/api/workspace", headers={"Sec-Fetch-Site": site}).status == 403
    for site in ("same-origin", "none"):
        assert get(app, "/api/workspace", headers={"Sec-Fetch-Site": site}).status == 200
    r = request(app.port, "GET", f"/?t={TOKEN}", {"Sec-Fetch-Site": "cross-site"})
    assert r.status == 403 and r.header("Set-Cookie") is None


def test_post_without_origin_403(app):
    h = write_headers(app)
    del h["Origin"]
    r = request(app.port, "POST", "/api/workspace", h, "{}")
    assert r.status == 403 and "Origin" in r.json()["error"]


def test_post_without_csrf_header_403(app):
    h = write_headers(app)
    del h["X-DocKitchen-Token"]
    assert request(app.port, "POST", "/api/workspace", h, "{}").status == 403


def test_post_wrong_csrf_header_403(app):
    assert post(app, "/api/workspace", headers={"X-DocKitchen-Token": "nope"}).status == 403


@pytest.mark.parametrize("ctype", ["application/x-www-form-urlencoded", "text/plain", "multipart/form-data; b=x"])
def test_post_form_content_type_403(app, ctype):
    assert post(app, "/api/workspace", headers={"Content-Type": ctype}).status == 403


def test_a_get_never_changes_state(app, monkeypatch):
    """A route registered for POST is not reached by GET (a link or an <img> cannot make a change)."""
    from dockitchen.app import routes
    called = []
    routes.route("POST", "/api/test-change")(lambda req: called.append(1) or {"ok": True})
    try:
        assert get(app, "/api/test-change").status == 405
        assert request(app.port, "HEAD", "/api/test-change", cookie(app)).status == 405
        assert called == []
        assert post(app, "/api/test-change").json() == {"ok": True}
        assert called == [1]
    finally:
        routes.ROUTES[:] = [r for r in routes.ROUTES if r.pattern != "/api/test-change"]


def test_options_403_and_no_cors_headers_anywhere(app):
    r = request(app.port, "OPTIONS", "/api/workspace", {**cookie(app), "Origin": "http://evil.example",
                                                         "Access-Control-Request-Method": "POST"})
    assert r.status == 403
    responses = [r, get(app, "/"), get(app, "/api/workspace"), request(app.port, "GET", "/"),
                 get(app, "/api/nothing"), post(app, "/api/workspace"), get(app, "/static/core.js"),
                 request(app.port, "GET", f"/?t={TOKEN}")]
    for resp in responses:
        assert not [k for k, _ in resp.headers if k.lower().startswith("access-control-")]


def test_body_over_1mib_413(app):
    h = write_headers(app, **{"Content-Length": str(1024 * 1024 + 1)})   # refused before the body is read
    r = request(app.port, "POST", "/api/workspace", h, "{}")
    assert r.status == 413
    ok = write_headers(app, **{"Content-Length": str(1024 * 1024)})
    assert request(app.port, "POST", "/api/nothing", ok, "{" + " " * (1024 * 1024 - 2) + "}").status == 404
    h = {**write_headers(app), "Transfer-Encoding": "chunked"}
    assert request(app.port, "POST", "/api/workspace", h, None).status == 400


def test_security_headers_on_every_response(app):
    responses = {"shell": get(app, "/"), "api": get(app, "/api/workspace"), "401": request(app.port, "GET", "/"),
                 "404": get(app, "/api/nothing"), "421": request(app.port, "GET", "/", host="evil.example"),
                 "static": get(app, "/static/core.js"), "303": request(app.port, "GET", f"/?t={TOKEN}"),
                 "403": get(app, "/", headers={"Origin": "http://evil.example"})}
    nonces = []
    for name, r in responses.items():
        csp = r.header("Content-Security-Policy")
        m = re.search(r"'nonce-([^']+)'", csp or "")
        assert m, name
        assert csp == CSP.format(n=m.group(1)), name
        nonces.append(m.group(1))
        assert r.header("X-Content-Type-Options") == "nosniff", name
        assert r.header("Referrer-Policy") == "no-referrer", name
        assert r.header("Cross-Origin-Opener-Policy") == "same-origin", name
        assert r.header("Cross-Origin-Resource-Policy") == "same-origin", name
        assert r.header("X-Frame-Options") == "SAMEORIGIN", name
    assert len(set(nonces)) == len(nonces)
    for name in ("api", "404", "421", "401", "303"):
        assert responses[name].header("Cache-Control") == "no-store", name
    assert len(responses["shell"].all("Content-Security-Policy")) == 1


def test_nonce_on_every_script_tag(app):
    r = get(app, "/documents")
    nonce = re.search(r"'nonce-([^']+)'", r.header("Content-Security-Policy")).group(1)
    tags = re.findall(r"<script\b[^>]*>", r.text)
    assert len(tags) == 5               # two inline, core.js, and the two page modules
    for tag in tags:
        assert re.findall(r'nonce="([^"]*)"', tag) == [nonce], tag
    assert "stale" not in r.text
    assert security.add_nonce("<SCRIPT src=x nonce='a'></SCRIPT><script/>", "n") == \
        '<script src=x nonce="n"></SCRIPT><script nonce="n"/>'


def test_shell_gets_token_meta_and_page_assets(app):
    r = get(app, "/")
    assert f'<meta name="dk-token" content="{TOKEN}">' in r.text
    a_css, a_js, b_js = (r.text.index(s) for s in ('href="/static/pages/a.css"', 'src="/static/pages/a.js"',
                                                    'src="/static/pages/b.js"'))
    assert r.text.index("<!--DK:PAGES-->") < a_css < a_js < b_js
    assert '<script defer src="/static/pages/a.js"' in r.text


def _other_address() -> str | None:
    """This machine's address on its default route (a UDP connect sends nothing), when it has one."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        addr = s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
    return None if addr.startswith("127.") or addr == "0.0.0.0" else addr


def test_binds_127_0_0_1_only(app):
    assert app.httpd.server_address[0] == "127.0.0.1"
    other = _other_address()
    if other is None:
        pytest.skip("this machine has no address but loopback")
    with pytest.raises(OSError) as e:
        socket.create_connection((other, app.port), timeout=3).close()
    assert e.value.errno in (errno.ECONNREFUSED, errno.ETIMEDOUT, errno.EHOSTUNREACH, None) or \
        isinstance(e.value, (ConnectionRefusedError, TimeoutError))


def test_token_compare_is_constant_time(app, monkeypatch):
    import hmac
    calls = []
    real = hmac.compare_digest
    monkeypatch.setattr(hmac, "compare_digest", lambda a, b: calls.append((a, b)) or real(a, b))
    assert request(app.port, "GET", f"/?t={TOKEN}").status == 303
    assert calls and all(isinstance(a, bytes) for a, _ in calls)
    calls.clear()
    assert get(app, "/api/workspace").status == 200
    assert calls
    calls.clear()
    assert post(app, "/api/nothing").status == 404
    assert len(calls) == 2              # the cookie, then the CSRF header


def test_static_files_stay_inside_the_folder(app, tmp_path):
    (tmp_path / "secret.txt").write_text("no")
    for path in ("/static/../secret.txt", "/static/%2e%2e/secret.txt", "/static/pages/../../secret.txt",
                 "/static/.hidden", "/static/", "/static//etc/passwd"):
        assert get(app, path).status in (400, 404), path
    r = get(app, "/static/core.js")
    assert r.status == 200 and r.header("Content-Type").startswith(("text/javascript", "application/javascript"))
    assert post(app, "/static/core.js").status == 405


def test_absolute_form_request_target_refused(app):
    r = request(app.port, "GET", "http://evil.example/api/workspace", cookie(app))
    assert r.status in (400, 421)


# ---------- the old app in a browser: core.js still sends the launch token (Task 16 made it choose between two) ----------

def test_old_app_page_uses_the_launch_token_not_a_csrf_meta(page, tmp_workspace):
    """core.js reads `dk-csrf` first (the server) and `dk-token` otherwise (this app): in a browser on the old app the
    token header is X-DocKitchen-Token, a change goes through, and a wrong token is still refused."""
    import os
    import signal
    import subprocess
    import sys

    ws = tmp_workspace()
    env = {**os.environ, "DOCKITCHEN_WORKSPACE": str(ws)}
    p = subprocess.Popen([sys.executable, "-m", "dockitchen", "app", "--no-browser", "--port", "0"], cwd=ws, env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        line = p.stdout.readline()
        assert line.startswith("DocKitchen app: http://127.0.0.1:"), line + p.stderr.read()
        link = line.split(": ", 1)[1].strip()
        origin = link.split("/?t=")[0]
        page.dk_allowed.add(origin)
        page.goto(link)
        page.wait_for_selector("html[data-dk-ready]")
        assert page.evaluate("() => !!document.querySelector('meta[name=dk-token]')")
        assert page.evaluate("() => !document.querySelector('meta[name=dk-csrf]')")
        sent = []
        page.on("request", lambda r: sent.append(r.headers) if r.url.endswith("/api/docs/nothing/delete") else None)
        out = page.evaluate("""async () => {
          try { await DK.api('/api/docs/nothing/delete', {method: 'POST', body: {}}); return 'ok'; }
          catch (e) { return e.status; }
        }""")
        assert out != 403 and out != 401, out              # passed the gate: the document is simply not there
        assert sent and sent[0].get("x-dockitchen-token") == link.split("?t=")[1]
        assert "x-dockitchen-csrf" not in sent[0]
        assert page.evaluate("() => DK.api('/api/workspace').then((w) => w.root)") == str(ws.resolve())
    finally:
        p.send_signal(signal.SIGINT)
        p.communicate(timeout=20)
