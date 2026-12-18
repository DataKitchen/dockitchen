"""`dockitchen serve`: run the server for one instance."""
from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="dockitchen serve", description="Run the DocKitchen server for one instance.")
    ap.add_argument("--config", metavar="FILE", help="the instance's YAML configuration")
    ap.add_argument("--single-user", action="store_true", default=None, help="one person, loopback only")
    ap.add_argument("--state-dir", metavar="DIR", help="the instance's state directory (database, locks, keys)")
    ap.add_argument("--bind", metavar="HOST", help="the address to listen on")
    ap.add_argument("--database-url", metavar="URL", help="an external Postgres instead of the embedded one")
    ap.add_argument("--tls-cert", metavar="FILE", help="serve https directly with this certificate (with --tls-key)")
    ap.add_argument("--tls-key", metavar="FILE", help="the certificate's private key")
    ap.add_argument("--trusted-proxy", metavar="IP", action="append",
                    help="a reverse proxy whose X-Forwarded-Proto and X-Forwarded-For count (repeatable)")
    return ap


def build_config(argv: list[str]):
    from dockitchen.server import config
    args = _parser().parse_args(argv)
    cfg = config.load(args)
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


def main(argv: list[str]) -> int:
    from dockitchen import server
    try:
        cfg = build_config(argv)
    except (ValueError, OSError) as e:
        print(f"dockitchen serve: {e}", file=sys.stderr)
        return 2
    return server.run(cfg)
