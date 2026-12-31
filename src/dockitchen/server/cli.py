"""`dockitchen serve`: run the server for one instance."""
from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="dockitchen serve", description="Run the DocKitchen server for one instance.")
    ap.add_argument("--config", metavar="FILE", help="the instance's YAML configuration")
    ap.add_argument("--env-file", metavar="FILE",
                    help="the instance's secrets, one KEY=value per line; they win over the environment")
    ap.add_argument("--single-user", action="store_true", default=None, help="one person, loopback only")
    ap.add_argument("--state-dir", metavar="DIR", help="the instance's state directory (database, locks, keys)")
    ap.add_argument("--bind", metavar="HOST", help="the address to listen on")
    ap.add_argument("--database-url", metavar="URL", help="an external Postgres instead of the embedded one")
    ap.add_argument("--tls-cert", metavar="FILE", help="serve https directly with this certificate (with --tls-key)")
    ap.add_argument("--tls-key", metavar="FILE", help="the certificate's private key")
    ap.add_argument("--trusted-proxy", metavar="IP", action="append",
                    help="a reverse proxy whose X-Forwarded-Proto and X-Forwarded-For count (repeatable)")
    sub = ap.add_subparsers(dest="command", metavar="setup|admin|service|backup|restore|drain")
    admin = sub.add_parser("admin", help="manage accounts on this host (no web route does this)")
    add = admin.add_subparsers(dest="admin_command", required=True, metavar="add").add_parser(
        "add", help="create an admin account")
    add.add_argument("email")
    add.add_argument("--name", default="", help="the display name")
    add.add_argument("--user-id", metavar="ID", help="the account's id (default: the email's local part)")
    add.add_argument("--password-stdin", action="store_true",
                     help="read the password as one line from stdin (default: ask on the terminal)")
    from dockitchen.server import backup, drain, service, setup
    setup.add_parser(sub)
    service.add_parser(sub)
    backup.add_parsers(sub)
    drain.add_parser(sub)
    return ap


def build_config(argv: list[str]):
    import os

    from dockitchen.server import config
    args = _parser().parse_args(argv)
    instance = getattr(args, "instance", None)          # `backup`/`restore`/`drain --instance NAME`, not --config
    if instance and getattr(args, "config", None):
        raise ValueError("--instance and --config both name the instance; pass one")
    cfg = config.load(args, {**os.environ, config.ENV_PREFIX + "INSTANCE": instance} if instance else os.environ)
    over: dict = {}
    if args.single_user:
        over["single_user"] = True
    if args.state_dir:
        over["state_dir"] = Path(args.state_dir).expanduser()
    if args.bind:
        over["host"] = args.bind
    if args.database_url:
        over["database_url"] = args.database_url
    if args.tls_cert:
        over["tls_cert"] = Path(args.tls_cert).expanduser()
    if args.tls_key:
        over["tls_key"] = Path(args.tls_key).expanduser()
    if args.trusted_proxy:
        over["trusted_proxies"] = tuple(args.trusted_proxy)
    cfg = replace(cfg, **over) if over else cfg
    if (not cfg.public_url and cfg.single_user and config.is_loopback(cfg.host) and not cfg.trusted_proxy
            and not cfg.trusted_proxies):
        cfg = replace(cfg, public_url=f"http://127.0.0.1:{cfg.port}")   # as config.load does for the same setup
    return cfg


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    import getpass
    pw = getpass.getpass("Password: ")
    if getpass.getpass("Again: ") != pw:
        raise ValueError("the two passwords differ")
    return pw


def create_admin(cfg, email: str, name: str, password: str, user_id: str | None = None):
    """Create an admin account straight in the database, on the host. Starts the embedded Postgres when it is not
    running (a running one is reused, so this works beside a live server); takes no instance lock. Returns the
    account's (user id, email); raises what `accounts.create` raises."""
    from sqlalchemy.orm import Session

    from dockitchen.server import accounts, db, dbupgrade, pg
    pgdata = None
    engine = None
    try:
        if cfg.database_url:
            uri = cfg.database_url
        else:
            pgdata = cfg.state_dir / "pgdata"
            uri = pg.start(pgdata)
        engine = db.init_engine(uri)
        dbupgrade.upgrade(engine)
        with Session(engine) as sess:
            acct = accounts.create(sess, email, name, "password", "admin", password=password, approved_by="cli",
                                   user_id=user_id)
            return acct.user_id, acct.email
    finally:
        if engine is not None:
            engine.dispose()
        if pgdata is not None:
            pg.stop(pgdata)


def admin_add(cfg, args) -> int:
    from dockitchen.server import accounts, config
    config.validate(cfg)
    password = _read_password(args.password_stdin)
    try:
        user_id, email = create_admin(cfg, args.email, args.name, password, args.user_id)
    except accounts.IdTaken as e:
        print(f"dockitchen serve: {e}; pass --user-id {e.suggestion}", file=sys.stderr)
        return 2
    print(f"admin {user_id} <{email}> created")
    return 0


def main(argv: list[str]) -> int:
    from dockitchen import server
    try:
        args = _parser().parse_args(argv)
        if args.command == "setup":
            from dockitchen.server import setup
            return setup.main(args)
        if args.env_file:       # before the configuration is read and checked: it needs some of them
            import os

            from dockitchen.server import config
            os.environ.update(config.read_env_file(Path(args.env_file)))
        if args.command == "service":
            from dockitchen.server import service
            return service.main(args)
        cfg = build_config(argv)
        if args.command == "admin":
            return admin_add(cfg, args)
        if args.command in ("backup", "restore"):
            from dockitchen.server import backup
            return backup.main(cfg, args)
        if args.command == "drain":
            from dockitchen.server import drain
            return drain.main(cfg, args)
    except (ValueError, OSError) as e:
        if args.command == "drain" and getattr(args, "json", False):       # --json: one JSON object, stdout only
            import json
            print(json.dumps({"error": str(e)}))
            return 2
        print(f"dockitchen serve: {e}", file=sys.stderr)
        return 2
    return server.run(cfg)
