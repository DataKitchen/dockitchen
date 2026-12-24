"""The image upload link through a real server (0.6.2, H): `image_upload` over MCP answers a curl command; running it
sends the file to `PUT /mcp/upload/<id>` with no session and no MCP token, only the single-use upload token; then
`add_image` with `upload: <id>` puts the picture in. The token never reaches a log line, the access log included."""
from __future__ import annotations

import logging
import shlex
import shutil
import subprocess
import time

import httpx
import pytest

import json_cases
from dockitchen import portable, uploads
from dockitchen.engine.steps import list_steps
from dockitchen.server import accounts
from dockitchen.server.models import Account
from server.mcp_helpers import VersionedRaw, token_for

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002"
                    "000001e221bc330000000049454e44ae426082")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    f = json_cases.build(tmp_path / "cases")
    for k in json_cases.UNSET:
        monkeypatch.delenv(k, raising=False)
    for k, v in f.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(f.root)
    return f


@pytest.fixture
def server(ws, served):
    return served(workspace=ws.root)


@pytest.fixture
def client(server):
    c = VersionedRaw(server["url"], token_for(server))
    c.initialize()
    yield c
    c.close()


def _link(client) -> dict:
    r = client.tool("image_upload", doc="alpha")
    assert r["isError"] is False, r
    return r["structuredContent"]


def _token(out) -> str:
    argv = shlex.split(out["curl"])
    return next(a for a in argv if a.startswith(uploads.TOKEN_HEADER + ": ")).split(": ", 1)[1]


def _put(out, data=PNG, token=None) -> httpx.Response:
    return httpx.put(out["url"], content=data, timeout=30,
                     headers={uploads.TOKEN_HEADER: token if token is not None else _token(out),
                              "Content-Type": "application/octet-stream"})


@pytest.fixture
def logged(ws, tmp_path):
    """A server logging at INFO, and every line any logger writes (the access log too) while the test runs."""
    from .harness import serving
    lines: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    handler = Grab(level=logging.DEBUG)
    names = ("", "uvicorn", "uvicorn.access", "uvicorn.error", "dockitchen", "mcp")
    levels = {n: logging.getLogger(n).level for n in names}
    with serving(tmp_path / "srv", ws.root, log_level="info") as info:
        for n in names:     # after uvicorn's logging setup, which replaces a logger's handlers
            logging.getLogger(n).addHandler(handler)
            if n in ("dockitchen", ""):
                logging.getLogger(n).setLevel(logging.INFO)
        try:
            info["lines"] = lines
            yield info
        finally:
            for n in names:
                logging.getLogger(n).removeHandler(handler)
                logging.getLogger(n).setLevel(levels[n])


@pytest.mark.skipif(shutil.which("curl") is None, reason="needs curl")
def test_the_curl_command_sends_the_file_and_add_image_takes_it(logged, ws, tmp_path):
    client = VersionedRaw(logged["url"], token_for(logged))
    client.initialize()
    try:
        out = _link(client)
        picture = tmp_path / "my picture.png"
        picture.write_bytes(PNG)
        argv = shlex.split(out["curl"])
        argv[argv.index("@FILE")] = "@" + str(picture)
        done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0 and '"type":"png"' in done.stdout.replace(" ", ""), (done.stdout, done.stderr)
        r = client.tool("add_image", doc="alpha", target="p1", alt="A dot", upload=out["upload"])
        assert r["isError"] is False, r
        assert (ws.docs / "alpha" / r["structuredContent"]["image"]).read_bytes() == PNG
        assert list_steps("alpha")[-1].id == r["structuredContent"]["step"]
        assert _put(out).status_code == 403                 # used up and gone; the refusal is logged too
    finally:
        client.close()
    time.sleep(0.3)                     # uvicorn logs the access line just after the response
    text = "\n".join(logged["lines"])
    assert f"/mcp/upload/{out['upload']}" in text           # the access log saw the request ...
    assert _token(out) not in text                          # ... but never the token


def test_reused_token_refused(client):
    out = _link(client)
    assert _put(out).status_code == 200
    r = _put(out)
    assert r.status_code == 409 and "already used" in r.json()["error"]


def test_wrong_or_missing_token_refused(client):
    out = _link(client)
    assert _put(out, token="nope").status_code == 403
    assert _put(out, token="").status_code == 403
    assert _put(out).status_code == 200                     # the right one still works


def test_expired_token_refused(client, monkeypatch):
    out = _link(client)
    real = time.time
    monkeypatch.setattr(uploads.time, "time", lambda: real() + uploads.TTL_S + 1)
    r = _put(out)
    assert r.status_code in (403, 410), r.text
    monkeypatch.undo()


def test_oversize_refused(client):
    out = _link(client)
    r = _put(out, PNG + b"\x00" * 10_000_000)
    assert r.status_code == 413
    assert _put(out).status_code == 200                     # a refused file does not use the link up


def test_svg_refused(client):
    out = _link(client)
    r = _put(out, b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')
    assert r.status_code == 415 and "PNG, JPEG, WebP or GIF" in r.json()["error"]


def test_wrong_document_refused(client):
    out = _link(client)
    assert _put(out).status_code == 200
    made = client.tool("new_document", doc="other", template="post", inputs={"title": "Other"})
    assert made["isError"] is False, made
    r = client.tool("add_image", doc="other", target="p1", alt="X", upload=out["upload"])
    assert r["isError"] and "another document" in r["structuredContent"]["error"], r
    r = client.tool("add_image", doc="alpha", target="p1", alt="X", upload=out["upload"])
    assert r["isError"] is False, r


def test_wrong_person_refused(client, server):
    out = _link(client)
    assert _put(out).status_code == 200
    with server["app"].state.sessionmaker() as db:
        bea = accounts.create(db, "bea@example.org", "Bea", "password", "user", password="bea has a long password",
                              approved_by="owner")
        db.commit()
        bea = db.get(Account, bea.id)
    b = VersionedRaw(server["url"], server["pat"](account=bea))
    b.initialize()
    try:
        r = b.tool("add_image", doc="alpha", target="p1", alt="X", upload=out["upload"])
        assert r["isError"] and "no upload" in r["structuredContent"]["error"], r
    finally:
        b.close()
    r = client.tool("add_image", doc="alpha", target="p1", alt="X", upload=out["upload"])
    assert r["isError"] is False, r


def test_upload_route_refuses_a_browser_from_another_site(client):
    out = _link(client)
    r = httpx.put(out["url"], content=PNG, timeout=30,
                  headers={uploads.TOKEN_HEADER: _token(out), "Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert _put(out).status_code == 200
