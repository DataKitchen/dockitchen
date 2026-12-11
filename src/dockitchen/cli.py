"""The `dockitchen` command: the engine's subcommands, plus forwarding subcommands for the page and publish tools."""
import argparse
import importlib
import sys

from dockitchen import __version__

TAGLINE = "DocKitchen: Repeatable content, made by your team with AI."

# dockitchen <name> <args> calls dockitchen.<module>.main(<args>)
FORWARDING = {
    "canvas": ("flow_canvas", "build a document's flow canvas"),
    "library": ("library", "build the Library page"),
    "publish-queue": ("publish_queue", "request or process publishes"),
    "meta-review": ("meta_review", "pick the review points to apply"),
    "gdoc-export": ("gdoc_export", "export a document as .docx for Google Docs"),
    "view": ("view", "show a document's step graph (read-only; --open, --mermaid, --ascii)"),
}


def _parser() -> argparse.ArgumentParser:
    """The top-level help: the engine's subcommands (with their help lines) and the forwarding ones."""
    from dockitchen.engine import cli as engine_cli
    ap = argparse.ArgumentParser(prog="dockitchen", description=TAGLINE)
    ap.add_argument("--version", action="version", version=f"dockitchen {__version__}")
    sub = ap.add_subparsers(dest="cmd", metavar="<command>")
    engine_sub = next(a for a in engine_cli._parser()._actions if isinstance(a, argparse._SubParsersAction))
    for choice in engine_sub._choices_actions:
        sub.add_parser(choice.dest, help=choice.help)
    for name, (_, help) in FORWARDING.items():
        sub.add_parser(name, help=help)
    sub.add_parser("workspace", help="show the workspace and its paths ([--json])")
    return ap


# Commands that run whatever the workspace's `requires` says: they show it, set a workspace up, or must stay silent.
NO_REQUIRES_CHECK = {"workspace", "init", "clone", "connect", "hook"}


def _check_requires(argv: list[str]) -> None:
    """Refuse (WorkspaceError, one line) when the workspace needs a newer dockitchen. Outside any workspace there is
    nothing to check; the command itself says what is missing."""
    if not argv or argv[0].startswith("-") or argv[0] in NO_REQUIRES_CHECK:     # --version, --help, the exempt
        return
    from dockitchen import workspace
    try:
        s = workspace.settings()
    except workspace.WorkspaceError:
        return
    workspace.check_requires(s, __version__)


def main(argv: list[str] | None = None) -> int:
    from dockitchen.workspace import WorkspaceError
    try:
        return _main(argv)
    except WorkspaceError as e:     # outside any workspace, or it needs a newer dockitchen: one line, no traceback
        print(e, file=sys.stderr)
        return 2


def _main(argv: list[str] | None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    _check_requires(argv)
    if argv and argv[0] == "workspace":
        from dockitchen import workspace
        return workspace.main(argv[1:])
    if argv and argv[0] in FORWARDING:
        module = importlib.import_module(f"dockitchen.{FORWARDING[argv[0]][0]}")
        return module.main(argv[1:]) or 0
    if not argv or argv[0].startswith("-"):
        ap = _parser()
        ap.parse_args(argv)     # --help and --version exit here
        ap.print_help()
        return 0
    from dockitchen.engine import cli as engine_cli
    return engine_cli.main(argv)
