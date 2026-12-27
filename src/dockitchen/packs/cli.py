"""`dockitchen pack check <path>`: run a pack's rules (the allowlist, the pack file, its contents list, the limits) on
a folder and report every problem. Exit 0 when it would load, 1 with each problem on its own line. Nothing is
fetched, run or changed. (`pack add`, `update`, `remove` and `list` come with 0.7's pull work; they call
dockitchen.packs.install and remove.)
"""
from __future__ import annotations

import argparse
from pathlib import Path

from dockitchen import jsonout


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen pack", description="Content packs: reviewers, voices and templates "
                                 "as Markdown and YAML.")
    sp = ap.add_subparsers(dest="action", required=True)
    c = sp.add_parser("check", help="check a pack folder against the pack rules and list every problem")
    c.add_argument("path", help="the pack's folder (holding dockitchen.pack.yaml)")
    from . import make_cli          # new and share (P11)
    make_cli.add_parsers(sp)
    a = ap.parse_args(argv)
    if a.action in make_cli.ACTIONS:
        return make_cli.run(a)
    return _check(Path(a.path).expanduser())


def _check(folder: Path) -> int:
    from dockitchen import __version__
    from . import check, manifest
    problems = check.check_folder(folder, __version__)
    name = ""
    f = folder / manifest.FILE
    if f.is_file():
        data = manifest.parse(f.read_text(encoding="utf-8", errors="replace"))[0] or {}
        name = str(data.get("name") or "")
    for p in problems:
        print(p)
    if not problems:
        print(f"pack {name or folder}: ok")
    jsonout.put(path=str(folder), name=name, ok=not problems, problems=list(problems))
    return 1 if problems else 0
