"""Step 2.6 M1, Task 25: the tests of the retired `dockitchen app` (tests/app/test_server.py) whose behaviour
`dockitchen serve` still has, with the same assertions, on a `served` instance: unknown routes, the API registry, the
workspace API, the event stream's ping, the watcher, app.json (the `open:` link of a step-making command), the site
preview (at /preview/) in a private folder, page paths and a burst of connections."""
from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.http import Live, cookie, get, post, preview_get, request, sign_in_raw
from dockitchen import portable
from dockitchen.app import applink, events, routes

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

POSIX = os.name == "posix"


def signed_in(s) -> Live:
    cookies, csrf = sign_in_raw(s["port"])
    return Live(s["port"], cookies, csrf, s["cfg"].workspace, s["app"].state.web.site_out is not None, s)


def site_ws(tmp_path, monkeypatch, name="ws-site") -> Path:
    (tmp_path / "responses.json").write_text("[]")
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(tmp_path / "responses.json"))
    ws = tmp_path / name
    ws.mkdir()
    (ws / "dockitchen.workspace.yaml").write_text("")
    (ws / "site").mkdir()
    (ws / "site" / "index.md").write_text("---\ntitle: Home\n---\nHello from the site.\n")
    return ws


def test_unknown_api_404_json(served):
    app = signed_in(served())
    for path in ("/api/nothing", "/api/docs/alpha/nothing", "/nothing", "/docs/alpha/steps"):
        r = get(app, path)
        assert r.status == 404, path
        assert r.header("Content-Type").startswith("application/json")
        assert "error" in r.json()


def test_param_patterns_are_mcp_tools():
    from dockitchen import mcp_tools
    assert routes.PARAMS["doc"] == mcp_tools.DOC and routes.PARAMS["step"] == mcp_tools.STEP
    with pytest.raises(ValueError):
        routes.route("GET", "/api/x/{nope}")(lambda req: {})


def test_api_modules_discovered(served, tmp_path, monkeypatch):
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
        app = signed_in(served())           # a server mounts the registry as it is when it starts
        assert get(app, "/api/probe/beta?x=1").json() == {"doc": "beta", "q": "1"}
    finally:
        routes.ROUTES[:] = [r for r in routes.ROUTES if not r.pattern.startswith("/api/probe/")]
        sys.modules.pop("dockitchen.app.api.zz_probe", None)


def test_workspace_api(served, tmp_path, monkeypatch):
    (tmp_path / "responses.json").write_text("[]")
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(tmp_path / "responses.json"))
    ws = tmp_path / "plain"                 # a workspace that is not a git repo
    ws.mkdir()
    (ws / "dockitchen.workspace.yaml").write_text("")
    s = served(workspace=ws)
    app = signed_in(s)
    w = get(app, "/api/workspace").json()
    assert w["root"] == str(ws.resolve()) and w["name"] == ws.name
    assert w["git"] == {"branch": None, "state": "not a git repo"}
    assert set(w) == {"name", "root", "version", "user", "welcome", "setup", "git", "laptop", "published_any",
                      "documents"} and w["setup"] is False
    assert (w["laptop"], w["published_any"], w["documents"]) == (False, False, None)     # 0.5.3: off laptop, nothing read


def test_workspace_api_git_state(served):
    s = served()
    app, ws = signed_in(s), s["cfg"].workspace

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


def _block(r) -> str:
    lines = []
    while True:
        line = r.readline().decode("utf-8")       # through http.client: the stream is chunked on the server
        if line in ("\n", ""):
            return "".join(lines)
        lines.append(line)


def test_events_stream_and_ping(served, monkeypatch):
    monkeypatch.setattr(events, "PING", 0.1)
    app = signed_in(served())
    conn = http.client.HTTPConnection("127.0.0.1", app.port, timeout=5)
    conn.putrequest("GET", "/api/events", skip_host=True)
    conn.putheader("Host", f"127.0.0.1:{app.port}")
    conn.putheader("Cookie", app.cookies)
    conn.endheaders()
    r = conn.getresponse()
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


def test_app_json_written_and_removed(served):
    """A single-user server names itself in `.dockitchen/app/app.json` (never a secret), so a step-making command
    prints an `open:` link into it; the file goes when the server stops."""
    from dockitchen.server import web
    s = served()
    ws, port = s["cfg"].workspace, s["port"]
    f = ws / ".dockitchen" / "app" / "app.json"
    data = json.loads(f.read_text())
    assert set(data) == {"pid", "port", "started_at", "version"}
    assert data["pid"] == os.getpid() and data["port"] == port
    cookies, csrf = sign_in_raw(port)
    for secret in (csrf, *[c.split("=", 1)[1] for c in cookies.split("; ")]):
        assert secret not in f.read_text()
    assert (ws / ".dockitchen" / "app" / ".gitignore").read_text() == "*\n"
    assert applink.app_link(ws) == f"http://127.0.0.1:{port}"
    s["app"].state.web.stopping.set()
    web.stop(s["app"])
    assert not f.exists()
    assert applink.app_link(ws) is None


def test_stale_app_json_ignored(tmp_path):
    ws = tmp_path / "ws"
    d = ws / ".dockitchen" / "app"
    d.mkdir(parents=True)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    (d / "app.json").write_text(json.dumps({"pid": gone.pid, "port": 4321}))
    assert applink.app_link(ws) is None
    import socket
    with socket.socket() as srv:            # a live pid and a port that accepts: a server
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        port = srv.getsockname()[1]
        (d / "app.json").write_text(json.dumps({"pid": os.getpid(), "port": port}))
        assert applink.app_link(ws) == f"http://127.0.0.1:{port}"
    # a live pid (reused by another process) but nothing on the port: not a server (Task 11)
    assert applink.app_link(ws) is None
    for bad in ("not json", "[]", json.dumps({"pid": os.getpid(), "port": "4321"}), json.dumps({"port": 1})):
        (d / "app.json").write_text(bad)
        assert applink.app_link(ws) is None


def test_stopping_server_leaves_the_other_servers_app_json(tmp_path):
    """Two servers on one workspace: the one that stops removes app.json only when it still names it (pid and port),
    and the one that wrote it before, still running, is named again, so its `open:` links stay."""
    import socket
    from types import SimpleNamespace
    ws = tmp_path / "ws"
    ws.mkdir()
    with socket.socket() as sa, socket.socket() as sb:
        for s in (sa, sb):
            s.bind(("127.0.0.1", 0))
            s.listen()
        a = SimpleNamespace(port=sa.getsockname()[1])
        b = SimpleNamespace(port=sb.getsockname()[1])
        before_a = applink.live_record(ws)
        applink.write(ws, a)
        before_b = applink.live_record(ws)
        applink.write(ws, b)
        applink.remove(ws, a, before_a)            # same pid (one process here), another port: not a's file
        assert applink.app_link(ws) == f"http://127.0.0.1:{b.port}"
        applink.remove(ws, b, before_b)            # b's file: a, still running, is named again
        assert applink.app_link(ws) == f"http://127.0.0.1:{a.port}"
        applink.remove(ws, a, before_a)
        assert not (ws / applink.DIR / applink.FILE).exists()


def test_site_preview_on_the_apps_port(served, tmp_path, monkeypatch):
    """Task 33 moved the preview from a port of its own to /preview/ on the app's port, behind the same gate (the
    Host check, the session; `test_preview.py` holds the rest)."""
    from dockitchen.server import web
    ws = site_ws(tmp_path, monkeypatch)
    s = served(workspace=ws)
    app = signed_in(s)
    out = s["app"].state.web.site_out
    assert app.site_url == f"http://127.0.0.1:{app.port}/preview"
    assert out.is_dir() and ws not in out.parents
    r = preview_get(app, "/preview/")
    assert r.status == 200 and "Hello from the site." in r.text
    assert r.header("X-Content-Type-Options") == "nosniff"
    assert request(app.port, "POST", "/preview/", {"Content-Type": "application/json"}, "{}").status in (403, 405)
    assert request(app.port, "GET", "/preview/", cookie(app), host="evil.example").status == 421
    assert get(app, "/preview/../../etc/passwd").status == 404
    head = request(app.port, "HEAD", "/preview/", cookie(app))
    assert head.status == 303 and head.body == b""
    assert request(app.port, "HEAD", head.header("Location")).body == b""
    s["app"].state.web.stopping.set()
    web.stop(s["app"])
    assert not out.exists()


def test_site_folder_is_private_and_unpredictable(served, tmp_path, monkeypatch):
    """The site a single-user server builds goes in a new private folder (0700) in the system temp folder, with a
    name nobody can guess; a folder of the old predictable name, which another user may own, is never touched."""
    import stat
    import tempfile

    from dockitchen.server import web
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp))
    old = tmp / "dockitchen-app-0"
    (old / "site").mkdir(parents=True)
    (old / "site" / "keep.txt").write_text("not ours")
    s = served(workspace=site_ws(tmp_path, monkeypatch))
    mine = s["app"].state.web.site_root
    assert mine.parent == tmp and mine.name.startswith("dockitchen-app-") and mine != old
    assert stat.S_IMODE(mine.stat().st_mode) == 0o700 or os.name == "nt"
    assert s["app"].state.web.site_out == mine / "site"
    s["app"].state.web.stopping.set()
    web.stop(s["app"])
    assert not mine.exists()
    assert (old / "site" / "keep.txt").read_text() == "not ours"


def test_no_site_without_site_folder(served):
    s = served()
    app = signed_in(s)
    assert s["app"].state.web.site_out is None and s["app"].state.web.site_url is None
    assert get(app, "/preview/").status == 404


def test_post_to_a_page_path_405(served):
    """A page path takes GET and HEAD only: a write to it runs nothing (the retired app said 404; FastAPI says 405) and
    the answer never holds the session's token."""
    app = signed_in(served())
    assert post(app, "/documents").status == 405
    assert app.csrf not in post(app, "/documents").text


def test_a_burst_of_connections_is_served(served):
    """A page load opens a connection for each of its scripts and styles at once. The listen backlog takes a burst
    like that: no connection is reset (a script that never loads leaves `DK is not defined`)."""
    import socket
    from concurrent.futures import ThreadPoolExecutor
    info = served()
    assert info["server"].config.backlog >= 64
    app = signed_in(info)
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
