"""The in-process `serve` harness: one single-user server on 127.0.0.1 in a uvicorn thread. The `served` fixture
(conftest.py) and `tests/app/http.py` (`running`, the web app's HTTP tests) both start servers through `boot`."""
from __future__ import annotations

import contextlib
import os
import threading
import time
from pathlib import Path

OWNER_EMAIL = "owner@example.com"
OWNER_PASSWORD = "correct horse battery"


def free_port() -> int:
    """A port nobody listens on now: bind port 0, read the port, close. Port 0 itself is never passed on."""
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_uvicorn(cfg, app):
    """Run `app` with the same uvicorn settings as `dockitchen serve`, in a thread; returns once it listens."""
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


def boot(state_dir: Path, workspace: Path, instance: str = "default", routes=None, mcp_keepalive_s=None,
         owner_user_id: str | None = None) -> tuple[dict, object]:
    """Start a single-user server (fake backend) on a free port: `server.prepare`, the owner `run()` would have made,
    `create_app`, uvicorn. Returns ({cfg, url, port, server, owner, app}, prepared); the caller stops it with
    `stop_uvicorn(info["server"])` and then `prepared.close()`."""
    from dockitchen import server as server_mod
    from dockitchen.server.config import ModelSetting, ServerConfig
    port = free_port()
    cfg = ServerConfig(state_dir=state_dir, workspace=workspace, instance=instance, port=port, single_user=True,
                       public_url=f"http://127.0.0.1:{port}", models=ModelSetting(backend="fake"))
    prepared = server_mod.prepare(cfg)
    try:
        from dockitchen.server import accounts, db
        with db.session() as sess:      # what run() does after prepare when the terminal answers (C25)
            owner = accounts.create(sess, OWNER_EMAIL, "Owner", "local", "admin", password=OWNER_PASSWORD,
                                    approved_by="owner", user_id=owner_user_id)
        app = server_mod.create_app(cfg, executor=prepared.executor, keys=prepared.keys,
                                    mcp_keepalive_s=mcp_keepalive_s)
        if routes is not None:
            routes(app)
        srv = start_uvicorn(cfg, app)
    except BaseException:
        prepared.close()
        raise
    return {"cfg": cfg, "url": cfg.public_url, "port": port, "server": srv, "owner": owner, "app": app}, prepared


@contextlib.contextmanager
def serving(base: Path, workspace: Path, **kw):
    """`boot` as a context manager (no pytest fixture needed): the info dict. The environment `prepare` changes
    (DOCKITCHEN_SERVER), the port registry (DOCKITCHEN_PORTS_DIR, in `base`) and, when the caller set none, an empty
    WRITER_FAKE_RESPONSES (the fake backend needs one) are restored on exit."""
    keep = {k: os.environ.get(k) for k in ("DOCKITCHEN_SERVER", "DOCKITCHEN_PORTS_DIR", "WRITER_FAKE_RESPONSES", "DOCKITCHEN_WORKSPACE")}
    os.environ["DOCKITCHEN_PORTS_DIR"] = str(base / "ports")
    os.environ.setdefault("DOCKITCHEN_SERVER", "1")
    if not os.environ.get("WRITER_FAKE_RESPONSES"):         # the fake backend only runs where its own mechanism is set up
        (base / "responses.json").write_text("[]")
        os.environ["WRITER_FAKE_RESPONSES"] = str(base / "responses.json")
    info, prepared = boot(base / "state", workspace, **kw)
    try:
        yield info
    finally:
        try:
            stop_uvicorn(info["server"])
        finally:
            prepared.close()
            for k, v in keep.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
