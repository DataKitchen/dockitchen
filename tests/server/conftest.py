import pytest
from sqlalchemy import create_engine, text

from dockitchen.server import pg as pgmod

from .harness import OWNER_PASSWORD, boot, free_port, start_uvicorn, stop_uvicorn  # noqa: F401 - re-exported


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


# ---- `served` (Task 13, C5): a single-user server on 127.0.0.1 in this process, on a copy of the app workspace.

@pytest.fixture(scope="session")
def _served_ws(tmp_path_factory):
    """The app workspace (`tests/app/workspace.py`), built once per worker and copied for each `served` call."""
    from app.workspace import build_app_ws
    return build_app_ws(tmp_path_factory.mktemp("servedws"))


def _make_pat(info: dict, account, name: str, days: int) -> str:
    """`served()["pat"](account=None, name, days)`: a personal access token of `account` (default: the owner), its plain
    text (Task 20, C5)."""
    from dockitchen.server import pat
    from dockitchen.server.models import Account
    with info["app"].state.sessionmaker() as d:
        who = d.get(Account, account.id if account is not None else info["owner"].id)
        return pat.create(d, who, name, days, instance=info["cfg"].instance)[0]


@pytest.fixture
def served(request, tmp_path, monkeypatch):
    """`served(instance="default")` starts a single-user server on 127.0.0.1 with the fake backend: a free port,
    `public_url` http://127.0.0.1:<port>, the port registry in tmp. It runs `server.prepare` (the steps `run()` runs),
    `create_app`, and uvicorn in a thread. Returns {cfg, url, port, server, owner, app, pat}: `owner` is the `local` admin
    account `run()` would have made, signing in with `OWNER_PASSWORD`. `routes(app)`, when given, adds routes before
    the server starts. `workspace`, when given, is served as it is (not a copy of the app workspace, and
    WRITER_FAKE_RESPONSES is left as the caller set it); `mcp_keepalive_s` shortens the MCP's SSE keep-alive. The
    server's model backend is `fake`. Two calls give two independent servers."""
    import os
    import shutil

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
        info, prepared = boot(tmp_path / f"state-{instance}", root, instance, routes, mcp_keepalive_s)
        running.append((info["server"], prepared))
        info["pat"] = lambda account=None, name="test", days=30: _make_pat(info, account, name, days)
        return info

    yield start
    for srv, prepared in reversed(running):
        try:
            stop_uvicorn(srv)
        finally:
            prepared.close()
