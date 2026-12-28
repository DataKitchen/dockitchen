"""The in-process `serve` harness: one server on 127.0.0.1 in a uvicorn thread (single-user, or a team server over TLS). The `served` fixture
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


# uvicorn closes a connection idle for 5 s, and httpx reuses one idle for up to 5 s: a test's request sent near that
# mark goes out on a socket the server is closing and fails with "Connection reset by peer" (about 1 in 100 such
# requests on a Mac). The client must give up an idle connection before the server does; with the server waiting
# longer than any test client keeps one, it always does.
KEEP_ALIVE_S = 30


def start_uvicorn(cfg, app, log_level: str = "warning"):
    """Run `app` with the same uvicorn settings as `dockitchen serve`, in a thread; returns once it listens.
    `log_level="info"` is what `serve` runs at (the access log on). Idle connections are kept KEEP_ALIVE_S."""
    import uvicorn

    from dockitchen import server as server_mod
    srv = uvicorn.Server(server_mod.uvicorn_config(cfg, app, log_level=log_level, timeout_keep_alive=KEEP_ALIVE_S))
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


def make_cert(directory: Path) -> tuple[Path, Path]:
    """A self-signed certificate for 127.0.0.1 (and localhost), valid for a day: (cert.pem, key.pem) in `directory`."""
    import datetime as dt
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = dt.datetime.now(dt.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                                                        x509.DNSName("localhost")]), critical=False)
            .sign(key, hashes.SHA256()))
    directory.mkdir(parents=True, exist_ok=True)
    cert_path, key_path = directory / "cert.pem", directory / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    key_path.chmod(0o600)
    return cert_path, key_path


def boot(state_dir: Path, workspace: Path, instance: str = "default", routes=None, mcp_keepalive_s=None,
         owner_user_id: str | None = None, team: bool = False, tls: tuple[Path, Path] | None = None,
         signin=None, admins: tuple[str, ...] = (), log_level: str = "warning",
         trusted_proxies: tuple[str, ...] = (), welcome: bool = False,
         agents_live: bool = True, pack_urls: tuple[str, ...] = (),
         pack_public_index: str | None = None) -> tuple[dict, object]:
    """Start a server (fake backend) on a free port: `server.prepare`, the owner `run()` would have made,
    `create_app`, uvicorn. Single-user on http://127.0.0.1:<port> by default; `team=True` (with `tls`, a (cert, key)
    pair) is a team server on https://127.0.0.1:<port>. `signin` is the `config.SignIn`, `admins` the `admins:` list,
    `trusted_proxies` the proxies whose X-Forwarded-* count (a test sends them itself), `agents_live` the config's
    `publish: agents_live`, `pack_urls` its `packs: allow_urls:`, `pack_public_index` its `packs: public_index:` (by
    default the test's $DOCKITCHEN_PUBLIC_INDEX, else off: a test server never reaches the real index).
    Returns ({cfg, url, port, server, owner, app}, prepared); the caller stops it with `stop_uvicorn(info["server"])`
    and then `prepared.close()`."""
    from dockitchen import server as server_mod
    from dockitchen.server.config import ModelSetting, PublishSetting, ServerConfig, SignIn
    port = free_port()
    if team and tls is None:
        raise ValueError("a team server in the harness needs tls=(cert, key)")
    extra = {"tls_cert": tls[0], "tls_key": tls[1]} if team else {}
    cfg = ServerConfig(state_dir=state_dir, workspace=workspace, instance=instance, port=port, single_user=not team,
                       public_url=f"{'https' if team else 'http'}://127.0.0.1:{port}",
                       models=ModelSetting(backend="fake"), signin=signin or SignIn(), admins=tuple(admins),
                       trusted_proxies=tuple(trusted_proxies), welcome=welcome,
                       publish=PublishSetting(agents_live=agents_live), pack_urls=tuple(pack_urls),
                       pack_public_index=pack_public_index or os.environ.get("DOCKITCHEN_PUBLIC_INDEX") or "off",
                       **extra)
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
        srv = start_uvicorn(cfg, app, log_level)
    except BaseException:
        prepared.close()
        raise
    return {"cfg": cfg, "url": cfg.public_url, "port": port, "server": srv, "owner": owner, "app": app}, prepared


@contextlib.contextmanager
def serving(base: Path, workspace: Path, **kw):
    """`boot` as a context manager (no pytest fixture needed): the info dict. The environment `prepare` changes
    (DOCKITCHEN_SERVER), the port registry (DOCKITCHEN_PORTS_DIR, in `base`) and, when the caller set none, an empty
    WRITER_FAKE_RESPONSES (the fake backend needs one) are restored on exit."""
    keep = {k: os.environ.get(k) for k in ("DOCKITCHEN_SERVER", "DOCKITCHEN_PORTS_DIR", "WRITER_FAKE_RESPONSES", "DOCKITCHEN_WORKSPACE",
                                           "DOCKITCHEN_PUBLIC_INDEX", "DOCKITCHEN_PACKS_STATE")}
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
