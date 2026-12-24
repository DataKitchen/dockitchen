"""Step 2.6 M1, Task 13: `dockitchen serve` serves a FastAPI app. The middleware (body limit, security headers and the
CSP nonce, HostGate, HttpsOnly), the HTTPS-only rule and its one single-user loopback exception (C3), trusted-proxy
handling, /api/version, and the `served` fixture."""
from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
import yaml
from fastapi import Request
from fastapi.responses import StreamingResponse

from dockitchen import __version__, portable
from dockitchen.server import config as server_config

from .conftest import free_port, start_uvicorn, stop_uvicorn

pwd = pytest.importorskip("pwd", reason="POSIX server")

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

PUBLIC = "dk.example.com"


# ---- helpers

def raw(port: int, method: str, path: str, host: str | None | bool = True, headers: dict | None = None,
        body: bytes | None = None) -> tuple[int, list[tuple[str, str]], bytes]:
    """One request over a socket. `host=True`: `Host: 127.0.0.1:<port>`; a string: that Host; None: no Host header
    (sent as HTTP/1.0, which allows it). Returns (status, headers, body)."""
    version = "HTTP/1.0" if host is None else "HTTP/1.1"
    lines = [f"{method} {path} {version}"]
    if host is True:
        lines.append(f"Host: 127.0.0.1:{port}")
    elif host:
        lines.append(f"Host: {host}")
    for k, v in (headers or {}).items():
        lines.append(f"{k}: {v}")
    if body is not None:
        lines.append(f"Content-Length: {len(body)}")
    lines.append("Connection: close")
    data = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + (body or b"")
    with socket.create_connection(("127.0.0.1", port), timeout=15) as s:
        try:
            s.sendall(data)
        except (BrokenPipeError, ConnectionResetError):
            pass                    # the server answered (413) before reading the whole body
        chunks = []
        while True:
            try:
                b = s.recv(65536)
            except ConnectionResetError:
                break
            if not b:
                break
            chunks.append(b)
    head, _, rest = b"".join(chunks).partition(b"\r\n\r\n")
    status_line, *header_lines = head.decode("latin-1").split("\r\n")
    hdrs = [tuple(x.strip() for x in h.split(":", 1)) for h in header_lines if ":" in h]
    return int(status_line.split()[1]), hdrs, rest


def header_all(headers: list[tuple[str, str]], name: str) -> list[str]:
    return [v for k, v in headers if k.lower() == name.lower()]


def proxied_cfg(tmp_path: Path, **over) -> server_config.ServerConfig:
    """A multi-user instance behind nginx on 127.0.0.1, as in the deployment."""
    base = dict(state_dir=tmp_path / "state", workspace=tmp_path / "ws", instance="team", host="127.0.0.1",
                port=8765, single_user=False, public_url=f"https://{PUBLIC}", trusted_proxies=("127.0.0.1",))
    return server_config.ServerConfig(**{**base, **over})


def make_app(cfg):
    from dockitchen import server
    app = server.create_app(cfg, executor=MagicMock(), keys=MagicMock())

    @app.get("/echo")
    def echo(request: Request):
        return {"client": request.client.host if request.client else None, "scheme": request.url.scheme,
                "nonce": request.state.csp_nonce}
    return app


def call(app, method: str, path: str, *, client: str = "127.0.0.1", scheme: str = "http", host: str = PUBLIC,
         headers: dict | None = None, body: bytes | None = None) -> httpx.Response:
    """One request into the app in this process, from `client`, as if it arrived over `scheme`."""
    async def go():
        transport = httpx.ASGITransport(app=app, client=(client, 40123))
        async with httpx.AsyncClient(transport=transport, base_url=f"{scheme}://{host}") as c:
            return await c.request(method, path, headers=headers, content=body)
    return asyncio.run(go())


def serve_config_file(tmp_path: Path, name: str, **over) -> Path:
    ws = tmp_path / f"ws-{name}"
    ws.mkdir(parents=True, exist_ok=True)
    data = {"instance": name, "port": free_port(), "single_user": True, "state_dir": str(tmp_path / f"state-{name}"),
            "workspace": str(ws), **over}
    f = tmp_path / f"{name}.yaml"
    f.write_text(yaml.safe_dump(data))
    return f


def run_serve(f: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "dockitchen", "serve", "--config", str(f), *args],
                          capture_output=True, text=True, timeout=90, env={**os.environ, **(env or {})})


# ---- the HTTPS-only rule

@pytest.mark.parametrize("check_only", [True, False])
def test_bad_trusted_proxy_refused_before_postgres(tmp_path, check_only):
    f = serve_config_file(tmp_path, "badproxy", trusted_proxy="nginx.local", single_user=False,
                          public_url="https://dk.example.com")
    env = {"DOCKITCHEN_PORTS_DIR": str(tmp_path / "ports")}
    if check_only:
        env["DOCKITCHEN_SERVE_CHECK_ONLY"] = "1"
    r = run_serve(f, env=env)
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert "nginx.local" in r.stderr and "not an IP address" in r.stderr
    assert not (tmp_path / "state-badproxy" / "pgdata").exists()


@pytest.mark.parametrize("check_only", [True, False])
def test_unknown_code_approval_refused_at_start(tmp_path, check_only):
    f = serve_config_file(tmp_path, "approval", code_approval="sometimes")
    env = {"DOCKITCHEN_PORTS_DIR": str(tmp_path / "ports")}
    if check_only:
        env["DOCKITCHEN_SERVE_CHECK_ONLY"] = "1"
    r = run_serve(f, env=env)
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert "code_approval 'sometimes' must be one of: ask, off" in r.stderr
    assert not (tmp_path / "state-approval" / "pgdata").exists()


def test_host_with_one_trailing_dot_is_the_same_host(tmp_path):
    app = make_app(proxied_cfg(tmp_path))
    fwd = {"X-Forwarded-Proto": "https"}
    assert call(app, "GET", "/api/version", host=f"{PUBLIC}.", headers=fwd).status_code == 200
    assert call(app, "GET", "/api/version", host=f"{PUBLIC}..", headers=fwd).status_code == 421


def test_non_loopback_without_tls_refused(tmp_path):
    f = serve_config_file(tmp_path, "open", public_url="https://dk.example.com", single_user=False)
    r = run_serve(f, "--bind", "0.0.0.0", env={"DOCKITCHEN_PORTS_DIR": str(tmp_path / "ports")})
    assert r.returncode == 2, r.stderr
    assert "not loopback" in r.stderr and "tls_cert" in r.stderr
    assert not (tmp_path / "state-open" / "pgdata").exists()


@pytest.mark.parametrize("bind", ["0.0.0.0", "192.168.1.5"])
def test_single_user_bind_non_loopback_refused(tmp_path, bind):
    """SECURITY.md server-local-only: `--single-user --bind <not loopback>` exits 2 before Postgres starts and says to
    use team mode, even with TLS files and an https public_url, so a single-user server never listens on another
    interface."""
    cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
    cert.write_text("x")
    key.write_text("x")
    f = serve_config_file(tmp_path, "lone", public_url="https://dk.example.com", single_user=False)
    r = run_serve(f, "--single-user", "--bind", bind, "--tls-cert", str(cert), "--tls-key", str(key),
                  env={"DOCKITCHEN_PORTS_DIR": str(tmp_path / "ports")})
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert "single-user mode listens on 127.0.0.1, ::1 or localhost only" in r.stderr
    assert "team mode" in r.stderr, r.stderr
    assert not (tmp_path / "state-lone" / "pgdata").exists()


def test_loopback_single_user_plain_http_ok(served):
    s = served()
    r = httpx.get(s["url"] + "/api/version", follow_redirects=False)
    assert r.status_code == 200
    assert "strict-transport-security" not in r.headers
    assert s["url"].startswith("http://127.0.0.1:")


def test_loopback_single_user_http_mcp_not_refused(served):
    s = served()
    for method in ("GET", "POST"):
        status, headers, _ = raw(s["port"], method, "/mcp", body=b"{}" if method == "POST" else None,
                                 headers={"Content-Type": "application/json"})
        assert status not in (403, 307, 308), (method, status)
        assert not header_all(headers, "Location")
        assert not header_all(headers, "Strict-Transport-Security")


def test_http_mcp_403_outside_single_user_loopback(tmp_path):
    app = make_app(proxied_cfg(tmp_path))
    fwd = {"X-Forwarded-Proto": "http"}
    assert call(app, "POST", "/mcp", headers=fwd, body=b"{}").status_code == 403
    r = call(app, "GET", "/", headers=fwd)
    assert r.status_code == 308
    assert r.headers["location"] == f"https://{PUBLIC}/"
    # single_user on, but behind the proxy: still no exception (C3 is loopback with no proxy only)
    app = make_app(proxied_cfg(tmp_path, single_user=True))
    assert call(app, "POST", "/mcp", headers=fwd, body=b"{}").status_code == 403


def test_bad_host_421(served):
    s = served()
    port = s["port"]
    for host in (f"evil.example:{port}", f"127.0.0.1:{port + 1}", "127.0.0.1", f"localhost.evil:{port}", "localhost",
                 f"[::1]:{port}", None):
        for path in ("/", "/?t=x", "/api/workspace", "/static/core.js", "/api/version", "/mcp"):
            status, headers, _ = raw(port, "GET", path, host=host)
            assert status == 421, (host, path)
            assert not header_all(headers, "Set-Cookie")
    assert raw(port, "GET", "/api/version", host=f"localhost:{port}")[0] == 200
    assert raw(port, "GET", "/api/version", host=f"127.0.0.1:{port}")[0] == 200


def test_bad_host_421_behind_the_proxy(tmp_path):
    app = make_app(proxied_cfg(tmp_path))
    fwd = {"X-Forwarded-Proto": "https"}
    assert call(app, "GET", "/api/version", headers=fwd).status_code == 200
    for host in ("evil.example", "127.0.0.1:8765", "localhost:8765", f"{PUBLIC}.evil"):
        assert call(app, "GET", "/api/version", host=host, headers=fwd).status_code == 421, host


def test_forwarded_http_redirects_and_mcp_never_served_over_http(tmp_path):
    app = make_app(proxied_cfg(tmp_path))
    for fwd in ({"X-Forwarded-Proto": "http"}, {}):       # forwarded as http, or nothing said: plain http either way
        r = call(app, "GET", "/documents/a b?x=1&y=%2F", headers=fwd)
        assert r.status_code == 308, fwd
        assert r.headers["location"] == f"https://{PUBLIC}/documents/a%20b?x=1&y=%2F"
        assert "strict-transport-security" not in r.headers
        for method in ("GET", "POST", "DELETE"):
            for path in ("/mcp", "/mcp/", "/mcp/x"):
                r = call(app, method, path, headers=fwd, body=b"{}" if method == "POST" else None)
                assert r.status_code == 403, (fwd, method, path)
                assert "location" not in r.headers
    # forwarded as https, /mcp reaches the app (404 until Task 19)
    assert call(app, "POST", "/mcp", headers={"X-Forwarded-Proto": "https"}, body=b"{}").status_code not in (403, 308)


def test_hsts_on_https(tmp_path):
    app = make_app(proxied_cfg(tmp_path))
    r = call(app, "GET", "/api/version", headers={"X-Forwarded-Proto": "https"})
    assert r.status_code == 200
    assert r.headers.get_list("strict-transport-security") == ["max-age=31536000"]
    r = call(app, "GET", "/nope", headers={"X-Forwarded-Proto": "https"})          # on errors too
    assert r.status_code == 404 and r.headers["strict-transport-security"] == "max-age=31536000"
    # TLS straight from uvicorn (tls_cert/tls_key, no proxy): the scheme is https
    direct = make_app(proxied_cfg(tmp_path, host="0.0.0.0", trusted_proxies=(), public_url=f"https://{PUBLIC}:8443",
                                  tls_cert=tmp_path / "c.pem", tls_key=tmp_path / "k.pem"))
    r = call(direct, "GET", "/api/version", client="198.51.100.7", scheme="https", host=f"{PUBLIC}:8443")
    assert r.status_code == 200 and r.headers["strict-transport-security"] == "max-age=31536000"


def test_forwarded_headers_ignored_from_untrusted_address(tmp_path):
    app = make_app(proxied_cfg(tmp_path))
    spoof = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.9"}
    r = call(app, "GET", "/echo", client="10.0.0.5", headers=spoof)
    assert r.status_code == 308 and "strict-transport-security" not in r.headers
    assert call(app, "POST", "/mcp", client="10.0.0.5", headers=spoof, body=b"{}").status_code == 403
    # from the trusted proxy the same headers count: https, and the client is the forwarded address
    r = call(app, "GET", "/echo", headers=spoof)
    assert r.status_code == 200
    assert r.json()["client"] == "203.0.113.9" and r.json()["scheme"] == "https"
    # a chain: the client is the rightmost address that is not a trusted proxy
    r = call(app, "GET", "/echo", headers={"X-Forwarded-Proto": "https",
                                           "X-Forwarded-For": "198.51.100.1, 203.0.113.9, 127.0.0.1"})
    assert r.json()["client"] == "203.0.113.9"
    # a garbage entry never makes the client the proxy: the nearest valid entry to its right counts
    r = call(app, "GET", "/echo", headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "not-an-ip, 203.0.113.9"})
    assert r.json()["client"] == "203.0.113.9"
    r = call(app, "GET", "/echo", headers={"X-Forwarded-Proto": "https",
                                           "X-Forwarded-For": "203.0.113.9, x, 198.51.100.4, 127.0.0.1"})
    assert r.json()["client"] == "198.51.100.4"
    # nothing valid to the right of the garbage: the client is unknown, never the proxy's loopback address
    for xff in ("x", "x, 127.0.0.1"):
        r = call(app, "GET", "/echo", headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": xff})
        assert r.status_code == 200 and r.json()["client"] is None, xff
    # a spoofed loopback entry on the left is just an earlier hop
    r = call(app, "GET", "/echo", headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "127.0.0.1, 203.0.113.9"})
    assert r.json()["client"] == "203.0.113.9"
    # from an untrusted peer the header counts for nothing, garbage or not
    for xff in ("x", "not-an-ip, 203.0.113.9", "127.0.0.1"):
        r = call(app, "GET", "/echo", client="10.0.0.5", host=PUBLIC, scheme="https", headers={"X-Forwarded-For": xff})
        assert r.json()["client"] == "10.0.0.5", xff
    # with no trusted proxy configured, a loopback peer's forwarded headers are ignored too
    local = make_app(proxied_cfg(tmp_path, trusted_proxies=(), single_user=True, public_url="http://127.0.0.1:8765"))
    r = call(local, "GET", "/echo", host="127.0.0.1:8765", headers=spoof)
    assert r.status_code == 200 and r.json() == {**r.json(), "client": "127.0.0.1", "scheme": "http"}
    assert "strict-transport-security" not in r.headers


def test_trusted_proxy_string_still_counts(tmp_path):
    app = make_app(proxied_cfg(tmp_path, trusted_proxies=(), trusted_proxy="127.0.0.1"))
    r = call(app, "GET", "/echo", headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.9"})
    assert r.status_code == 200 and r.json()["client"] == "203.0.113.9"


# ---- ports, version, headers

def test_port_in_use_names_holding_instance(served, tmp_path):
    s = served("team")
    f = serve_config_file(tmp_path, "other", port=s["port"])
    r = run_serve(f, env={"DOCKITCHEN_PORTS_DIR": os.environ["DOCKITCHEN_PORTS_DIR"]})
    assert r.returncode == 2, r.stderr
    assert "team" in r.stderr and str(s["port"]) in r.stderr
    assert not (tmp_path / "state-other" / "pgdata").exists()


def test_version_endpoint(served):
    s = served("team")
    r = httpx.get(s["url"] + "/api/version")
    assert r.status_code == 200
    assert r.json() == {"version": __version__, "instance": "team", "draining": False}
    assert r.headers["cache-control"] == "no-store"


def test_one_csp_header(served):
    s = served()
    port = s["port"]
    big = b"x" * (1024 * 1024 + 1)
    cases = [("GET", "/api/version", True, None, 200), ("GET", "/nope", True, None, 404),
             ("GET", "/api/version", "evil.example", None, 421),
             ("POST", "/api/anything", True, big, 413), ("POST", "/mcp", True, b"{}", None)]
    nonces = set()
    for method, path, host, body, want in cases:
        status, headers, _ = raw(port, method, path, host=host, body=body,
                                 headers={"Content-Type": "application/json"} if body else None)
        if want is not None:
            assert status == want, (method, path, status)
        csp = header_all(headers, "Content-Security-Policy")
        assert len(csp) == 1, (method, path, csp)
        assert "script-src 'self' 'nonce-" in csp[0] and "frame-ancestors 'self'" in csp[0]
        nonces.add(csp[0])
        for name, value in (("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
                            ("X-Frame-Options", "SAMEORIGIN"), ("Cross-Origin-Opener-Policy", "same-origin"),
                            ("Cross-Origin-Resource-Policy", "same-origin")):
            assert header_all(headers, name) == [value], (path, name)
    assert len(nonces) == len(cases)                     # a fresh nonce per response


def test_nonce_in_request_state_matches_the_header(tmp_path):
    app = make_app(proxied_cfg(tmp_path))
    seen = set()
    for _ in range(3):
        r = call(app, "GET", "/echo", headers={"X-Forwarded-Proto": "https"})
        nonce = r.json()["nonce"]
        assert len(nonce) >= 16 and f"'nonce-{nonce}'" in r.headers["content-security-policy"]
        seen.add(nonce)
    assert len(seen) == 3


def test_body_limit(tmp_path):
    app = make_app(proxied_cfg(tmp_path))
    fwd = {"X-Forwarded-Proto": "https", "Content-Type": "application/json"}
    over = b"x" * (1024 * 1024 + 1)
    r = call(app, "POST", "/api/docs/a/comment.add", headers=fwd, body=over)
    assert r.status_code == 413 and len(r.headers.get_list("content-security-policy")) == 1
    assert call(app, "POST", "/api/docs/a/comment.add", headers=fwd, body=b"x" * 1024 * 1024).status_code != 413
    image = b"x" * 13_000_000                             # an image.add body may be up to 14,000,000 bytes
    assert call(app, "POST", "/api/docs/a/image.add", headers=fwd, body=image).status_code != 413
    assert call(app, "POST", "/api/docs/a/image.add", headers=fwd, body=b"x" * 14_000_001).status_code == 413
    assert call(app, "POST", "/api/docs/a/b/image.add", headers=fwd, body=image).status_code == 413


def test_streaming_response_passes_through_chunk_by_chunk(tmp_path, monkeypatch):
    """MCP and live updates are SSE: no middleware may hold a streaming body back until it ends."""
    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    port = free_port()
    cfg = proxied_cfg(tmp_path, single_user=True, trusted_proxies=(), public_url=f"http://127.0.0.1:{port}",
                      port=port)
    app = make_app(cfg)
    release = threading.Event()

    @app.get("/api/stream")
    async def stream():
        async def gen():
            yield b"data: first\n\n"
            while not release.is_set():                   # the second chunk waits until the first was read
                await asyncio.sleep(0.02)
            yield b"data: second\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")

    srv = start_uvicorn(cfg, app)
    try:
        with httpx.stream("GET", f"http://127.0.0.1:{port}/api/stream", timeout=10) as r:
            assert r.status_code == 200
            assert len(r.headers.get_list("content-security-policy")) == 1
            chunks = r.iter_raw()
            assert next(chunks) == b"data: first\n\n"      # arrives while the generator is still blocked
            release.set()
            assert b"".join(chunks) == b"data: second\n\n"
    finally:
        release.set()
        stop_uvicorn(srv)


def test_served_fixture_two_instances(served):
    a, b = served("a"), served("b")
    assert a["port"] != b["port"]
    for s in (a, b):
        assert s["url"] == f"http://127.0.0.1:{s['port']}"
        assert s["cfg"].mcp_url == s["url"] + "/mcp"
        assert httpx.get(s["url"] + "/api/version").json()["instance"] == s["cfg"].instance
    assert a["cfg"].state_dir != b["cfg"].state_dir and a["cfg"].workspace != b["cfg"].workspace
    real = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".dockitchen" / "ports"
    for s in (a, b):
        assert not (real / f"{s['port']}.lock").exists()
        assert (Path(os.environ["DOCKITCHEN_PORTS_DIR"]) / f"{s['port']}.lock").exists()


# ---- the CLI flags

def test_cli_flags(tmp_path):
    from dockitchen.server import cli
    f = serve_config_file(tmp_path, "flags")
    cfg = cli.build_config(["--config", str(f), "--database-url", "postgresql://u@h/db", "--tls-cert", "~/c.pem",
                            "--tls-key", "~/k.pem", "--trusted-proxy", "127.0.0.1", "--trusted-proxy", "10.0.0.2"])
    assert cfg.database_url == "postgresql://u@h/db"
    assert cfg.tls_cert == Path("~/c.pem").expanduser() and cfg.tls_key == Path("~/k.pem").expanduser()
    assert cfg.trusted_proxies == ("127.0.0.1", "10.0.0.2")


def test_cli_single_user_fills_public_url(tmp_path):
    from dockitchen.server import cli
    f = serve_config_file(tmp_path, "solo", single_user=False)
    cfg = cli.build_config(["--config", str(f), "--single-user"])
    assert cfg.public_url == f"http://127.0.0.1:{cfg.port}"


def test_uvicorn_config_trusts_no_forwarded_headers_itself(tmp_path):
    """uvicorn's own proxy-header handling trusts 127.0.0.1 by default: HttpsOnly decides, so it is off."""
    from dockitchen import server
    cfg = proxied_cfg(tmp_path, tls_cert=tmp_path / "c.pem", tls_key=tmp_path / "k.pem")
    c = server.uvicorn_config(cfg, MagicMock())
    assert c.proxy_headers is False and c.server_header is False
    assert c.ssl_certfile == str(tmp_path / "c.pem") and c.ssl_keyfile == str(tmp_path / "k.pem")
    assert c.host == "127.0.0.1" and c.port == 8765 and c.workers in (None, 1)


# ---- prepare (carried from Task 12's review)

def test_prepare_failure_undoes_every_step(tmp_path, monkeypatch):
    from dockitchen.server import db, dbupgrade, pg, statedir
    from dockitchen import server
    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    stopped, engine = [], MagicMock()
    monkeypatch.setattr(pg, "start", lambda d: "postgresql://nowhere/x")
    monkeypatch.setattr(pg, "stop", lambda d=None: stopped.append(d))
    monkeypatch.setattr(db, "init_engine", lambda uri: engine)

    def boom(_engine):
        raise RuntimeError("upgrade failed")
    monkeypatch.setattr(dbupgrade, "upgrade", boom)
    cfg = proxied_cfg(tmp_path, single_user=True, trusted_proxies=(), public_url="", port=free_port(), instance="x")
    with pytest.raises(RuntimeError, match="upgrade failed"):
        server.prepare(cfg)
    assert stopped == [cfg.state_dir / "pgdata"]
    engine.dispose.assert_called_once()
    statedir.acquire(cfg.state_dir, instance="x").close()                       # the state lock is free
    statedir.claim_port("x", cfg.port, cfg.state_dir).close()                    # and so is the port


def test_prepare_hands_its_result_over_before_returning(tmp_path, monkeypatch, pg):
    """A signal landing after prepare() is done but before run() has its result still finds it to close."""
    from dockitchen import server
    from dockitchen.server import statedir
    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setenv("DOCKITCHEN_SERVER", "1")
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = proxied_cfg(tmp_path, single_user=True, trusted_proxies=(), public_url="", port=free_port(),
                      instance="held", database_url=pg)

    class Interrupted(list):
        def append(self, item):
            super().append(item)
            raise KeyboardInterrupt                      # the signal, right after the hand-over

    held = Interrupted()
    with pytest.raises(KeyboardInterrupt):
        server.prepare(cfg, held)
    assert len(held) == 1 and isinstance(held[0], server.Prepared)
    held[0].close()                                      # what run() does with it: safe after prepare's own undo
    statedir.acquire(cfg.state_dir, instance="held").close()

    plain: list = []
    p = server.prepare(cfg, plain)
    try:
        assert plain == [p]
    finally:
        p.close()
