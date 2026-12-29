"""`dockitchen plugin new <kind> <name>`: a starter package for a plugin of any of the five kinds (0.7 P4).

The package is `dockitchen-<name>` (import name `dockitchen_<name>`, hyphens as underscores), in a new folder of that
name (or `--dir`). It has a pyproject with the `dockitchen.plugins` entry point, the plugin's module with a small
working implementation, a `plugin.yaml` manifest for the kinds that use one (step and destination), a test that runs
the contract checks (and, for a destination, a recorded-HTTP publish), a README and a GitHub Actions file that tests
it and publishes a tagged release to PyPI with trusted publishing. Installed (`pip install -e ".[test]"`), it passes
its own tests and `dockitchen plugin check <name>` as made.

The templates are `data/plugin_kit/common/` (every kind) and `data/plugin_kit/<kind>/`; a file ends in `.tmpl`, a
folder named `__package__` becomes the import name, `_github` and `_gitignore` become `.github` and `.gitignore`, and
`ABOUT.md` is the kind's part of the README (not a file of the package). `{{key}}` (no spaces) is replaced by
`fields()`'s value; `${{ ... }}` in the Actions file is left alone.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import dockitchen
from dockitchen.plugins.registry import KINDS

KIT = Path(__file__).parent / "data" / "plugin_kit"
NAME_RE = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*\Z")      # \Z: `$` would let a trailing newline in
PLACEHOLDER = re.compile(r"\{\{([a-z_]+)\}\}")
RENAMES = {"_github": ".github", "_gitignore": ".gitignore"}
DESCRIPTIONS = {
    "backend": "A DocKitchen model backend",
    "step": "A DocKitchen step",
    "destination": "A DocKitchen publish destination",
    "image_maker": "A DocKitchen image maker",
    "notifier": "A DocKitchen notifier",
}


class KitError(ValueError):
    """A name, kind or folder `plugin new` cannot use."""


def check_name(name: str) -> None:
    if not NAME_RE.match(name or ""):
        raise KitError(f"plugin name {name!r}: use lowercase letters, digits and single hyphens, starting with a "
                       f"letter (for example wiki or team-chat)")


def check_not_builtin(kind: str, name: str) -> None:
    """A built-in always wins a name clash (0.7 P2), so a plugin named like a built-in of its kind would never run."""
    from dockitchen.plugins import registry
    registry._register_bundled()
    if (kind, name) in registry._bundled:
        raise KitError(f"a built-in {kind} named {name} ships with DocKitchen, and a built-in always wins a name "
                       f"clash, so this plugin would never run; pick another name")


def fields(kind: str, name: str) -> dict[str, str]:
    """The values the templates' `{{key}}` placeholders take."""
    if kind not in KINDS:
        raise KitError(f"kind {kind!r}: one of {', '.join(KINDS)}")
    check_name(name)
    check_not_builtin(kind, name)
    major, minor = dockitchen.__version__.split(".")[:2]
    under = name.replace("-", "_")
    values = {
        "name": name,
        "kind": kind,
        "dist": f"dockitchen-{name}",
        "package": f"dockitchen_{under}",
        "class_name": "".join(part.capitalize() for part in name.split("-")),
        "secret": f"PUBLISH_{under.upper()}_KEY",                   # a destination's key (a server wants PUBLISH_)
        "notify_secret": f"{under.upper()}_WEBHOOK_URL",            # a notifier rule's key
        "description": f"{DESCRIPTIONS[kind]}: {name}",
        "dockitchen_floor": f"{major}.{minor}",
    }
    about = (KIT / kind / "ABOUT.md").read_text(encoding="utf-8").strip()
    return {**values, "about": _fill(about, values, f"{kind}/ABOUT.md")}


def _fill(text: str, values: dict[str, str], where: str) -> str:
    def one(m: re.Match) -> str:
        if m.group(1) not in values:
            raise KitError(f"{where}: unknown placeholder {m.group(0)}")      # a broken template, not the user's fault
        return values[m.group(1)]
    return PLACEHOLDER.sub(one, text)


def files(kind: str, name: str) -> dict[str, str]:
    """The package's files: relative POSIX path to text."""
    values = fields(kind, name)
    out: dict[str, str] = {}
    for root in (KIT / "common", KIT / kind):
        for src in sorted(root.rglob("*.tmpl")):
            parts = [values["package"] if p == "__package__" else RENAMES.get(p, p)
                     for p in src.relative_to(root).with_suffix("").parts]
            out["/".join(parts)] = _fill(src.read_text(encoding="utf-8"), values, str(src.relative_to(KIT)))
    return out


def make(kind: str, name: str, folder: Path | None = None) -> Path:
    """Write the package into `folder` (default `./dockitchen-<name>`), which must not exist or be empty. Returns it."""
    made = files(kind, name)            # validates kind and name before anything is written
    folder = Path(folder) if folder is not None else Path.cwd() / f"dockitchen-{name}"
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise KitError(f"{folder} already exists and is not empty; pick another --dir")
    for rel, text in made.items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    return folder


def command(argv: list[str]) -> int:
    """`dockitchen plugin new <kind> <name> [--dir FOLDER]` (cli._plugin hands `new` here)."""
    from dockitchen import jsonout
    ap = argparse.ArgumentParser(prog="dockitchen plugin new",
                                 description="Make a starter package for a plugin: entry point, manifest, a working "
                                             "minimal implementation, a test, a README and a CI file.")
    ap.add_argument("kind", choices=KINDS)
    ap.add_argument("name", help="lowercase letters, digits and hyphens; the package is dockitchen-<name>")
    ap.add_argument("--dir", type=Path, help="where to make it (default: ./dockitchen-<name>)")
    args = ap.parse_args(argv)
    try:
        folder = make(args.kind, args.name, args.dir)
    except KitError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    made = sorted(files(args.kind, args.name))
    print(f"made {folder} ({args.kind} {args.name}, {len(made)} files)")
    print("next:")
    print(f"  cd {folder}")
    print('  pip install -e ".[test]"')
    print("  pytest")
    print(f"  dockitchen plugin check {args.name} --kind {args.kind}")
    jsonout.put(path=str(folder), kind=args.kind, name=args.name, files=made)
    return 0
