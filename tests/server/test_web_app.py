"""Step 2.6 M1, Task 16: what the web app does on the server beyond the 2.5 gate (`test_web_security.py`): the signed-in
account is the requester (`via="app"`), handlers get the account, a name that fails its pattern is a 400 before the
handler runs, pages and HEAD, the event stream, the instance's name, and the single-user site preview."""
from __future__ import annotations

import http.client
import threading
from types import SimpleNamespace

import pytest

from app.http import Live, cookie, get, post, request, sign_in_raw, write_headers
from dockitchen import portable
from dockitchen.app import bridge, events, routes
from dockitchen.app.routes import ApiError, Raw
from dockitchen.server import web

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")


def signed_in(s) -> Live:
    cookies, csrf = sign_in_raw(s["port"])
    return Live(s["port"], cookies, csrf, s["cfg"].workspace, None, s)


@pytest.fixture
def probe_routes():
    """Routes registered before a server is made (a server mounts the registry as it is)."""
    seen = {}

    def who(req):
        r = bridge.current_requester.get()
        seen["thread"] = threading.current_thread().name
        return {"requester": r.record(), "key": r.key, "account": req.account.user_id, "server": type(req.server).__name__}

    def results(req):
        n = req.params["doc"]
        if n == "made":
            return 201, {"made": n}
        if n == "raw":
            return Raw(b"<p>x</p><script>1</script>", "text/html; charset=utf-8", {"X-Probe": "1"})
        if n == "busy":
            raise ApiError(409, "busy", job="j1")
        raise RuntimeError("secret detail")

    routes.route("GET", "/api/test-who")(who)
    routes.route("GET", "/api/test-results/{doc}")(results)
    routes.route("POST", "/api/test-write")(lambda req: {"body": req.body, "query": req.query})
    routes.route("GET", "/api/test-path/{path}")(lambda req: {"path": req.params["path"]})
    yield seen
    routes.ROUTES[:] = [r for r in routes.ROUTES if not r.pattern.startswith("/api/test-")]


def test_the_signed_in_account_is_the_requester(served, probe_routes):
    s = served()
    app = signed_in(s)
    out = get(app, "/api/test-who").json()
    assert out["requester"] == {"user_id": "owner", "name": "Owner", "email": "owner@example.com", "via": "app",
                                "account": "owner"}
    assert out["key"] == "owner" and out["account"] == "owner" and out["server"] == "Web"
    assert probe_routes["thread"] != threading.current_thread().name        # a handler never blocks the event loop


def test_requester_for_refuses_an_id_with_no_letter_or_digit():
    ok = web.requester_for(SimpleNamespace(user_id="Pat-Jones", name="Pat", email="pat@example.com"))
    assert (ok.user_id, ok.account, ok.via) == ("patjones", "Pat-Jones", "app")
    for bad in (SimpleNamespace(user_id="---", name="x", email="x@example.com"),
                SimpleNamespace(user_id="pat", name="a\nb", email="x@example.com"),
                SimpleNamespace(user_id="pat", name="x", email="no-at")):
        with pytest.raises(ApiError) as e:
            web.requester_for(bad)
        assert e.value.status == 403


def test_handler_results(served, probe_routes):
    app = signed_in(served())
    r = get(app, "/api/test-results/made")
    assert (r.status, r.json()) == (201, {"made": "made"})
    r = get(app, "/api/test-results/raw")
    assert r.status == 200 and '<script nonce="' in r.text and r.header("X-Probe") == "1"
    assert r.header("Content-Type") == "text/html; charset=utf-8"
    r = get(app, "/api/test-results/busy")
    assert (r.status, r.json()) == (409, {"error": "busy", "job": "j1"})
    r = get(app, "/api/test-results/boom")
    assert r.status == 500 and r.json() == {"error": "internal error: RuntimeError"} and "secret" not in r.text


def test_a_write_body_is_a_json_object(served, probe_routes):
    app = signed_in(served())
    assert post(app, "/api/test-write?x=1", {"a": 1}).json() == {"body": {"a": 1}, "query": {"x": "1"}}
    assert post(app, "/api/test-write").json() == {"body": {}, "query": {}}
    r = request(app.port, "POST", "/api/test-write", write_headers(app), "")
    assert r.json() == {"body": None, "query": {}}
    r = request(app.port, "POST", "/api/test-write", write_headers(app), "[1]")
    assert r.status == 400 and r.json() == {"error": "the body must be a JSON object"}
    r = request(app.port, "POST", "/api/test-write", write_headers(app), "{nope")
    assert r.status == 400 and r.json() == {"error": "the body is not JSON"}


def test_param_pattern_400_before_the_handler(served, probe_routes):
    app = signed_in(served())
    for path in ("/api/docs/-x/state", "/api/docs/A/state", "/api/docs/%2D-x/state", "/api/docs/x%00/state",
                 "/docs/-x", "/docs/alpha/steps/--yes", "/api/docs/alpha/state?step=--yes", "/api/test-path/..x/../y"):
        r = get(app, path)
        assert r.status in (400, 404), path
        assert r.json()["error"]
    for path in ("/api/docs/-x/state", "/docs/-x", "/docs/alpha/steps/--yes", "/api/docs/alpha/state?step=--yes"):
        assert get(app, path).status == 400, path
    assert get(app, "/api/test-path/a/b.png").json() == {"path": "a/b.png"}       # {path} may hold slashes


def test_pages_serve_the_shell_and_head_has_no_body(served):
    app = signed_in(served())
    for path in ("/", "/documents", "/templates", "/templates/post", "/settings", "/instructions", "/docs/alpha",
                 "/docs/alpha/steps/s001", "/docs/alpha/steps/s261213184036-pat"):
        r = get(app, path)
        assert r.status == 200, path
        assert r.header("Content-Type").startswith("text/html")
        assert '<meta name="dk-csrf"' in r.text and "<!--DK:PAGES-->" in r.text
        assert request(app.port, "HEAD", path, cookie(app)).body == b""
    for path in ("/nothing", "/docs/alpha/steps", "/api/nothing"):
        r = get(app, path)
        assert r.status == 404 and "error" in r.json()


def test_the_shell_names_a_named_instance(served):
    s = served("prod")
    app = signed_in(s)
    r = get(app, "/")
    assert '<meta name="dk-instance" content="prod">' in r.text
    assert get(app, "/api/version").json()["instance"] == "prod"


def test_events_stream_reaches_a_signed_in_reader(served):
    app = signed_in(served())
    conn = http.client.HTTPConnection("127.0.0.1", app.port, timeout=10)
    conn.putrequest("GET", "/api/events", skip_host=True)
    conn.putheader("Host", f"127.0.0.1:{app.port}")
    conn.putheader("Cookie", app.cookies)
    conn.endheaders()
    r = conn.getresponse()
    try:
        assert r.status == 200 and r.getheader("Content-Type").startswith("text/event-stream")
        assert r.getheader("Cache-Control") == "no-store"
        assert r.readline() == b": connected\n"
        r.readline()
        events.publish("docs", n=7)
        lines = []
        while b"data:" not in b"".join(lines):
            lines.append(r.readline())
        assert b"event: docs" in b"".join(lines) and b'{"n": 7}' in b"".join(lines)
    finally:
        conn.close()
    assert request(app.port, "GET", "/api/events").status == 401                      # not without a session


def test_the_site_preview_is_single_user_and_read_only(served, tmp_path, monkeypatch):
    (tmp_path / "responses.json").write_text("[]")
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(tmp_path / "responses.json"))
    ws = tmp_path / "ws-site"
    ws.mkdir()
    (ws / "dockitchen.workspace.yaml").write_text("")
    (ws / "site").mkdir()
    (ws / "site" / "index.md").write_text("---\ntitle: Home\n---\nHello from the site.\n")
    s = served(workspace=ws)
    app = signed_in(s)
    web_state = s["app"].state.web
    sp = web_state.site_port
    assert sp and sp != app.port
    r = request(sp, "GET", "/", host=f"127.0.0.1:{sp}")
    assert r.status == 200 and "Hello from the site." in r.text
    assert request(sp, "POST", "/", {"Content-Type": "application/json"}, "{}", host=f"127.0.0.1:{sp}").status == 405
    assert get(app, "/api/documents").json()["site_url"] == f"http://127.0.0.1:{sp}/"
    out = web_state.site_out
    assert out.is_dir() and ws not in out.parents
    s["app"].state.web.stopping.set()
    web.stop(s["app"])
    assert not out.exists() and web_state.site_port is None


# ---------- B2: a job the web app starts goes through the server's rules (the executor), as an MCP job does

def _job_rows(s):
    from sqlalchemy import select

    from dockitchen.server.models import Job
    with s["app"].state.sessionmaker() as db:
        return list(db.scalars(select(Job)))


def test_a_web_started_job_carries_the_resolved_backend_and_the_account(served):
    from dockitchen.server.config import resolved_backend
    s = served()
    app = signed_in(s)
    r = post(app, "/api/docs/brief-only/draft")
    assert r.status == 200, r.text
    rows = _job_rows(s)
    assert [(j.id, j.tool, j.doc, j.requester_id, j.via, j.backend) for j in rows] == [
        (r.json()["job"], "draft", "brief-only", "owner", "app", resolved_backend(s["cfg"]))]
    assert r.json()["status"] in ("queued", "running")


def test_a_web_started_job_over_budget_is_refused(served):
    from dataclasses import replace

    from dockitchen.server.config import Budgets
    s = served()
    app = signed_in(s)
    ex = s["app"].state.executor
    ex.cfg = replace(ex.cfg, budgets=Budgets(daily_calls=0, api_monthly_usd=500.0))
    r = post(app, "/api/docs/brief-only/draft")
    assert r.status == 429, r.text
    assert "budget" in r.json()["error"]
    assert _job_rows(s) == []


def test_a_second_web_job_on_a_busy_document_is_409_with_the_busy_answer(served):
    s = served()
    app = signed_in(s)
    first = post(app, "/api/docs/brief-only/draft")
    assert first.status == 200, first.text
    r = post(app, "/api/docs/brief-only/draft")
    body = r.json()
    assert r.status == 409 and body["job"] == first.json()["job"] and body["busy"] is True     # the busy answer (Task 21)
    assert body["error"].startswith("Busy: Owner (in the web app) is running First draft")


def test_a_route_may_only_tighten_the_csp_with_a_sandbox_that_runs_nothing(served):
    sandbox = "sandbox; default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'"
    for n, (policy, kept) in enumerate(((sandbox, True), ("sandbox allow-scripts allow-same-origin; default-src 'none'", False),
                         ("sandbox allow-scripts", False), ("SANDBOX allow-same-origin", False),
                         ("default-src *", False))):
        routes.route("GET", "/api/test-csp")(lambda req, p=policy: Raw(b"<svg/>", "image/svg+xml", {"Content-Security-Policy": p}))
        try:
            app = signed_in(served(f"csp{n}"))
            csp = get(app, "/api/test-csp").header("Content-Security-Policy")
        finally:
            routes.ROUTES[:] = [r for r in routes.ROUTES if r.pattern != "/api/test-csp"]
        assert (csp == policy) is kept, (policy, csp)
        if not kept:
            assert csp.startswith("default-src 'self'; script-src 'self' 'nonce-")
