"""The app's server: routes, the API registry, events, `dockitchen app` and app.json, two apps, a restart, the site."""
from __future__ import annotations

import http.client
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from dockitchen.app import command, events, routes, security

from .legacy_http import TOKEN, cookie, get, post, request, running, static_dir

POSIX = os.name == "posix"


@pytest.fixture
def ws(tmp_workspace):
    return tmp_workspace()


@pytest.fixture
def app(ws, tmp_path):
    with running(ws, static=static_dir(tmp_path)) as a:
        yield a


@pytest.mark.parametrize("path", ["/", "/documents", "/templates", "/templates/post", "/settings", "/instructions",
                                  "/docs/alpha", "/docs/alpha/steps/s001", "/docs/alpha/steps/s261213184036-pat"])
def test_page_paths_serve_shell(app, path):
    r = get(app, path)
    assert r.status == 200, path
    assert r.header("Content-Type").startswith("text/html")
    assert "<title>Shell</title>" in r.text
    assert request(app.port, "HEAD", path, cookie(app)).body == b""


def test_unknown_api_404_json(app):
    for path in ("/api/nothing", "/api/docs/alpha/nothing", "/nothing", "/docs/alpha/steps"):
        r = get(app, path)
        assert r.status == 404, path
        assert r.header("Content-Type").startswith("application/json")
        assert "error" in r.json()


def test_param_pattern_400(app):
    for path in ("/api/docs/..%2Fetc/state", "/api/docs/-x/state", "/api/docs/A/state", "/api/docs/%2D-x/state",
                 "/api/docs/x%00/state", "/docs/-x", "/docs/alpha/steps/--yes", "/templates/..%2F..%2Fetc",
                 "/api/docs/alpha/state?step=--yes"):
        r = get(app, path)
        assert r.status == 400, path
        assert r.json()["error"]


def test_param_patterns_are_mcp_tools():
    from dockitchen import mcp_tools
    assert routes.PARAMS["doc"] == mcp_tools.DOC and routes.PARAMS["step"] == mcp_tools.STEP
    with pytest.raises(ValueError):
        routes.route("GET", "/api/x/{nope}")(lambda req: {})


def test_api_modules_discovered(app, tmp_path, monkeypatch):
    from dockitchen.app import api
    extra = tmp_path / "more"
    extra.mkdir()
    (extra / "zz_probe.py").write_text(
        "from dockitchen.app.routes import route\n\n"
        "@route('GET', '/api/probe/{doc}')\n"
        "def probe(req):\n"
        "    return {'doc': req.params['doc'], 'q': req.query.get('x')}\n")
    monkeypatch.setattr(api, "__path__", [*api.__path__, str(extra)])
    try:
        names = routes.load_api_modules()
        assert "core" in names and "zz_probe" in names
        assert get(app, "/api/probe/beta?x=1").json() == {"doc": "beta", "q": "1"}
    finally:
        routes.ROUTES[:] = [r for r in routes.ROUTES if not r.pattern.startswith("/api/probe/")]
        sys.modules.pop("dockitchen.app.api.zz_probe", None)


def test_handler_results(app):
    def boom(req):
        raise RuntimeError("secret detail")
    routes.route("GET", "/api/test-results/{doc}")(
        lambda req: (201, {"made": req.params["doc"]}) if req.params["doc"] == "made"
        else routes.Raw(b"<p>x</p><script>1</script>", "text/html; charset=utf-8") if req.params["doc"] == "raw"
        else (_ for _ in ()).throw(routes.ApiError(409, "busy", job="j1")))
    routes.route("GET", "/api/test-boom")(boom)
    try:
        r = get(app, "/api/test-results/made")
        assert (r.status, r.json()) == (201, {"made": "made"})
        r = get(app, "/api/test-results/raw")
        assert r.status == 200 and '<script nonce="' in r.text
        r = get(app, "/api/test-results/busy")
        assert (r.status, r.json()) == (409, {"error": "busy", "job": "j1"})
        r = get(app, "/api/test-boom")
        assert r.status == 500 and "secret detail" not in r.text
    finally:
        routes.ROUTES[:] = [r for r in routes.ROUTES if not r.pattern.startswith(("/api/test-results/",
                                                                                   "/api/test-boom"))]


def test_workspace_api(app, ws):
    w = get(app, "/api/workspace").json()
    assert w["root"] == str(ws.resolve()) and w["name"] == ws.name
    assert w["git"] == {"branch": None, "state": "not a git repo"}
    assert set(w) == {"name", "root", "version", "user", "git"}


def test_workspace_api_git_state(app, ws):
    def git(*a):
        subprocess.run(["git", *a], cwd=ws, check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    git("-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "start")
    assert get(app, "/api/workspace").json()["git"] == {"branch": "main", "state": "clean"}
    bare = ws.parent / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True)
    git("remote", "add", "origin", str(bare))
    git("push", "-q", "-u", "origin", "main")
    git("-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "two")
    git("-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "three")
    assert get(app, "/api/workspace").json()["git"] == {"branch": "main", "state": "2 to push"}


def _sse(app, timeout=5.0):
    conn = http.client.HTTPConnection("127.0.0.1", app.port, timeout=timeout)
    conn.putrequest("GET", "/api/events", skip_host=True)
    conn.putheader("Host", f"127.0.0.1:{app.port}")
    conn.putheader("Cookie", f"dk_{app.port}={app.token}")
    conn.endheaders()
    return conn, conn.getresponse()


def _block(r) -> str:
    lines = []
    while True:
        line = r.fp.readline().decode("utf-8")
        if line in ("\n", ""):
            return "".join(lines)
        lines.append(line)


def test_events_stream_and_ping(app, monkeypatch):
    monkeypatch.setattr(events, "PING", 0.1)
    conn, r = _sse(app)
    try:
        assert r.status == 200
        assert r.getheader("Content-Type").startswith("text/event-stream")
        assert r.getheader("Cache-Control") == "no-store"
        assert _block(r) == ": connected\n"
        t0 = time.monotonic()
        assert _block(r) == ": ping\n"
        assert time.monotonic() - t0 < 2
        events.publish("doc", doc="alpha")
        got = _block(r)
        while got == ": ping\n":
            got = _block(r)
        assert got == 'event: doc\ndata: {"doc": "alpha"}\n'
    finally:
        conn.close()
    assert request(app.port, "GET", "/api/events").status == 401       # no cookie, no stream
    with pytest.raises(ValueError):
        events.publish("bad\ntype")


def test_watch_publishes_changes(monkeypatch):
    from dockitchen.app import watch
    sent = []
    monkeypatch.setattr(events, "publish", lambda kind, **data: sent.append((kind, data)))
    value = {"n": 1}
    watch.register("test", lambda: value["n"], lambda old, new: [("docs", {"from": old, "to": new})], every=0)
    try:
        assert watch.tick() == 0            # the first scan is the baseline
        assert watch.tick() == 0
        value["n"] = 2
        assert watch.tick() == 1
        assert sent == [("docs", {"from": 1, "to": 2})]
        watch.register("test", lambda: 1 / 0, lambda old, new: [], every=0)
        assert watch.tick() == 0            # a scanner that raises is skipped
    finally:
        watch.unregister("test")


def _start(ws: Path, *extra: str) -> subprocess.Popen:
    env = {**os.environ, "DOCKITCHEN_WORKSPACE": str(ws)}
    return subprocess.Popen([sys.executable, "-m", "dockitchen", "app", "--no-browser", "--port", "0", *extra],
                            cwd=ws, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True)


def _link(p: subprocess.Popen) -> tuple[str, int, str]:
    line = p.stdout.readline()
    assert line.startswith("DocKitchen app: http://127.0.0.1:"), line + p.stderr.read()
    url = line.split(": ", 1)[1].strip()
    port = int(url.split(":")[2].split("/")[0])
    return url, port, url.split("?t=", 1)[1]


def _stop(p: subprocess.Popen) -> tuple[int, str, str]:
    p.send_signal(signal.SIGINT)
    out, err = p.communicate(timeout=20)
    return p.returncode, out, err


@pytest.mark.skipif(not POSIX, reason="Ctrl-C is a POSIX signal here")
def test_app_json_written_and_removed(ws):
    p = _start(ws)
    try:
        url, port, token = _link(p)
        assert p.stdout.readline() == "Press Ctrl-C to stop.\n"
        f = ws / ".dockitchen" / "app" / "app.json"
        data = json.loads(f.read_text())
        assert set(data) == {"pid", "port", "site_port", "started_at", "version"}
        assert data["pid"] == p.pid and data["port"] == port and data["site_port"] is None
        assert token not in f.read_text()
        assert (ws / ".dockitchen" / "app" / ".gitignore").read_text() == "*\n"
        assert command.app_link(ws) == f"http://127.0.0.1:{port}"
        r = request(port, "GET", f"/?t={token}")
        assert r.status == 303
    finally:
        code, out, err = _stop(p)
    assert code == 0, err
    assert not f.exists()
    assert command.app_link(ws) is None
    assert token not in out.replace(url, "") and token not in err      # printed once: in the link line


@pytest.mark.skipif(not POSIX, reason="Ctrl-C is a POSIX signal here")
def test_two_apps_two_ports(ws):
    a, b = _start(ws), _start(ws)
    try:
        _, pa, ta = _link(a)
        _, pb, tb = _link(b)
        assert pa != pb and ta != tb
        for port, token in ((pa, ta), (pb, tb)):
            assert request(port, "GET", "/api/workspace", {"Cookie": f"dk_{port}={token}"}).status == 200
        assert request(pb, "GET", "/api/workspace", {"Cookie": f"dk_{pb}={ta}"}).status == 401
        assert request(pa, "GET", "/api/workspace", {"Cookie": f"dk_{pb}={tb}"}).status == 401
    finally:
        codes = [_stop(a)[0], _stop(b)[0]]
    assert codes == [0, 0]


def test_stale_app_json_ignored(ws):
    d = ws / ".dockitchen" / "app"
    d.mkdir(parents=True)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    (d / "app.json").write_text(json.dumps({"pid": gone.pid, "port": 4321, "site_port": None}))
    assert command.app_link(ws) is None
    import socket
    with socket.socket() as srv:            # a live pid and a port that accepts: an app
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        port = srv.getsockname()[1]
        (d / "app.json").write_text(json.dumps({"pid": os.getpid(), "port": port}))
        assert command.app_link(ws) == f"http://127.0.0.1:{port}"
    # a live pid (reused by another process) but nothing on the port: not an app (Task 11)
    assert command.app_link(ws) is None
    for bad in ("not json", "[]", json.dumps({"pid": os.getpid(), "port": "4321"}), json.dumps({"port": 1})):
        (d / "app.json").write_text(bad)
        assert command.app_link(ws) is None
    (d / "app.json").write_text(json.dumps({"pid": gone.pid, "port": 4321}))
    if POSIX:
        p = _start(ws)
        try:
            _, port, _ = _link(p)
            assert command.app_link(ws) == f"http://127.0.0.1:{port}"
        finally:
            assert _stop(p)[0] == 0


def test_restart_old_cookie_401(ws, tmp_path):
    static = static_dir(tmp_path)
    with running(ws, static=static, token="first-token-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa") as first:
        port = first.port
        old = {"Cookie": f"dk_{port}=first-token-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
        assert request(port, "GET", "/documents", old).status == 200
    with running(ws, static=static, token="second-token-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", port=port) as second:
        assert second.port == port
        r = request(port, "GET", "/documents", old)
        assert r.status == 401
        assert "Open the app with the link" in r.text and "new link" in r.text
        assert request(port, "GET", "/api/workspace", old).json() == {"error": security.OPEN_THE_LINK}


def test_site_on_second_port_no_api(ws):
    (ws / "site").mkdir()
    (ws / "site" / "index.md").write_text("---\ntitle: Home\n---\nHello from the site.\n")
    with running(ws, with_site=True) as app:
        assert app.site_port and app.site_port != app.port
        sp = app.site_port
        out = app.site_out
        assert out.is_dir() and ws not in out.parents
        r = request(sp, "GET", "/")
        assert r.status == 200 and "Hello from the site." in r.text
        assert r.header("X-Content-Type-Options") == "nosniff"
        assert request(sp, "GET", "/api/workspace").status == 404
        assert request(sp, "GET", "/api/workspace", cookie(app)).status == 404
        assert request(sp, "POST", "/", {"Content-Type": "application/json"}, "{}").status == 405
        assert request(sp, "GET", "/", host="evil.example").status == 421
        assert request(sp, "GET", "/", host=f"127.0.0.1:{app.port}").status == 421
        assert request(sp, "GET", "/../../etc/passwd").status == 404
        assert request(sp, "HEAD", "/").body == b""
    assert not out.exists()


def test_site_folder_is_private_and_unpredictable(ws, tmp_path, monkeypatch):
    import stat
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    old = tmp_path / "dockitchen-app-0"             # the old predictable name: another user may own it
    (old / "site").mkdir(parents=True)
    (old / "site" / "keep.txt").write_text("not ours")
    (ws / "site").mkdir()
    (ws / "site" / "index.md").write_text("---\ntitle: Home\n---\nHi.\n")
    with running(ws, with_site=True) as app:
        mine = app.site_root
        assert mine.parent == tmp_path and mine.name.startswith("dockitchen-app-") and mine != old
        assert stat.S_IMODE(mine.stat().st_mode) == 0o700 or os.name == "nt"
        assert app.site_out == mine / "site"
    assert not mine.exists()
    assert (old / "site" / "keep.txt").read_text() == "not ours"


@pytest.mark.skipif(not POSIX, reason="Ctrl-C is a POSIX signal here")
def test_second_ctrl_c_while_stopping_leaves_nothing(ws):
    (ws / "site").mkdir()
    (ws / "site" / "index.md").write_text("---\ntitle: Home\n---\nHi.\n")
    p = _start(ws)
    try:
        _link(p)
        assert p.stdout.readline().startswith("Site: ")
        f = ws / ".dockitchen" / "app" / "app.json"
        assert f.exists()
        p.send_signal(signal.SIGINT)
        p.send_signal(signal.SIGINT)
        p.send_signal(signal.SIGTERM)
        out, err = p.communicate(timeout=20)
    finally:
        if p.poll() is None:
            p.kill()
    assert p.returncode == 0 and "Traceback" not in err, err
    assert not f.exists()


def test_no_site_without_site_folder(app):
    assert app.site_port is None


def test_app_command_excluded_from_json(ws):
    from dockitchen import jsonout
    assert "app" in jsonout.EXCLUDED
    assert jsonout.take_json_flag(["app", "--json"]) == (False, ["app", "--json"])
    env = {**os.environ, "DOCKITCHEN_WORKSPACE": str(ws)}
    p = subprocess.run([sys.executable, "-m", "dockitchen", "app", "--json", "--no-browser"], cwd=ws, env=env,
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 2 and p.stdout == ""
    assert "unrecognized arguments: --json" in p.stderr


def test_app_outside_a_workspace_exits_2(tmp_path, monkeypatch):
    monkeypatch.delenv("DOCKITCHEN_WORKSPACE", raising=False)
    p = subprocess.run([sys.executable, "-m", "dockitchen", "app", "--no-browser"], cwd=tmp_path,
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 2 and p.stdout == ""
    assert p.stderr.strip()


def test_post_to_a_page_path_404(app):
    assert post(app, "/documents").status == 404
    assert TOKEN not in post(app, "/documents").text


def test_a_burst_of_connections_is_served(app):
    """A page load opens a connection for each of its scripts and styles at once (HTTP/1.0). The listen backlog
    takes a burst like that: no connection is reset (a script that never loads leaves `DK is not defined`)."""
    import socket
    from concurrent.futures import ThreadPoolExecutor
    assert app.httpd.request_queue_size >= 64
    socks = []
    try:
        for _ in range(40):          # 40 connections at once, none reset
            socks.append(socket.create_connection(("127.0.0.1", app.port), timeout=10))
    finally:
        for s in socks:
            s.close()

    def fetch(_):
        return get(app, "/static/core.js").status
    with ThreadPoolExecutor(40) as pool:
        assert set(pool.map(fetch, range(40))) == {200}


def test_stopping_app_leaves_the_other_apps_app_json(ws):
    """Two apps on one workspace: the one that stops removes app.json only when it still names it (pid and port), and
    the app that wrote it before, still running, is named again, so its `open:` links stay (final review, Minor 10)."""
    import socket
    from types import SimpleNamespace
    with socket.socket() as sa, socket.socket() as sb:
        for s in (sa, sb):
            s.bind(("127.0.0.1", 0))
            s.listen()
        a = SimpleNamespace(port=sa.getsockname()[1], site_port=None)
        b = SimpleNamespace(port=sb.getsockname()[1], site_port=None)
        before_a = command._live_record(ws)
        command._write(ws, a)
        before_b = command._live_record(ws)
        command._write(ws, b)
        command._remove(ws, a, before_a)            # same pid (one process here), another port: not a's file
        assert command.app_link(ws) == f"http://127.0.0.1:{b.port}"
        command._remove(ws, b, before_b)            # b's file: a, still running, is named again
        assert command.app_link(ws) == f"http://127.0.0.1:{a.port}"
        command._remove(ws, a, before_a)
        assert not (ws / command.DIR / command.FILE).exists()
