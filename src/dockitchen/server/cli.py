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
    return replace(cfg, **over) if over else cfg


def main(argv: list[str]) -> int:
    from dockitchen import server
    try:
        cfg = build_config(argv)
    except (ValueError, OSError) as e:
        print(f"dockitchen serve: {e}", file=sys.stderr)
        return 2
    return server.run(cfg)
