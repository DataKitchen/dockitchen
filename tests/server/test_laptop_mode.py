"""0.5.3 Task 4: `laptop: true`, the server `dockitchen start` writes and runs. Single user on loopback, the owner made
from the computer's login without asking, a one-time launch link instead of a password, and the model key read from
`<state dir>/secrets.env` (mode 0600)."""
from __future__ import annotations

import argparse
import io
import logging
import os
import shutil
import stat
import time
from dataclasses import replace

import httpx
import pytest
from sqlalchemy import func, select

from dockitchen import portable
from dockitchen.server import config, laptop
from dockitchen.server.config import ModelSetting, ServerConfig

from .harness import free_port, start_uvicorn, stop_uvicorn

POSIX = pytest.mark.skipif(portable.WINDOWS, reason="POSIX file modes and server")


def _cfg(tmp_path, **over) -> ServerConfig:
    port = over.pop("port", 8765)
    base = dict(state_dir=tmp_path / "state", workspace=tmp_path / "ws", instance="laptop", port=port,
                single_user=True, laptop=True, public_url=f"http://127.0.0.1:{port}")
    return ServerConfig(**{**base, **over})


# ---- config

def _ns(path):
    return argparse.Namespace(config=str(path))


def test_load_reads_laptop_and_records_the_file(tmp_path):
    p = tmp_path / "server.yaml"
    p.write_text(f"instance: laptop\nlaptop: true\nsingle_user: true\nstate_dir: {tmp_path}/s\n"
                 f"workspace: {tmp_path}/w\n")
    cfg = config.load(_ns(p), {})
    assert cfg.laptop is True and cfg.config_path == p.resolve()
    assert config.load(argparse.Namespace(config=None), {"HOME": str(tmp_path)}).config_path is None
    off = tmp_path / "team.yaml"
    off.write_text("public_url: https://dk.example.com\n")
    assert config.load(_ns(off), {}).laptop is False


@pytest.mark.parametrize("over, key", [
    ({"single_user": False}, "single_user"),
    ({"host": "0.0.0.0"}, "host"),
    ({"trusted_proxies": ("10.0.0.1",)}, "trusted_proxies"),
    ({"trusted_proxy": "10.0.0.1"}, "trusted_proxies"),
    ({"tls_cert": "c.pem", "tls_key": "k.pem"}, "tls_cert"),
    ({"signin": config.SignIn(google_domain="example.com")}, "signin.google_domain"),
])
def test_laptop_requires_single_user_and_loopback(tmp_path, over, key):
    if "tls_cert" in over:
        over = {k: tmp_path / v for k, v in over.items()}
    cfg = _cfg(tmp_path, **over)
    with pytest.raises(ValueError) as e:
        config.validate(cfg)
    assert str(e.value).startswith("laptop mode runs on this computer only: ") and key in str(e.value)


def test_a_good_laptop_config_passes(tmp_path):
    config.validate(_cfg(tmp_path))
    config.validate(_cfg(tmp_path, host="localhost"))


def test_off_laptop_nothing_changes(tmp_path):
    cfg = _cfg(tmp_path, laptop=False)
    config.validate(cfg)        # an ordinary single-user server, as in 0.5.2


# ---- secrets file

@POSIX
def test_secrets_file_mode_and_atomic_write(tmp_path):
    p = tmp_path / "secrets.env"
    laptop.write_secret(p, "ANTHROPIC_API_KEY", "sk-ant-test")
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert laptop.read_secrets(p) == {"ANTHROPIC_API_KEY": "sk-ant-test"}
    laptop.write_secret(p, "OPENAI_API_KEY", "sk-openai")
    laptop.write_secret(p, "ANTHROPIC_API_KEY", "sk-ant-two")
    assert laptop.read_secrets(p) == {"ANTHROPIC_API_KEY": "sk-ant-two", "OPENAI_API_KEY": "sk-openai"}
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert sorted(x.name for x in tmp_path.iterdir()) == ["secrets.env"]       # no temp file left behind


def test_write_secret_refuses_unknown_names(tmp_path):
    with pytest.raises(ValueError):
        laptop.write_secret(tmp_path / "secrets.env", "PATH", "/evil")
    with pytest.raises(ValueError):
        laptop.write_secret(tmp_path / "secrets.env", "ANTHROPIC_API_KEY", "two\nlines")
    assert not (tmp_path / "secrets.env").exists()


@POSIX
def test_read_secrets_keeps_only_backend_keys(tmp_path):
    p = tmp_path / "secrets.env"
    p.write_text("# a comment\n\nANTHROPIC_API_KEY=sk-ant-x\nPATH=/evil\nLD_PRELOAD=/x.so\nnot a line\n"
                 "GEMINI_API_KEY=g=1\n")
    p.chmod(0o600)
    assert laptop.read_secrets(p) == {"ANTHROPIC_API_KEY": "sk-ant-x", "GEMINI_API_KEY": "g=1"}
    assert laptop.read_secrets(tmp_path / "missing.env") == {}


@POSIX
def test_read_secrets_refuses_group_readable(tmp_path):
    p = tmp_path / "secrets.env"
    laptop.write_secret(p, "ANTHROPIC_API_KEY", "sk-ant-test")
    p.chmod(0o640)
    with pytest.raises(ValueError) as e:
        laptop.read_secrets(p)
    assert str(e.value) == f"{p} can be read by other people: run chmod 600 {p}"
    assert "sk-ant-test" not in str(e.value)


# ---- launch token

def test_launch_token_redeems_once(tmp_path):
    t = laptop.mint_launch_token(tmp_path)
    f = tmp_path / laptop.LAUNCH_FILE
    assert f.is_file() and t not in f.read_text() and len(t) >= 43
    if not portable.WINDOWS:
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert not laptop.redeem_launch_token(tmp_path, t + "x", time.time())
    assert laptop.redeem_launch_token(tmp_path, t, time.time())
    assert not f.exists()
    assert not laptop.redeem_launch_token(tmp_path, t, time.time())


def test_launch_link_expires(tmp_path):
    t = laptop.mint_launch_token(tmp_path)
    assert not laptop.redeem_launch_token(tmp_path, t, time.time() + 601)


def test_a_new_token_replaces_the_old(tmp_path):
    old = laptop.mint_launch_token(tmp_path)
    new = laptop.mint_launch_token(tmp_path)
    assert not laptop.redeem_launch_token(tmp_path, old, time.time())
    assert laptop.redeem_launch_token(tmp_path, new, time.time())


def test_owner_identity(monkeypatch):
    monkeypatch.setattr("getpass.getuser", lambda: "zoe")
    assert laptop.owner_identity() == ("zoe@localhost", "zoe")


def test_owner_identity_with_a_space_in_the_login(monkeypatch):
    monkeypatch.setattr("getpass.getuser", lambda: "Zoë Smith")
    email, name = laptop.owner_identity()
    assert name == "Zoë Smith" and email == "Zoë-Smith@localhost"


# ---- a running laptop server

@pytest.fixture
def laptop_server(request, tmp_path, monkeypatch):
    """A laptop-mode server in this process: `prepare`, the owner `run()` makes in laptop mode, `create_app`, uvicorn.
    Returns a function `start(log_level="warning", prep=None) -> info` with {cfg, url, app, state_dir, client};
    `prep(root)` changes the workspace copy before the server starts."""
    from dockitchen import server as server_mod
    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setenv("DOCKITCHEN_SERVER", os.environ.get("DOCKITCHEN_SERVER", "1"))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    monkeypatch.setattr("getpass.getuser", lambda: "zoe")
    responses = tmp_path / "responses.json"
    responses.write_text("[]")
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))
    for name in ("DOCKITCHEN_SITE_OUT", "DOCKITCHEN_PUBLIC_URL", "DOCKITCHEN_LAPTOP"):     # prepare() sets them: restore
        monkeypatch.setenv(name, "")
    running = []

    def start(log_level: str = "warning", prep=None) -> dict:
        ws = request.getfixturevalue("_served_ws")
        root = tmp_path / "ws"
        shutil.copytree(ws.root, root, symlinks=True)
        if prep is not None:
            prep(root)
        cfg = _cfg(tmp_path, port=free_port(), workspace=root, models=ModelSetting(backend="fake"))
        prepared = server_mod.prepare(cfg)
        try:
            server_mod._owner_and_admins(cfg)
            app = server_mod.create_app(cfg, executor=prepared.executor, keys=prepared.keys)
            srv = start_uvicorn(cfg, app, log_level)
        except BaseException:
            prepared.close()
            raise
        running.append((srv, prepared))
        return {"cfg": cfg, "url": cfg.public_url, "app": app, "state_dir": cfg.state_dir,
                "client": lambda: httpx.Client(base_url=cfg.public_url, follow_redirects=False, timeout=30)}

    yield start
    for srv, prepared in reversed(running):
        try:
            stop_uvicorn(srv)
        finally:
            prepared.close()


def _accounts(app):
    from dockitchen.server.models import Account
    with app.state.sessionmaker() as s:
        return s.scalar(select(func.count()).select_from(Account)), s.scalars(select(Account)).first()


def _sign_in(c: httpx.Client, state_dir) -> httpx.Response:
    t = laptop.mint_launch_token(state_dir)
    return c.get("/signin/launch", params={"t": t})


@POSIX
def test_owner_made_without_asking_in_laptop_mode(laptop_server, monkeypatch):
    def never(*_a, **_k):
        raise AssertionError("asked the terminal")
    from dockitchen import server as server_mod
    monkeypatch.setattr(server_mod, "_ask_terminal", never)
    monkeypatch.setattr(server_mod, "_ask_password", never)
    s = laptop_server()
    n, owner = _accounts(s["app"])
    assert n == 1 and owner.method == "local" and owner.role == "admin" and owner.state == "active"
    assert owner.email == "zoe@localhost" and owner.name == "zoe" and owner.password_hash is None
    server_mod._owner_and_admins(s["cfg"])       # a second start makes no second owner
    assert _accounts(s["app"])[0] == 1


@POSIX
def test_launch_link_signs_in_once(laptop_server):
    s = laptop_server()
    t = laptop.mint_launch_token(s["state_dir"])
    with s["client"]() as c:
        r = c.get(f"/signin/launch?t={t}")
        assert r.status_code == 303 and r.headers["location"] == "/"
        assert s["cfg"].session_cookie in r.cookies and r.cookies[s["cfg"].session_cookie]
        assert c.get("/api/workspace").status_code == 200          # the session works
    with s["client"]() as c:
        again = c.get(f"/signin/launch?t={t}")
        assert again.status_code == 403
        assert "This link was already used or has expired." in again.text
        assert "Run <code>dockitchen start</code> again to get a new one." in again.text
        assert s["cfg"].session_cookie not in again.cookies
    from dockitchen.server.models import AuditRecord
    with s["app"].state.sessionmaker() as d:
        rows = d.scalars(select(AuditRecord).where(AuditRecord.action == "signin")).all()
    assert len(rows) == 1 and rows[0].fields.get("method") == "launch"


@POSIX
def test_launch_link_without_token_is_refused(laptop_server):
    s = laptop_server()
    with s["client"]() as c:
        assert c.get("/signin/launch").status_code == 403
        assert c.get("/signin/launch?t=nope").status_code == 403


@POSIX
def test_launch_route_is_404_off_laptop(served):
    s = served()
    with httpx.Client(base_url=s["url"], follow_redirects=False, timeout=30) as c:
        assert c.get("/signin/launch?t=x").status_code == 404


@POSIX
def test_signin_page_in_laptop_mode_points_at_start(laptop_server):
    s = laptop_server()
    with s["client"]() as c:
        page = c.get("/signin").text
    assert "Run <code>dockitchen start</code>" in page
    assert '<form id="dk-signin" hidden' in page


@POSIX
def test_no_welcome_in_laptop_mode(laptop_server, monkeypatch):
    monkeypatch.setenv("DOCKITCHEN_TEST_NO_WELCOME", "0")
    s = laptop_server()
    with s["client"]() as c:
        _sign_in(c, s["state_dir"])
        assert c.get("/api/workspace").json()["welcome"] is False


@POSIX
def test_prepare_loads_secrets_into_env(tmp_path, monkeypatch):
    from dockitchen import server as server_mod
    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setenv("DOCKITCHEN_SERVER", os.environ.get("DOCKITCHEN_SERVER", "1"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-the-shell")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    (tmp_path / "ws").mkdir()
    cfg = _cfg(tmp_path, port=free_port())
    cfg.state_dir.mkdir(parents=True)
    p = cfg.state_dir / laptop.SECRETS
    laptop.write_secret(p, "ANTHROPIC_API_KEY", "sk-ant-file")
    with open(p, "a") as fh:
        fh.write("PATH=/evil\n")
    keep_path = os.environ["PATH"]
    prepared = server_mod.prepare(cfg)
    try:
        assert os.environ["ANTHROPIC_API_KEY"] == "sk-ant-file" and os.environ["PATH"] == keep_path
        assert "OPENAI_API_KEY" not in os.environ
    finally:
        prepared.close()


@POSIX
def test_prepare_refuses_a_readable_secrets_file(tmp_path, monkeypatch):
    from dockitchen import server as server_mod
    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setenv("DOCKITCHEN_SERVER", os.environ.get("DOCKITCHEN_SERVER", "1"))
    (tmp_path / "ws").mkdir()
    cfg = _cfg(tmp_path, port=free_port())
    cfg.state_dir.mkdir(parents=True)
    p = cfg.state_dir / laptop.SECRETS
    laptop.write_secret(p, "ANTHROPIC_API_KEY", "sk-ant-file")
    p.chmod(0o644)
    with pytest.raises(ValueError, match="chmod 600"):
        server_mod.prepare(cfg)


def test_prepare_off_laptop_ignores_a_secrets_file(tmp_path, monkeypatch):
    """Only laptop mode reads the file: a team server's keys stay where its operator put them."""
    from dockitchen import server as server_mod
    calls = []
    monkeypatch.setattr(laptop, "read_secrets", lambda p: calls.append(p) or {})
    cfg = replace(_cfg(tmp_path), laptop=False)
    server_mod._load_secrets(cfg)
    assert calls == []


@POSIX
def test_launch_token_never_in_access_log(laptop_server):
    s = laptop_server(log_level="info")
    access = logging.getLogger("uvicorn.access")
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(logging.Formatter("%(message)s"))
    access.addHandler(handler)
    try:
        t = laptop.mint_launch_token(s["state_dir"])
        with s["client"]() as c:
            c.get(f"/signin/launch?t={t}")
            c.get(f"/signin/launch?t={t}")
        for _ in range(50):
            if buf.getvalue().count("\n") >= 2:
                break
            time.sleep(0.05)
    finally:
        access.removeHandler(handler)
    out = buf.getvalue()
    assert "/signin/launch" in out, out
    assert "t=" not in out and t not in out, out


@POSIX
def test_read_secrets_takes_the_shell_shape(tmp_path):
    p = tmp_path / "secrets.env"
    p.write_text("export ANTHROPIC_API_KEY=\"sk-ant-q\"\nOPENAI_API_KEY='sk-o'\nGEMINI_API_KEY=\"half\n")
    p.chmod(0o600)
    assert laptop.read_secrets(p) == {"ANTHROPIC_API_KEY": "sk-ant-q", "OPENAI_API_KEY": "sk-o",
                                      "GEMINI_API_KEY": "\"half"}


@POSIX
def test_failed_launches_audit_at_most_once_a_minute(laptop_server):
    """A web page can fire GETs at loopback: failures do not grow the audit table, and never lock the owner out."""
    from dockitchen.server import audit
    from dockitchen.server.models import AuditRecord
    audit._denied_seen.clear()
    s = laptop_server()
    with s["client"]() as c:
        for _ in range(12):
            assert c.get("/signin/launch?t=wrong").status_code == 403
        assert _sign_in(c, s["state_dir"]).status_code == 303          # the real link still works
    with s["app"].state.sessionmaker() as d:
        rows = d.scalars(select(AuditRecord).where(AuditRecord.action == "signin_failed")).all()
    assert len(rows) == 1 and rows[0].fields.get("method") == "launch"
