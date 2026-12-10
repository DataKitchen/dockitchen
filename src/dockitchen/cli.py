import argparse

from dockitchen import __version__

TAGLINE = "DocKitchen: Repeatable content, made by your team with AI."


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dockitchen", description=TAGLINE)
    parser.add_argument("--version", action="version", version=f"dockitchen {__version__}")
    parser.parse_args(argv)
    parser.print_help()
    return 0
