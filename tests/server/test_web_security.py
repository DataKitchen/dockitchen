"""Step 2.6 M1, Task 16: the web app on FastAPI behind the multi-user gate. The 2.5 security tests (`tests/app/test_security.py`)
ported with the same assertions: raw requests against a `served` server, each forging what a hostile page or a
DNS-rebinding attack would send. The sign-in mechanism changed (a session cookie and the CSRF header, not one launch
token); the strength of each check did not."""
from __future__ import annotations

import errno
import json
import re
import socket

import pytest

from app.http import (CSRF, Live, cookie, get, post, request, set_cookies, sign_in_raw, static_dir,
                      write_headers)
from dockitchen import portable
from dockitchen.app import routes
from dockitchen.server import ratelimit, web

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

CSP = ("default-src 'self'; script-src 'self' 'nonce-{n}'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'")


@pytest.fixture
def app(served, tmp_path, monkeypatch):
    """A signed-in owner of a served instance whose static folder is the small one of `static_dir`."""
    monkeypatch.setattr(routes, "STATIC", static_dir(tmp_path / "fx"))
    s = served()
    cookies, csrf = sign_in_raw(s["port"])
    live = Live(s["port"], cookies, csrf, s["cfg"].workspace, None, s)
    live.tmp = tmp_path / "fx" / "static"         # the static folder
    return live


def echo_route():
    """Register two test routes in the registry before a server is made: a POST that counts its calls, one that echoes."""
    called = []
    routes.route("POST", "/api/test-change")(lambda req: called.append(1) or {"ok": True})
    routes.route("POST", "/api/test-echo")(lambda req: {"keys": sorted(req.body or {}), "who": req.account.user_id})
    return called


def drop_test_routes():
    routes.ROUTES[:] = [r for r in routes.ROUTES if not r.pattern.startswith(("/api/test-change", "/api/test-echo"))]


# ---------- sign-in

def test_signin_sets_cookie_and_redirects(served):
    s = served()
    cfg, port = s["cfg"], s["port"]
    page = request(port, "GET", "/signin")
    token = re.search(r'<meta name="dk-csrf" content="([^"]+)">', page.text).group(1)
    pre = set_cookies(page)
    r = request(port, "POST", "/signin", {"Origin": s["url"], "Content-Type": "application/json", CSRF: token,
                                          "Cookie": f"{cfg.csrf_cookie}={pre[cfg.csrf_cookie]}"},
                '{"email": "owner@example.com", "password": "correct horse battery", "next": "/documents"}')
    assert r.status == 200
    assert r.json() == {"ok": True, "next": "/documents"}
    cookies = {h.split("=", 1)[0]: h for h in r.all("Set-Cookie")}
    c = cookies[cfg.session_cookie]
    assert "HttpOnly" in c and "SameSite=Lax" in c and "Path=/" in c
    assert "HttpOnly" not in cookies[cfg.csrf_cookie]       # the page's script reads the CSRF cookie
    assert r.header("Cache-Control") == "no-store"
    jar = "; ".join(h.split(";", 1)[0] for h in cookies.values())
    assert request(port, "GET", "/", {"Cookie": jar}).status == 200          # the cookie opens the shell
    assert request(port, "GET", "/", {"Cookie": jar}).header("Cache-Control") == "no-store"


def test_wrong_password_401(served):
    s = served()
    cfg, port = s["cfg"], s["port"]
    page = request(port, "GET", "/signin")
    token = re.search(r'<meta name="dk-csrf" content="([^"]+)">', page.text).group(1)
    pre = set_cookies(page)
    sent = {"Origin": s["url"], "Content-Type": "application/json", CSRF: token,
            "Cookie": f"{cfg.csrf_cookie}={pre[cfg.csrf_cookie]}"}
    for body in ({"email": "owner@example.com", "password": "nope-nope-nope"},
                 {"email": "owner@example.com", "password": "correct horse battery "},
                 {"email": "nobody@example.com", "password": "correct horse battery"}):
        s["app"].state.backoff = ratelimit.Backoff()        # each variant is judged by its credentials, not the limiter
        r = request(port, "POST", "/signin", sent, json.dumps(body))
        assert r.status == 401, body
        assert r.header("Set-Cookie") is None
        assert body["password"] not in r.text
    # and the limiter itself answers the next quick failure
    r = request(port, "POST", "/signin", sent, json.dumps(body))
    assert r.status == 429
    assert request(port, "GET", "/api/workspace").status == 401


def test_no_session_redirects_to_signin(app):
    r = request(app.port, "GET", "/documents")
    assert r.status == 303
    assert r.header("Location") == "/signin?next=%2Fdocuments"
    assert r.header("Set-Cookie") is None
    r = request(app.port, "GET", "/api/workspace")
    assert r.status == 401 and r.json() == {"error": "sign in first"}
    name = app.info["cfg"].session_cookie
    assert request(app.port, "GET", "/api/workspace", {"Cookie": f"{name}=wrong.cookie"}).status == 401
    assert request(app.port, "GET", "/api/workspace", {"Cookie": app.cookies.replace(name, "dk_other_session")}).status == 401
    # the cookie of a session that ended
    out = post(app, "/signout")
    assert out.status == 200
    assert request(app.port, "GET", "/api/workspace", {"Cookie": app.cookies}).status == 401


# ---------- the gate on the web app's routes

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
    # a sign-in made from another site (a forged form, a script) sets nothing
    page = request(app.port, "GET", "/signin")
    token = re.search(r'<meta name="dk-csrf" content="([^"]+)">', page.text).group(1)
    pre = "; ".join(f"{k}={v}" for k, v in set_cookies(page).items())
    r = request(app.port, "POST", "/signin", {"Origin": f"http://127.0.0.1:{app.port}", "Cookie": pre,
                                              "Content-Type": "application/json", CSRF: token,
                                              "Sec-Fetch-Site": "cross-site"},
                '{"email": "owner@example.com", "password": "correct horse battery"}')
    assert r.status == 403 and r.header("Set-Cookie") is None
    # a link followed from another site is the one cross-site request that goes on (it can only read a page)
    nav = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
    assert get(app, "/documents", headers=nav).status == 200
    assert get(app, "/api/workspace", headers={**nav, "Sec-Fetch-Dest": "empty"}).status == 403


def test_post_without_origin_403(app):
    h = write_headers(app)
    del h["Origin"]
    r = request(app.port, "POST", "/api/workspace", h, "{}")
    assert r.status == 403 and "Origin" in r.json()["error"]


@pytest.mark.parametrize("ctype", ["application/x-www-form-urlencoded", "text/plain", "multipart/form-data; b=x"])
def test_post_form_content_type_403(app, ctype):
    assert post(app, "/api/workspace", headers={"Content-Type": ctype}).status == 403
    # the sign-in route takes JSON from fetch only: a form post cannot sign anybody in
    r = request(app.port, "POST", "/signin", {"Origin": f"http://127.0.0.1:{app.port}", "Content-Type": ctype},
                "email=owner%40example.com&password=x")
    assert r.status == 403


def test_a_get_never_changes_state(served):
    """A route registered for POST is not reached by GET (a link or an <img> cannot make a change)."""
    called = echo_route()
    try:
        s = served()
        cookies, csrf = sign_in_raw(s["port"])
        app = Live(s["port"], cookies, csrf, s["cfg"].workspace, None, s)
        assert get(app, "/api/test-change").status == 405
        assert request(app.port, "HEAD", "/api/test-change", cookie(app)).status == 405
        assert called == []
        assert post(app, "/api/test-change").json() == {"ok": True}
        assert called == [1]
    finally:
        drop_test_routes()


def test_options_403_and_no_cors_headers_anywhere(app):
    r = request(app.port, "OPTIONS", "/api/workspace", {**cookie(app), "Origin": "http://evil.example",
                                                         "Access-Control-Request-Method": "POST"})
    assert r.status == 403
    responses = [r, get(app, "/"), get(app, "/api/workspace"), request(app.port, "GET", "/"),
                 get(app, "/api/nothing"), post(app, "/api/workspace"), get(app, "/static/core.js"),
                 request(app.port, "GET", "/signin"), request(app.port, "POST", "/signin", {}, "{}")]
    for resp in responses:
        assert not [k for k, _ in resp.headers if k.lower().startswith("access-control-")]


def test_body_over_1mib_413(served):
    called = echo_route()
    try:
        s = served()
        cookies, csrf = sign_in_raw(s["port"])
        app = Live(s["port"], cookies, csrf, s["cfg"].workspace, None, s)
        h = write_headers(app, **{"Content-Length": str(1024 * 1024 + 1)})   # refused before the body is read
        r = request(app.port, "POST", "/api/test-echo", h, "{}")
        assert r.status == 413
        ok = write_headers(app, **{"Content-Length": str(1024 * 1024)})
        assert request(app.port, "POST", "/api/nothing", ok, "{" + " " * (1024 * 1024 - 2) + "}").status == 404
        assert request(app.port, "POST", "/api/test-echo", ok, "{" + " " * (1024 * 1024 - 2) + "}").status == 200
        h = {**write_headers(app), "Transfer-Encoding": "chunked"}
        assert request(app.port, "POST", "/api/test-echo", h, None).status == 400
        assert called == []
    finally:
        drop_test_routes()


def test_security_headers_on_every_response(app):
    responses = {"shell": get(app, "/"), "api": get(app, "/api/workspace"), "401": request(app.port, "GET", "/api/workspace"),
                 "404": get(app, "/api/nothing"), "421": request(app.port, "GET", "/", host="evil.example"),
                 "static": get(app, "/static/core.js"), "303": request(app.port, "GET", "/documents"),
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
    for name in ("shell", "api", "404", "421", "401", "303", "403"):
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
    assert web.add_nonce("<SCRIPT src=x nonce='a'></SCRIPT><script/>", "n") == \
        '<script src=x nonce="n"></SCRIPT><script nonce="n"/>'


def test_shell_gets_csrf_meta_and_page_assets(app):
    r = get(app, "/")
    cfg = app.info["cfg"]
    csrf = app.csrf
    assert f'<meta name="dk-csrf" content="{csrf}">' in r.text
    assert '<meta name="dk-instance" content="default">' in r.text
    assert "dk-token" not in r.text
    a_css, a_js, b_js = (r.text.index(s) for s in ('href="/static/pages/a.css"', 'src="/static/pages/a.js"',
                                                    'src="/static/pages/b.js"'))
    assert r.text.index("<!--DK:PAGES-->") < a_css < a_js < b_js
    assert '<script defer src="/static/pages/a.js"' in r.text
    assert cfg.csrf_cookie in app.cookies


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
    assert app.info["server"].servers[0].sockets[0].getsockname()[0] == "127.0.0.1"
    other = _other_address()
    if other is None:
        pytest.skip("this machine has no address but loopback")
    with pytest.raises(OSError) as e:
        socket.create_connection((other, app.port), timeout=3).close()
    assert e.value.errno in (errno.ECONNREFUSED, errno.ETIMEDOUT, errno.EHOSTUNREACH, None) or \
        isinstance(e.value, (ConnectionRefusedError, TimeoutError))


def test_csrf_and_session_compare_constant_time(served, monkeypatch):
    import hmac
    echo_route()
    try:
        s = served()
        calls = []
        real = hmac.compare_digest
        monkeypatch.setattr(hmac, "compare_digest", lambda a, b: calls.append((a, b)) or real(a, b))
        cookies, csrf = sign_in_raw(s["port"])              # the pre-session token, then the password
        assert calls and all(isinstance(a, bytes) and isinstance(b, bytes) for a, b in calls)
        app = Live(s["port"], cookies, csrf, s["cfg"].workspace, None, s)
        calls.clear()
        assert get(app, "/api/workspace").status == 200
        assert calls and all(isinstance(a, bytes) for a, _ in calls)        # the session cookie's signature
        calls.clear()
        assert post(app, "/api/test-echo").status == 200
        # the cookie's signature, the token the session derives, and the header against it: the last is the header
        assert len(calls) == 3 and calls[-1] == (csrf.encode(), csrf.encode())
        assert all(isinstance(a, bytes) and isinstance(b, bytes) for a, b in calls)
    finally:
        drop_test_routes()


def test_static_files_stay_inside_the_folder(app):
    (app.tmp.parent / "secret.txt").write_text("no")
    for path in ("/static/../secret.txt", "/static/%2e%2e/secret.txt", "/static/pages/../../secret.txt",
                 "/static/.hidden", "/static/", "/static//etc/passwd"):
        assert get(app, path).status in (400, 404), path
    (app.tmp / "pages" / ".hidden").write_text("no")
    assert get(app, "/static/pages/.hidden").status in (400, 404)
    r = get(app, "/static/core.js")
    assert r.status == 200 and r.header("Content-Type").startswith(("text/javascript", "application/javascript"))
    assert post(app, "/static/core.js").status == 405
    assert request(app.port, "GET", "/static/core.js").status == 401        # the app's files need a session too


def test_absolute_form_request_target_refused(app):
    r = request(app.port, "GET", "http://evil.example/api/workspace", cookie(app))
    assert r.status in (400, 421)


def test_fastapi_telemetry_is_off_whatever_the_environment_says(served, monkeypatch):
    """FastAPI (0.163) can export requests and errors over OTLP when these are set. SECURITY.md promises no telemetry."""
    monkeypatch.setenv("FASTAPI_OTEL_AUTO_CONFIGURE", "true")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    config = served()["app"]._telemetry
    assert not any(config[k] for k in ("tracing", "metrics", "logs", "operation_spans", "auto_configure"))
