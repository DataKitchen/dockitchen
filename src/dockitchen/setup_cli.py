"""`dockitchen workspace list|add|use|remove`: the user's named workspaces (see userconfig.py)."""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from dockitchen import userconfig
from dockitchen.workspace import FILE, WorkspaceError

SUBCOMMANDS = ("list", "add", "use", "remove")


def _git(root: Path, *args: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen workspace", description="Your named workspaces")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="|".join(SUBCOMMANDS))
    p = sub.add_parser("list", help="the named workspaces and which is current")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("add", help="name a workspace (records its git origin and branch)")
    p.add_argument("name")
    p.add_argument("path", nargs="?", help="the workspace folder (default: the workspace around the current folder)")
    p = sub.add_parser("use", help="make a named workspace the one used outside every workspace")
    p.add_argument("name")
    p = sub.add_parser("remove", help="forget a name (never deletes files)")
    p.add_argument("name")
    a = ap.parse_args(argv)

    if a.cmd == "list":
        cfg = userconfig.load()
        rows = [{"name": n, "current": n == cfg["current"], "path": w.get("path"), "remote": w.get("remote"),
                 "branch": w.get("branch"), "exists": bool(w.get("path")) and (Path(w["path"]) / FILE).is_file()}
                for n, w in cfg["workspaces"].items()]
        if a.json:
            print(json.dumps({"config": str(userconfig.path()), "current": cfg["current"], "workspaces": rows}, indent=1))
            return 0
        if not rows:
            print(f"no named workspaces; add one: dockitchen workspace add <name> [<path>]  ({userconfig.path()})")
        for r in rows:
            gone = "" if r["exists"] else f"  (no {FILE} there)"
            print(f"{'*' if r['current'] else ' '} {r['name']}  {r['path']}{gone}")
        return 0
    if a.cmd == "add":
        if a.path:
            root = Path(a.path).expanduser().resolve()
        else:
            from dockitchen.workspace import workspace_root
            root = workspace_root()
        if not (root / FILE).is_file():
            raise WorkspaceError(f"{root} has no {FILE}; run `dockitchen init` there first")
        userconfig.add(a.name, root, remote=_git(root, "remote", "get-url", "origin"),
                       branch=_git(root, "branch", "--show-current"))
        print(f"added workspace '{a.name}': {root}")
    elif a.cmd == "use":
        userconfig.use(a.name)
        print(f"current workspace: {a.name}")
    else:
        userconfig.remove(a.name)
        print(f"removed '{a.name}' from {userconfig.path()}; no files were deleted")
    return 0
