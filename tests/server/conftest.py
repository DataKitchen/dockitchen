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
    WRITER_FAKE_RESPONSES is left as the caller set it); `mcp_keepalive_s` shortens the MCP's SSE keep-alive;
    `agents_live` is the config's `publish: agents_live`. The server's model backend is `fake`. Two calls give two
    independent servers."""
    import os
    import shutil

    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setenv("DOCKITCHEN_SERVER", os.environ.get("DOCKITCHEN_SERVER", "1"))   # prepare() sets it: restore
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    monkeypatch.setenv("DOCKITCHEN_AGENTS_LIVE", os.environ.get("DOCKITCHEN_AGENTS_LIVE", ""))  # prepare() sets it
    running = []

    def start(instance: str = "default", routes=None, workspace=None, mcp_keepalive_s=None,
              welcome: bool = False, agents_live: bool = True) -> dict:
        if workspace is None:
            ws = request.getfixturevalue("_served_ws")
            root = tmp_path / f"ws-{instance}"
            shutil.copytree(ws.root, root, symlinks=True)
            responses = tmp_path / f"responses-{instance}.json"
            responses.write_text("[]")
            monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))
        else:
            root = workspace
        info, prepared = boot(tmp_path / f"state-{instance}", root, instance, routes, mcp_keepalive_s, welcome=welcome,
                              agents_live=agents_live)
        running.append((info["server"], prepared))
        info["pat"] = lambda account=None, name="test", days=30: _make_pat(info, account, name, days)
        return info

    yield start
    for srv, prepared in reversed(running):
        try:
            stop_uvicorn(srv)
        finally:
            prepared.close()


# ---- `served_team` (Task 27): a team server over TLS on 127.0.0.1, with Google sign-in against `FakeGoogle`.

@pytest.fixture
def served_team(request, tmp_path, monkeypatch):
    """`served_team(instance="team", google=True, admins=(), log_level="warning", trusted_proxies=(), join=True)` starts a team server (not single-user) on
    https://127.0.0.1:<port> with a self-signed certificate, the fake backend and a copy of the app workspace. With
    `google`, `signin.google_domain` is example.com, DOCKITCHEN_GOOGLE_CLIENT_ID/SECRET are `test-client`/`test-secret`
    and `app.state.google_endpoints` points at a running `FakeGoogle`. `trusted_proxies` and `join` (`signin.join`) go
    into the config as they are. Returns {cfg, url, port, server, owner, app, pat,
    client, google}: `client()` is an `httpx.Client` on the server that does not check the certificate or follow
    redirects; `google` is the FakeGoogle (None without `google`)."""
    import os
    import shutil

    import httpx

    from dockitchen.server.config import SignIn

    from .fake_google import CLIENT_ID, CLIENT_SECRET, FakeGoogle
    from .harness import make_cert

    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setenv("DOCKITCHEN_SERVER", os.environ.get("DOCKITCHEN_SERVER", "1"))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    running, fakes = [], []

    def start(instance: str = "team", google: bool = True, admins: tuple[str, ...] = (),
              log_level: str = "warning", trusted_proxies: tuple[str, ...] = (), join: bool = True) -> dict:
        ws = request.getfixturevalue("_served_ws")
        root = tmp_path / f"ws-{instance}"
        shutil.copytree(ws.root, root, symlinks=True)
        responses = tmp_path / f"responses-{instance}.json"
        responses.write_text("[]")
        monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))
        if google:
            monkeypatch.setenv("DOCKITCHEN_GOOGLE_CLIENT_ID", CLIENT_ID)
            monkeypatch.setenv("DOCKITCHEN_GOOGLE_CLIENT_SECRET", CLIENT_SECRET)
        else:
            monkeypatch.delenv("DOCKITCHEN_GOOGLE_CLIENT_ID", raising=False)
            monkeypatch.delenv("DOCKITCHEN_GOOGLE_CLIENT_SECRET", raising=False)
        fake = FakeGoogle() if google else None
        if fake is not None:
            fakes.append(fake)
        tls = make_cert(tmp_path / f"tls-{instance}")
        info, prepared = boot(tmp_path / f"state-{instance}", root, instance, team=True, tls=tls,
                              signin=SignIn(google_domain="example.com" if google else None, join=join),
                              admins=admins, log_level=log_level, trusted_proxies=trusted_proxies)
        running.append((info["server"], prepared))
        if fake is not None:
            info["app"].state.google_endpoints = fake.endpoints
        info["pat"] = lambda account=None, name="test", days=30: _make_pat(info, account, name, days)
        info["client"] = lambda: httpx.Client(base_url=info["url"], verify=False, follow_redirects=False, timeout=30)
        info["google"] = fake
        return info

    yield start
    for srv, prepared in reversed(running):
        try:
            stop_uvicorn(srv)
        finally:
            prepared.close()
    for fake in fakes:
        fake.close()
