import pytest
from sqlalchemy import create_engine, text

from dockitchen.server import pg as pgmod


@pytest.fixture(scope="module")
def _pg_server(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("pgstate") / "pgdata"
    uri = pgmod.start(data_dir)
    yield uri
    pgmod.stop(data_dir)


@pytest.fixture
def pg(_pg_server):
    """URI of an embedded Postgres whose public schema is empty."""
    eng = create_engine(_pg_server, isolation_level="AUTOCOMMIT")
    with eng.connect() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    eng.dispose()
    return _pg_server


OWNER_PASSWORD = "correct horse battery"


# ---- `served` (Task 13, C5): a single-user server on 127.0.0.1 in this process, on a copy of the app workspace.

def free_port() -> int:
    """A port nobody listens on now: bind port 0, read the port, close. Port 0 itself is never passed on."""
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_uvicorn(cfg, app):
    """Run `app` with the same uvicorn settings as `dockitchen serve`, in a thread; returns once it listens."""
    import threading
    import time

    import uvicorn

    from dockitchen import server as server_mod
    srv = uvicorn.Server(server_mod.uvicorn_config(cfg, app, log_level="warning"))
    t = threading.Thread(target=srv.run, name=f"uvicorn-{cfg.instance}", daemon=True)
    t.start()
    deadline = time.time() + 30
    while not srv.started:
        if not t.is_alive() or time.time() > deadline:
            srv.should_exit = True
            raise AssertionError(f"uvicorn for {cfg.instance} never started")
        time.sleep(0.02)
    srv.thread = t
    return srv


def stop_uvicorn(srv) -> None:
    srv.should_exit = True
    srv.thread.join(timeout=30)


@pytest.fixture(scope="session")
def _served_ws(tmp_path_factory):
    """The app workspace (`tests/app/workspace.py`), built once per worker and copied for each `served` call."""
    from app.workspace import build_app_ws
    return build_app_ws(tmp_path_factory.mktemp("servedws"))


@pytest.fixture
def served(request, tmp_path, monkeypatch):
    """`served(instance="default")` starts a single-user server on 127.0.0.1 with the fake backend: a free port,
    `public_url` http://127.0.0.1:<port>, the port registry in tmp. It runs `server.prepare` (the steps `run()` runs),
    `create_app`, and uvicorn in a thread. Returns {cfg, url, port, server, owner, app}: `owner` is the `local` admin
    account `run()` would have made, signing in with `OWNER_PASSWORD`. `routes(app)`, when given, adds routes before
    the server starts. `workspace`, when given, is served as it is (not a copy of the app workspace, and
    WRITER_FAKE_RESPONSES is left as the caller set it); `mcp_keepalive_s` shortens the MCP's SSE keep-alive. The
    server's model backend is `fake`. Two calls give two independent servers."""
    import os
    import shutil

    from dockitchen import server as server_mod
    from dockitchen.server.config import ModelSetting, ServerConfig
    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setenv("DOCKITCHEN_SERVER", os.environ.get("DOCKITCHEN_SERVER", "1"))   # prepare() sets it: restore
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    running = []

    def start(instance: str = "default", routes=None, workspace=None, mcp_keepalive_s=None) -> dict:
        if workspace is None:
            ws = request.getfixturevalue("_served_ws")
            root = tmp_path / f"ws-{instance}"
            shutil.copytree(ws.root, root, symlinks=True)
            responses = tmp_path / f"responses-{instance}.json"
            responses.write_text("[]")
            monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))
        else:
            root = workspace
        port = free_port()
        cfg = ServerConfig(state_dir=tmp_path / f"state-{instance}", workspace=root, instance=instance, port=port,
                           single_user=True, public_url=f"http://127.0.0.1:{port}", models=ModelSetting(backend="fake"))
        prepared = server_mod.prepare(cfg)
        try:
            from dockitchen.server import accounts, db
            with db.session() as sess:      # what run() does after prepare when the terminal answers (C25)
                owner = accounts.create(sess, "owner@example.com", "Owner", "local", "admin",
                                        password=OWNER_PASSWORD, approved_by="owner")
            app = server_mod.create_app(cfg, executor=prepared.executor, keys=prepared.keys,
                                        mcp_keepalive_s=mcp_keepalive_s)
            if routes is not None:
                routes(app)
            srv = start_uvicorn(cfg, app)
        except BaseException:
            prepared.close()
            raise
        running.append((srv, prepared))
        return {"cfg": cfg, "url": cfg.public_url, "port": port, "server": srv, "owner": owner, "app": app}

    yield start
    for srv, prepared in reversed(running):
        try:
            stop_uvicorn(srv)
        finally:
            prepared.close()
