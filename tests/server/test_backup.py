"""`dockitchen serve backup` and `dockitchen serve restore` (Step 2.6 M4, Task 47)."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import secrets
import shutil
import stat
import tarfile
from pathlib import Path

import pytest
import yaml

from dockitchen.server import cli as serve_cli

from .harness import OWNER_EMAIL, boot, make_cert, start_uvicorn, stop_uvicorn

CSRF = "X-DocKitchen-CSRF"


def _config(path: Path, instance: str, state: Path) -> Path:
    path.write_text(yaml.safe_dump({"instance": instance, "state_dir": str(state), "workspace": str(state.parent / "ws"),
                                    "public_url": "https://docs.example.com"}))
    return path


def _run(capsys, *argv: str) -> tuple[int, str, str]:
    code = serve_cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def _key_forms(state: Path) -> list[str]:
    forms = []
    for name in ("session.key", "token.key"):
        raw = (state / name).read_bytes()
        forms += [raw.hex(), base64.b64encode(raw).decode().rstrip("="), base64.urlsafe_b64encode(raw).decode().rstrip("="),
                  raw.decode("latin-1")]
    return forms


def _no_keys(state: Path, *texts: str) -> None:
    for form in _key_forms(state):
        for t in texts:
            assert form not in t


def _snapshot(state: Path) -> dict[str, str]:
    out = {}
    for p in sorted(state.rglob("*")):
        if p.is_file() and p.name != "serve.lock":
            out[str(p.relative_to(state))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


# ---- one stopped instance with a database and keys, and one backup of it (made while nothing runs)

@pytest.fixture(scope="module")
def solo(tmp_path_factory):
    """A state dir for instance `solo` (a database at the current schema, both keys), stopped, and a backup of it."""
    from sqlalchemy import create_engine

    from dockitchen.server import dbupgrade, pg, statedir
    base = tmp_path_factory.mktemp("solo")
    state = base / "state"
    statedir.ensure_keys(state, environ={})
    uri = pg.start(state / "pgdata")
    eng = create_engine(uri)
    dbupgrade.upgrade(eng)
    eng.dispose()
    pg.stop(state / "pgdata")
    cfg = _config(base / "solo.yaml", "solo", state)
    code = serve_cli.main(["backup", "--config", str(cfg), "--to", str(base / "out")])
    assert code == 0
    archive = next((base / "out").glob("solo-*.tar.gz"))
    yield {"base": base, "state": state, "config": cfg, "archive": archive}
    shutil.rmtree(base, ignore_errors=True)


def test_backup_file_mode_0600(solo, capsys, tmp_path):
    archive = solo["archive"]
    assert os.name == "nt" or stat.S_IMODE(archive.stat().st_mode) == 0o600     # no 0600 on Windows
    import re
    assert re.fullmatch(r"solo-\d{4}-\d{2}-\d{2}T\d{6}Z\.tar\.gz", archive.name)
    with tarfile.open(archive) as tf:
        assert sorted(tf.getnames()) == ["db.dump", "manifest.json", "session.key", "token.key"]
        manifest = json.loads(tf.extractfile("manifest.json").read())
        for name in ("db.dump", "session.key", "token.key"):
            assert manifest["sha256"][name] == hashlib.sha256(tf.extractfile(name).read()).hexdigest()
    from dockitchen import __version__
    from dockitchen.server import dbupgrade
    assert manifest["instance"] == "solo" and manifest["dockitchen"] == __version__
    assert manifest["schema_revision"] == dbupgrade.latest_revision()
    assert manifest["created"].endswith("Z")
    # another backup, with --json, says the same fields, and no key appears in the output
    code, out, err = _run(capsys, "backup", "--config", str(solo["config"]), "--to", str(tmp_path / "j"), "--json")
    assert code == 0, err
    res = json.loads(out)
    assert res["instance"] == "solo" and res["bytes"] == Path(res["location"]).stat().st_size
    assert Path(res["location"]).parent == tmp_path / "j" and res["stamp"] in res["location"]
    _no_keys(solo["state"], out, err)
    code, out, err = _run(capsys, "backup", "--config", str(solo["config"]), "--to", str(tmp_path / "t"))  # same second
    assert code == 0 and out.startswith("backup solo ") and out.rstrip().endswith(".tar.gz") and " bytes " in out
    _no_keys(solo["state"], out, err)


def test_backup_s3_uses_aws_cli(solo, capsys, monkeypatch):
    import subprocess

    from dockitchen.server import backup
    real = subprocess.run
    seen: list[list[str]] = []

    def fake_run(argv, *a, **kw):
        if argv[:3] == ["aws", "s3", "ls"]:
            return subprocess.CompletedProcess(argv, 1, "", "")         # nothing under that key yet
        if argv[0] == "aws":
            seen.append(list(argv))
            assert Path(argv[-2]).is_file()
            return subprocess.CompletedProcess(argv, 0, "", "")
        return real(argv, *a, **kw)

    monkeypatch.setattr(backup.subprocess, "run", fake_run)
    before = set((solo["state"] / "backups").glob("*")) if (solo["state"] / "backups").exists() else set()
    code, out, err = _run(capsys, "backup", "--config", str(solo["config"]), "--s3", "s3://example-bucket/solo/")
    assert code == 0, err
    assert len(seen) == 1
    argv = seen[0]
    assert argv[:3] == ["aws", "s3", "cp"] and "--only-show-errors" in argv
    assert argv[argv.index("--sse") + 1] == "AES256"
    name = Path(argv[-2]).name
    assert argv[-1] == f"s3://example-bucket/solo/{name}"
    assert out.split()[-1] == argv[-1]
    after = set((solo["state"] / "backups").glob("*")) if (solo["state"] / "backups").exists() else set()
    assert after == before          # no --to: the local copy is not kept
    _no_keys(solo["state"], out, err)


def test_restore_dry_run_changes_nothing(solo, capsys):
    before = _snapshot(solo["state"])
    code, out, err = _run(capsys, "restore", str(solo["archive"]), "--config", str(solo["config"]))
    assert code == 0, err
    assert "solo" in out and str(solo["state"]) in out and "--yes" in out
    stamp = solo["archive"].name.removeprefix("solo-").removesuffix(".tar.gz")
    assert stamp in out
    assert _snapshot(solo["state"]) == before
    assert not list(solo["state"].glob("pre-restore-*"))
    _no_keys(solo["state"], out, err)


def test_restore_refuses_while_running(solo, capsys):
    from dockitchen.server import statedir
    lock = statedir.acquire(solo["state"], instance="solo")
    try:
        before = _snapshot(solo["state"])
        code, out, err = _run(capsys, "restore", str(solo["archive"]), "--config", str(solo["config"]), "--yes")
    finally:
        lock.close()
    assert code == 2
    assert "serve.lock" in err
    assert _snapshot(solo["state"]) == before


def test_restore_refuses_bad_checksum(solo, capsys, tmp_path):
    bad = tmp_path / solo["archive"].name
    with tarfile.open(solo["archive"]) as src, tarfile.open(bad, "w:gz") as dst:
        for m in src.getmembers():
            data = bytearray(src.extractfile(m).read())
            if m.name == "db.dump":
                data[len(data) // 2] ^= 0xFF
            m.size = len(data)
            dst.addfile(m, io.BytesIO(bytes(data)))
    before = _snapshot(solo["state"])
    code, out, err = _run(capsys, "restore", str(bad), "--config", str(solo["config"]), "--yes")
    assert code == 2
    assert "db.dump" in err and "sha256" in err
    assert _snapshot(solo["state"]) == before
    assert not list(solo["state"].glob("pre-restore-*"))


def test_restore_refuses_other_instance(solo, capsys, tmp_path):
    other_state = tmp_path / "other-state"
    cfg = _config(tmp_path / "other.yaml", "other", other_state)
    code, out, err = _run(capsys, "restore", str(solo["archive"]), "--config", str(cfg), "--yes")
    assert code == 2
    assert "'solo'" in err and "'other'" in err
    assert not (other_state / "pgdata").exists()


def test_restore_refuses_newer_schema(solo, capsys, tmp_path):
    newer = tmp_path / solo["archive"].name
    with tarfile.open(solo["archive"]) as src, tarfile.open(newer, "w:gz") as dst:
        for m in src.getmembers():
            data = src.extractfile(m).read()
            if m.name == "manifest.json":
                man = json.loads(data)
                man["schema_revision"] += 1
                data = json.dumps(man).encode()
            m.size = len(data)
            dst.addfile(m, io.BytesIO(data))
    before = _snapshot(solo["state"])
    code, out, err = _run(capsys, "restore", str(newer), "--config", str(solo["config"]), "--yes")
    assert code == 2 and "newer" in err
    assert _snapshot(solo["state"]) == before


def _without_aside(snap: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in snap.items() if not k.startswith("pre-restore-")}


def test_restore_failure_rolls_back(solo, capsys, monkeypatch):
    """pg_restore fails partway: the previous pgdata and keys are back, the attempt is in failed-restore/, exit 2."""
    from dockitchen.server import backup
    real = backup.pg_tool
    monkeypatch.setattr(backup, "pg_tool", lambda name, pgdata=None: shutil.which("false") if name == "pg_restore"
                        else real(name, pgdata))
    before = _snapshot(solo["state"])
    code, out, err = _run(capsys, "restore", str(solo["archive"]), "--config", str(solo["config"]), "--yes")
    assert code == 2
    assert "Traceback" not in err and len(err.strip().splitlines()) == 1
    assert "restore failed" in err and "pg_restore failed" in err and "previous state is back in place" in err
    pre = list(solo["state"].glob("pre-restore-*"))
    assert len(pre) == 1
    failed = pre[0] / "failed-restore"
    assert str(failed) in err
    assert (failed / "pgdata" / "PG_VERSION").is_file()           # the attempt's fresh database, kept for a look
    assert _without_aside(_snapshot(solo["state"])) == before     # old db and keys in place, byte for byte
    _no_keys(solo["state"], out, err)
    shutil.rmtree(pre[0])


def test_backup_while_postgres_runs_in_another_process(solo, capsys, tmp_path):
    """The real setup: the server's process holds the embedded Postgres; a backup from another process dumps it and
    leaves it running for the server."""
    import subprocess
    import sys

    from sqlalchemy import create_engine, text

    from dockitchen.server import pg
    pgdata = solo["state"] / "pgdata"
    holder = subprocess.Popen(
        [sys.executable, "-c", "import sys; from pathlib import Path; from dockitchen.server import pg; "
                               "print(pg.start(Path(sys.argv[1])), flush=True); sys.stdin.readline(); "
                               "pg.stop(Path(sys.argv[1]))", str(pgdata)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        uri = holder.stdout.readline().strip()
        assert uri.startswith("postgresql://"), uri
        code, out, err = _run(capsys, "backup", "--config", str(solo["config"]), "--to", str(tmp_path))
        assert code == 0, err
        assert pgdata.resolve() not in pg._servers                  # this process let go of its handle
        eng = create_engine(uri)                                    # ...and the holder's Postgres is still up
        try:
            with eng.connect() as conn:
                assert conn.execute(text("SELECT count(*) FROM schema_revision")).scalar() == 1
        finally:
            eng.dispose()
    finally:
        holder.stdin.write("\n")
        holder.stdin.flush()
        holder.wait(timeout=60)
    from pixeltable_pgserver.utils import PostmasterInfo
    info = PostmasterInfo.read_from_pgdata(pgdata)
    assert info is None or not info.is_running()                    # the holder's exit stopped it: nothing left running


def test_backup_by_instance_name(solo, capsys, tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".dockitchen").mkdir(parents=True)
    (home / ".dockitchen" / "solo").symlink_to(solo["state"])
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))        # Path.home() on Windows
    for k in ("DOCKITCHEN_SERVER_STATE_DIR", "DOCKITCHEN_SERVER_INSTANCE"):
        monkeypatch.delenv(k, raising=False)
    code, out, err = _run(capsys, "backup", "--instance", "solo", "--to", str(tmp_path / "out"))
    assert code == 0, err
    assert out.startswith("backup solo ") and list((tmp_path / "out").glob("solo-*.tar.gz"))
    code, out, err = _run(capsys, "--config", str(solo["config"]), "backup", "--instance", "solo")
    assert code == 2 and "--instance and --config" in err
    with pytest.raises(SystemExit):     # both on the subcommand: argparse's own mutual exclusion
        serve_cli.main(["backup", "--instance", "solo", "--config", str(solo["config"])])
    capsys.readouterr()


def test_restore_refuses_manifest_without_revision(solo, capsys, tmp_path):
    bad = tmp_path / solo["archive"].name
    with tarfile.open(solo["archive"]) as src, tarfile.open(bad, "w:gz") as dst:
        for m in src.getmembers():
            data = src.extractfile(m).read()
            if m.name == "manifest.json":
                man = json.loads(data)
                del man["schema_revision"]
                data = json.dumps(man).encode()
            m.size = len(data)
            dst.addfile(m, io.BytesIO(data))
    code, out, err = _run(capsys, "restore", str(bad), "--config", str(solo["config"]))
    assert code == 2 and "no schema revision" in err and "newer" not in err


def test_backup_refuses_external_database(capsys, tmp_path):
    cfg = tmp_path / "ext.yaml"
    cfg.write_text(yaml.safe_dump({"instance": "ext", "state_dir": str(tmp_path / "state"),
                                   "database_url": "postgresql://u:pw@db.example.com/x"}))
    code, out, err = _run(capsys, "backup", "--config", str(cfg))
    assert code == 2 and "external database" in err and "pw" not in err


# ---- the roundtrip, on a real team server

def test_backup_restore_roundtrip(request, tmp_path, monkeypatch, capsys):
    import httpx
    from sqlalchemy import select

    from dockitchen import server as server_mod
    from dockitchen.server import accounts, admin_ops, audit, db, pat, sessions
    from dockitchen.server.config import SignIn
    from dockitchen.server.models import Account, AuditRecord

    monkeypatch.setenv("DOCKITCHEN_PORTS_DIR", str(tmp_path / "ports"))
    monkeypatch.setenv("DOCKITCHEN_SERVER", os.environ.get("DOCKITCHEN_SERVER", "1"))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    (tmp_path / "responses.json").write_text("[]")
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(tmp_path / "responses.json"))
    ws = request.getfixturevalue("_served_ws")
    root = tmp_path / "ws"
    shutil.copytree(ws.root, root, symlinks=True)
    state = tmp_path / "state"
    tls = make_cert(tmp_path / "tls")
    info, prepared = boot(state, root, "team", team=True, tls=tls, signin=SignIn())
    cfg = info["cfg"]
    running = [(info["server"], prepared)]
    marker = "backup-roundtrip-" + secrets.token_hex(4)

    def client(cookie: str) -> httpx.Client:
        c = httpx.Client(base_url=cfg.public_url, verify=False, follow_redirects=False, timeout=30)
        c.cookies.set(cfg.session_cookie, cookie)
        return c

    try:
        with db.session() as d:
            bob = accounts.create(d, "bob@example.com", "Bob", "password", "user", password="a long bob password 1",
                                  approved_by="owner")
            bob_id = bob.id
        with db.session() as d:
            token = pat.create(d, d.get(Account, bob_id), "backup", 30, instance="team")[0]
            audit.record(d, "settings_changed", d.get(Account, info["owner"].id), marker=marker)
            cookie, _csrf = sessions.issue(d, d.get(Account, info["owner"].id), prepared.keys.session)
        with client(cookie) as c:
            assert c.get("/api/account").status_code == 200

        config_file = _config(tmp_path / "team.yaml", "team", state)
        code, out, err = _run(capsys, "backup", "--config", str(config_file), "--to", str(tmp_path / "backups"))
        assert code == 0, err                   # while the server runs
        _no_keys(state, out, err)
        archive = next((tmp_path / "backups").glob("team-*.tar.gz"))
        with client(cookie) as c:               # the running server's Postgres is still up
            assert c.get("/api/account").status_code == 200

        with db.session() as d:
            admin_ops.delete(d, d.get(Account, info["owner"].id), bob_id)
        with db.session() as d:
            assert d.get(Account, bob_id) is None

        code, out, err = _run(capsys, "restore", str(archive), "--config", str(config_file), "--yes")
        assert code == 2 and "serve.lock" in err            # still running

        stop_uvicorn(info["server"])
        prepared.close()
        running.clear()
        for name in ("session.key", "token.key"):          # lose both keys: the restore brings them back
            (state / name).write_bytes(secrets.token_bytes(32))

        code, out, err = _run(capsys, "restore", str(archive), "--config", str(config_file), "--yes")
        assert code == 0, err
        _no_keys(state, out, err)
        pre = list(state.glob("pre-restore-*"))
        assert len(pre) == 1 and (pre[0] / "pgdata").is_dir() and (pre[0] / "session.key").is_file()
        for name in ("session.key", "token.key"):
            assert os.name == "nt" or stat.S_IMODE((state / name).stat().st_mode) == 0o600      # no 0600 on Windows

        prepared = server_mod.prepare(cfg)
        app = server_mod.create_app(cfg, executor=prepared.executor, keys=prepared.keys)
        srv = start_uvicorn(cfg, app)
        running.append((srv, prepared))
        with db.session() as d:
            back = d.get(Account, bob_id)
            assert back is not None and back.email == "bob@example.com"
            assert pat.verify(d, token, "team").id == bob_id
            rows = d.scalars(select(AuditRecord).where(AuditRecord.action == "settings_changed")).all()
            assert any(r.fields.get("marker") == marker for r in rows)
            assert not d.scalars(select(AuditRecord).where(AuditRecord.action == "account_deleted")).all()
            assert d.scalars(select(Account).where(Account.email == OWNER_EMAIL)).one()
        with client(cookie) as c:               # signed before the backup, under the restored session.key
            assert c.get("/api/account").status_code == 200
    finally:
        for srv, p in reversed(running):
            try:
                stop_uvicorn(srv)
            finally:
                p.close()


def test_fetch_refuses_dotdot_key(tmp_path):
    from dockitchen.server import backup
    for url in ("s3://example-bucket/..", "s3://example-bucket/solo/.", "s3://example-bucket/a/../"):
        with pytest.raises(backup.BackupError, match="no file name in the URL"):
            backup._fetch(url, tmp_path)


def test_s3_same_second_backup_gets_suffix(solo, capsys, monkeypatch):
    """A key that already exists is never overwritten: the new archive is uploaded as `...Z-1.tar.gz`, then `-2`."""
    import subprocess

    from dockitchen.server import backup
    real = subprocess.run
    held: set[str] = set()
    uploaded: list[str] = []

    def fake_run(argv, *a, **kw):
        if argv[:3] == ["aws", "s3", "ls"]:
            hit = argv[3] in held
            return subprocess.CompletedProcess(argv, 0 if hit else 1, f"2026-12-21 10:00:00 9 {argv[3].rsplit('/', 1)[-1]}\n" if hit else "", "")
        if argv[:3] == ["aws", "s3", "cp"]:
            uploaded.append(argv[-1])
            held.add(argv[-1])
            return subprocess.CompletedProcess(argv, 0, "", "")
        return real(argv, *a, **kw)
    monkeypatch.setattr(backup.subprocess, "run", fake_run)
    monkeypatch.setattr(backup, "_stamp", lambda now=None: "2026-12-21T100000Z")
    for _ in range(3):
        code, out, err = _run(capsys, "backup", "--config", str(solo["config"]), "--s3", "s3://example-bucket/solo/")
        assert code == 0, err
    assert [u.rsplit("/", 1)[-1] for u in uploaded] == ["solo-2026-12-21T100000Z.tar.gz",
                                                         "solo-2026-12-21T100000Z-1.tar.gz",
                                                         "solo-2026-12-21T100000Z-2.tar.gz"]


def test_dry_run_leaves_serve_lock(solo, capsys):
    lock = solo["state"] / "serve.lock"
    lock.write_bytes(b'{"pid": 1, "instance": "old"}')
    before = lock.read_bytes()
    code, out, err = _run(capsys, "restore", str(solo["archive"]), "--config", str(solo["config"]))
    assert code == 0, err
    assert lock.read_bytes() == before
    lock.unlink()
    code, out, err = _run(capsys, "restore", str(solo["archive"]), "--config", str(solo["config"]))
    assert code == 0, err
    assert not lock.exists()
