"""`dockitchen serve backup` and `dockitchen serve restore`: one instance's database and signing keys in one archive.

The archive is `<instance>-<YYYY-MM-DDTHHMMSSZ>.tar.gz` (mode 0600) holding `db.dump` (pg_dump's custom format),
`session.key`, `token.key` and `manifest.json` (instance, dockitchen version, schema revision, created, the sha256 of
each other member). A copy to S3 goes through the `aws` CLI (`aws s3 cp --sse AES256`); there is no boto3 dependency.
The keys' bytes are read only to copy and hash them: they never reach stdout, a log or an exception.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from dockitchen.server import config as config_mod

KEYS = ("session.key", "token.key")
DUMP = "db.dump"
MANIFEST = "manifest.json"
MEMBERS = (DUMP, *KEYS)
STAMP_FORMAT = "%Y-%m-%dT%H%M%SZ"
_ARCHIVE_RE = re.compile(r"^(?P<instance>[a-z][a-z0-9-]{0,31})-(?P<stamp>\d{4}-\d{2}-\d{2}T\d{6}Z)(?:-\d+)?\.tar\.gz$")
_MAX_MEMBER = 64 * 1024 ** 3


class BackupError(Exception):
    """A refusal or a failure, in one line (never holding a key's bytes)."""


def _stamp(now: dt.datetime | None = None) -> str:
    return (now or dt.datetime.now(dt.UTC)).strftime(STAMP_FORMAT)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def latest_revision() -> int:
    """The newest schema revision this dockitchen knows (its last upgrade script)."""
    from dockitchen.server import dbupgrade
    return dbupgrade.latest_revision()


# ---- Postgres

def pg_tool(name: str, pgdata: Path | None = None) -> str:
    """`pg_dump` or `pg_restore`: the one shipped with pixeltable-pgserver for the major that made `pgdata` (else the
    one a new data dir gets), next to its `postgres`; else the one on PATH."""
    from dockitchen.server import pg
    try:
        import pixeltable_pgserver as pgserver
        from pixeltable_pgserver.utils import POSTGRES_VERSIONS
        version = (pgserver.pgdata_version(pgdata) if pgdata is not None else None) or pg.NEW_INSTALL_POSTGRES_VERSION
        exe = name + (".exe" if os.name == "nt" else "")
        candidate = POSTGRES_VERSIONS.get(version)
        if candidate is not None and (candidate / exe).is_file():
            return str(candidate / exe)
    except ImportError:
        pass
    found = shutil.which(name)
    if found:
        return found
    raise BackupError(f"{name} not found: neither pixeltable-pgserver's nor one on PATH; install PostgreSQL's client "
                      "tools")


def _libpq_uri(uri: str) -> str:
    """A SQLAlchemy URL as libpq takes it (no `+driver`)."""
    return re.sub(r"^postgres(ql)?\+[a-z0-9_]+://", "postgresql://", uri)


def _run(argv: list[str], what: str) -> None:
    try:
        res = subprocess.run(argv, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        raise BackupError(f"{what}: {argv[0]} not found") from None
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip().splitlines()
        raise BackupError(f"{what} failed (exit {res.returncode})" + (f": {detail[-1]}" if detail else ""))


@contextlib.contextmanager
def _database(cfg: config_mod.ServerConfig) -> Iterator[tuple[str, str, Path]]:
    """(libpq URI, SQLAlchemy URI, pgdata) of the embedded Postgres: a running one is reused (a live server's, in this
    process or another), else it is started for the duration and stopped after."""
    from dockitchen.server import pg
    pgdata = (cfg.state_dir / "pgdata").expanduser().resolve()
    if not (pgdata / "PG_VERSION").is_file():
        raise BackupError(f"no database in {pgdata}: nothing to back up")
    mine = pgdata not in pg._servers           # this process already holds it (a server in this process): keep it up
    try:
        uri = pg.start(pgdata)
    except pg.EmbeddedPostgresError as e:
        raise BackupError(f"the embedded Postgres in {pgdata} did not start: {_first(e)}") from None
    try:
        yield _libpq_uri(uri), uri, pgdata
    finally:
        if mine:
            pg.stop(pgdata)


def _first(e: BaseException) -> str:
    """`<type>: <first line>` of an error (a BackupError's own text as it is), for a one-line message."""
    if isinstance(e, BackupError):
        return str(e)
    line = next((ln.strip() for ln in str(e).splitlines() if ln.strip()), "")
    return f"{type(e).__name__}: {line}" if line else type(e).__name__


def _revision(uri: str) -> int:
    from sqlalchemy import create_engine
    from sqlalchemy.exc import SQLAlchemyError

    from dockitchen.server import dbupgrade
    eng = create_engine(uri)
    try:
        return dbupgrade.current_revision(eng)
    except SQLAlchemyError as e:
        raise BackupError(f"could not read the schema revision: {_first(e)}") from None
    finally:
        eng.dispose()


# ---- backup

@dataclass(frozen=True)
class Result:
    instance: str
    stamp: str
    bytes: int
    location: str


def _add(tf: tarfile.TarFile, name: str, data: bytes | None = None, path: Path | None = None) -> None:
    info = tarfile.TarInfo(name)
    info.mode = 0o600
    info.mtime = int(dt.datetime.now(dt.UTC).timestamp())
    if path is not None:
        info.size = path.stat().st_size
        with path.open("rb") as f:
            tf.addfile(info, f)
    else:
        info.size = len(data or b"")
        tf.addfile(info, io.BytesIO(data or b""))


def backup(cfg: config_mod.ServerConfig, to: Path | None = None, s3: str | None = None) -> Result:
    """Write the instance's archive into `to` (default `<state>/backups/`); with `s3`, copy it there with the aws CLI
    and keep the local copy only when `to` was given."""
    if cfg.database_url:
        raise BackupError("this instance uses an external database (database_url): back it up with that database's "
                          "own tools; this command backs up the embedded one")
    if s3 is not None and not re.match(r"^s3://[^/\s]+(/\S*)?$", s3):
        raise BackupError(f"--s3 {s3!r} is not an s3://bucket/prefix/ URL")
    state = cfg.state_dir.expanduser()
    for name in KEYS:
        if not (state / name).is_file():
            raise BackupError(f"no {state / name}: the instance has not made its keys (start it once), or they come "
                              "from the environment, which this backup cannot copy")
    dest = Path(to).expanduser() if to else state / "backups"
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = _stamp()
    name = f"{cfg.instance}-{stamp}.tar.gz"
    final = dest / name
    if final.exists():
        raise BackupError(f"{final} already exists")
    with tempfile.TemporaryDirectory(prefix=".backup-", dir=dest) as tmp:
        work = Path(tmp)
        os.chmod(work, 0o700)
        dump = work / DUMP
        with _database(cfg) as (uri, sa_uri, pgdata):
            _run([pg_tool("pg_dump", pgdata), "-Fc", "--no-password", "-f", str(dump), "-d", uri], "pg_dump")
            revision = _revision(sa_uri)
        sums = {DUMP: _sha256(dump)}
        keys = {}
        for k in KEYS:
            keys[k] = (state / k).read_bytes()
            sums[k] = hashlib.sha256(keys[k]).hexdigest()
        from dockitchen import __version__
        manifest = {"instance": cfg.instance, "dockitchen": __version__, "schema_revision": revision,
                    "created": dt.datetime.strptime(stamp, STAMP_FORMAT).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "sha256": sums}
        part = work / name
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as raw, tarfile.open(fileobj=raw, mode="w:gz") as tf:
            _add(tf, MANIFEST, json.dumps(manifest, indent=2, sort_keys=True).encode())
            _add(tf, DUMP, path=dump)
            for k in KEYS:
                _add(tf, k, keys[k])
        keys.clear()
        os.chmod(part, 0o600)
        size = part.stat().st_size
        location = str(final)
        if s3 is not None:
            url = _free_s3_url(s3.rstrip("/") + "/", name)
            _run(["aws", "s3", "cp", "--only-show-errors", "--sse", "AES256", str(part), url], "aws s3 cp")
            location = url
            if to is not None:
                part.replace(final)
        else:
            part.replace(final)
    return Result(cfg.instance, stamp, size, location)


def _free_s3_url(prefix: str, name: str) -> str:
    """`prefix` + `name`, or with `-1`, `-2`, ... before `.tar.gz` when that key already exists (two backups in one
    second must not overwrite each other)."""
    stem = name[:-len(".tar.gz")]
    for n in range(0, 1000):
        candidate = f"{stem}.tar.gz" if n == 0 else f"{stem}-{n}.tar.gz"
        url = prefix + candidate
        try:
            res = subprocess.run(["aws", "s3", "ls", url], capture_output=True, text=True, check=False)
        except FileNotFoundError:
            raise BackupError("aws s3 ls: aws not found") from None
        if res.returncode not in (0, 1):
            detail = (res.stderr or "").strip().splitlines()
            raise BackupError(f"aws s3 ls failed (exit {res.returncode})" + (f": {detail[-1]}" if detail else ""))
        if not any(ln.split()[-1:] == [candidate] for ln in res.stdout.splitlines()):
            return url
    raise BackupError(f"{prefix}{name}: too many backups with that name")


# ---- restore

@dataclass(frozen=True)
class Checked:
    manifest: dict
    stamp: str
    folder: Path            # holds the verified members


def _fetch(archive: str, into: Path) -> Path:
    if archive.startswith("s3://"):
        name = archive.rstrip("/").rsplit("/", 1)[-1]
        if name in ("", ".", ".."):
            raise BackupError(f"{archive}: no file name in the URL")
        local = into / name
        _run(["aws", "s3", "cp", "--only-show-errors", archive, str(local)], "aws s3 cp")
        return local
    path = Path(archive).expanduser()
    if not path.is_file():
        raise BackupError(f"{path}: no such archive")
    return path


def _extract(path: Path, into: Path) -> dict:
    """The four members, as regular files in `into`; the manifest, parsed. Anything else in the archive is refused."""
    try:
        with tarfile.open(path, "r:gz") as tf:
            seen: set[str] = set()
            for m in tf.getmembers():
                if m.name not in (MANIFEST, *MEMBERS) or not m.isfile() or m.name in seen or m.size > _MAX_MEMBER:
                    raise BackupError(f"{path}: unexpected member {m.name!r}; not a dockitchen backup")
                seen.add(m.name)
                src = tf.extractfile(m)
                fd = os.open(into / m.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as out:
                    shutil.copyfileobj(src, out)
    except (tarfile.TarError, OSError, EOFError) as e:
        raise BackupError(f"{path}: not a readable backup archive ({type(e).__name__})") from None
    missing = [n for n in (MANIFEST, *MEMBERS) if n not in seen]
    if missing:
        raise BackupError(f"{path}: missing {', '.join(missing)}; not a dockitchen backup")
    try:
        manifest = json.loads((into / MANIFEST).read_text())
    except ValueError:
        raise BackupError(f"{path}: manifest.json is not JSON") from None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("sha256"), dict):
        raise BackupError(f"{path}: manifest.json has no sha256 table")
    return manifest


def check(cfg: config_mod.ServerConfig, archive: str, work: Path) -> Checked:
    """Fetch and unpack `archive` into `work`, then refuse it unless it is this instance's, from a schema this
    dockitchen knows, and every member matches its sha256. Changes nothing outside `work`."""
    path = _fetch(archive, work)
    folder = work / "members"
    folder.mkdir(mode=0o700)
    manifest = _extract(path, folder)
    theirs = manifest.get("instance")
    if theirs != cfg.instance:
        raise BackupError(f"the archive is instance {theirs!r}'s, not {cfg.instance!r}'s: restore it into "
                          f"{theirs!r}, or pass that instance's --config")
    revision = manifest.get("schema_revision")
    if not isinstance(revision, int) or isinstance(revision, bool):
        raise BackupError("the manifest has no schema revision; not a dockitchen backup")
    if revision > latest_revision():
        raise BackupError(f"the archive's schema revision {revision} is newer than this dockitchen knows "
                          f"({latest_revision()}); restore it with dockitchen {manifest.get('dockitchen', '?')} or "
                          "newer")
    for name in MEMBERS:
        want = manifest["sha256"].get(name)
        if not isinstance(want, str) or _sha256(folder / name) != want.lower():
            raise BackupError(f"{name}: sha256 does not match the manifest; the archive is damaged, nothing changed")
    for name in KEYS:
        if (folder / name).stat().st_size != 32:
            raise BackupError(f"{name} in the archive is not a 32-byte key; nothing changed")
    m = _ARCHIVE_RE.match(path.name)
    stamp = m.group("stamp") if m else str(manifest.get("created", "?"))
    return Checked(manifest, stamp, folder)


def _postmaster_running(pgdata: Path) -> int | None:
    try:
        from pixeltable_pgserver.utils import PostmasterInfo
        info = PostmasterInfo.read_from_pgdata(pgdata)
    except Exception:   # noqa: BLE001 - a stale or unreadable postmaster.pid is a stopped server
        return None
    if info is not None and info.is_running():
        return info.pid
    return None


def restore(cfg: config_mod.ServerConfig, archive: str, yes: bool) -> str:
    """Refuse, describe (without `yes`) or restore; returns the line to print. Holds the instance lock throughout,
    so the server cannot start mid-restore. A state dir that does not exist yet (a new host) is made, with --yes."""
    from dockitchen.server import statedir
    if cfg.database_url:
        raise BackupError("this instance uses an external database (database_url): restore it with that database's "
                          "own tools; this command restores the embedded one")
    state = cfg.state_dir.expanduser()
    lock = None
    lock_file = state / "serve.lock"
    lock_before = lock_file.read_bytes() if lock_file.is_file() else None

    def take_lock():
        try:
            return statedir.acquire(state, instance=cfg.instance)
        except statedir.AlreadyRunning as e:
            raise BackupError(f"the server is running ({e}); stop it, then restore") from None

    if state.is_dir():
        lock = take_lock()
    try:
        with tempfile.TemporaryDirectory(prefix=".restore-", dir=state if state.is_dir() else None) as tmp:
            work = Path(tmp)
            os.chmod(work, 0o700)
            got = check(cfg, archive, work)
            man = got.manifest
            if not yes:
                if lock is not None:        # a dry run changes nothing: serve.lock keeps its bytes (and is never made)
                    lock.seek(0)
                    lock.truncate()
                    lock.write(lock_before or b"")
                    lock.flush()
                return (f"would restore instance {cfg.instance!r} in {state} from the backup of {got.stamp} "
                        f"(dockitchen {man.get('dockitchen', '?')}, schema revision {man.get('schema_revision')}): "
                        "its pgdata, session.key and token.key would be moved aside to "
                        f"{state}/pre-restore-<now>/ and replaced. Nothing changed; run again with --yes to restore.")
            if lock is None:
                state.mkdir(parents=True, exist_ok=True, mode=0o700)
                lock = take_lock()
            pgdata = state / "pgdata"
            pid = _postmaster_running(pgdata)
            if pid is not None:
                raise BackupError(f"the embedded Postgres in {pgdata} is still running (pid {pid}); stop what "
                                  "holds it, then restore")
            aside = state / f"pre-restore-{_stamp()}"
            aside.mkdir(mode=0o700)
            moved: list[str] = []
            loading = False
            failed = aside / "failed-restore"
            try:
                for name in ("pgdata", *KEYS):
                    if (state / name).exists():
                        (state / name).replace(aside / name)
                        moved.append(name)
                loading = True
                _load(cfg, got.folder, pgdata)
            except BaseException as e:
                if loading:         # what the attempt made goes to failed-restore/, then the originals come back
                    failed.mkdir(mode=0o700)
                    for name in ("pgdata", *KEYS):
                        if (state / name).exists():
                            (state / name).replace(failed / name)
                for name in moved:
                    (aside / name).replace(state / name)
                if not isinstance(e, Exception):        # Ctrl-C: rolled back, then let it through
                    raise
                where = f"; the failed attempt is in {failed}" if loading else ""
                raise BackupError(f"restore failed ({_first(e)}); the previous state is back in place{where}") from None
            return (f"restored {cfg.instance} {got.stamp} into {state} (schema revision {man.get('schema_revision')} "
                    f"upgraded to {latest_revision()}); the previous state is in {aside}")
    finally:
        if lock is not None:
            lock.close()
            if not yes and lock_before is None:
                lock_file.unlink(missing_ok=True)


def _load(cfg: config_mod.ServerConfig, folder: Path, pgdata: Path) -> None:
    """A fresh embedded Postgres, the dump restored into it, both keys put back (0600), then the normal upgrades."""
    from dockitchen.server import dbupgrade, pg
    uri = pg.start(pgdata)
    try:
        _run([pg_tool("pg_restore", pgdata), "--no-password", "--no-owner", "--exit-on-error", "--single-transaction",
              "-d", _libpq_uri(uri), str(folder / DUMP)], "pg_restore")
        for name in KEYS:
            target = cfg.state_dir.expanduser() / name
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f, (folder / name).open("rb") as src:
                shutil.copyfileobj(src, f)
            os.chmod(target, 0o600)
        from sqlalchemy import create_engine
        eng = create_engine(uri)
        try:
            dbupgrade.upgrade(eng)
        finally:
            eng.dispose()
    finally:
        pg.stop(pgdata)


# ---- CLI

def add_parsers(sub) -> None:
    for name, help in (("backup", "back up this instance's database and keys into one archive (optionally to S3)"),
                       ("restore", "restore this instance from a backup archive (the server stopped)")):
        p = sub.add_parser(name, help=help)
        if name == "restore":
            p.add_argument("archive", help="the archive: a local path or an s3:// URL")
        which = p.add_mutually_exclusive_group()
        which.add_argument("--config", metavar="FILE", default=argparse.SUPPRESS,
                           help="the instance's YAML configuration")
        which.add_argument("--instance", metavar="NAME", help="the instance (its state dir: ~/.dockitchen/<NAME>)")
        if name == "backup":
            p.add_argument("--to", metavar="DIR", help="where the archive goes (default: <state dir>/backups/)")
            p.add_argument("--s3", metavar="URL", help="also copy it to s3://bucket/prefix/ with the aws CLI")
            p.add_argument("--json", action="store_true", help="print the result as one JSON object")
        else:
            p.add_argument("--yes", action="store_true", help="restore (without it: say what would change)")


def main(cfg: config_mod.ServerConfig, args) -> int:
    if not re.match(config_mod.INSTANCE_RE, cfg.instance):
        print(f"dockitchen serve: instance {cfg.instance!r} must match {config_mod.INSTANCE_RE}", file=sys.stderr)
        return 2
    try:
        if args.command == "backup":
            res = backup(cfg, Path(args.to) if args.to else None, args.s3)
            if args.json:
                print(json.dumps({"instance": res.instance, "stamp": res.stamp, "bytes": res.bytes,
                                  "location": res.location}))
            else:
                print(f"backup {res.instance} {res.stamp} {res.bytes} bytes {res.location}")
            return 0
        print(restore(cfg, args.archive, args.yes))
        return 0
    except BackupError as e:
        print(f"dockitchen serve {args.command}: {e}", file=sys.stderr)
        return 2
    except Exception as e:     # noqa: BLE001 - Postgres or the database driver: one line and exit 2, never a traceback
        from sqlalchemy.exc import SQLAlchemyError

        from dockitchen.server import pg
        if not isinstance(e, (pg.EmbeddedPostgresError, SQLAlchemyError)):
            raise
        print(f"dockitchen serve {args.command}: {_first(e)}", file=sys.stderr)
        return 2
