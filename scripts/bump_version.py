"""Bump DocKitchen's own release version: `python scripts/bump_version.py OLD NEW [--dry-run] [--date YYYY-MM-DD]`.

It changes only the strings that carry the release version, each matched in its own context:

- `version = "OLD"` in pyproject.toml, dockitchen's own entry in uv.lock, `__version__` in src/dockitchen/__init__.py;
- `"version": "OLD"` in .claude-plugin/plugin.json and marketplace.json;
- the installers' pins (`DOCKITCHEN_VERSION="OLD"` in install/install.sh, `$DockitchenVersion = "OLD"` in
  install/install.ps1);
- "This skill is version OLD." in both SKILL.md copies;
- every `dockitchen@vOLD` install pin (the GitHub installs, the CI action, dockitchen-ghost) and the
  `{"version":"OLD"` sample answer in README.md, docs/ and plugins/*/README.md;
- the version the release tests expect (tests/test_package.py, tests/test_entry_points.py);
- `## Unreleased` in CHANGELOG.md becomes `## NEW (YYYY-MM-DD)`.

It never touches a dependency specifier (a line with `<`, `>`, `~=`, `==` or `!=` before the version) or prose that
names a version ("written by 0.7.0 or earlier", "since 0.7.1", "## Upgrading to 0.7.1"): the 0.7.1 bump was a blanket
replace that changed both. It prints every file it changes; `--dry-run` prints them and writes nothing. For a new minor
version, raise the `dockitchen>=` floors by hand (CONTRIBUTING.md, "How releases are cut").
"""
from __future__ import annotations

import argparse
import datetime
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION = re.compile(r"\d+\.\d+\.\d+")


def _rules(old: str) -> list[tuple[str, re.Pattern]]:
    """(file glob, pattern): each pattern's group `v` is the version to replace, everything around it is context."""
    o = re.escape(old)
    v = f"(?P<v>{o})"
    return [
        ("pyproject.toml", re.compile(rf'^version = "{v}"$', re.M)),
        ("uv.lock", re.compile(rf'^name = "dockitchen"\nversion = "{v}"$', re.M)),
        ("src/dockitchen/__init__.py", re.compile(rf'^__version__ = "{v}"$', re.M)),
        (".claude-plugin/plugin.json", re.compile(rf'"version": "{v}"')),
        (".claude-plugin/marketplace.json", re.compile(rf'"version": "{v}"')),
        ("install/install.sh", re.compile(rf'^DOCKITCHEN_VERSION="{v}"$', re.M)),
        ("install/install.ps1", re.compile(rf'^\$DockitchenVersion = "{v}"$', re.M)),
        ("skills/dockitchen/SKILL.md", re.compile(rf"This skill is version {v}\.")),
        ("src/dockitchen/data/agents/SKILL.md", re.compile(rf"This skill is version {v}\.")),
        ("README.md", re.compile(rf"dockitchen@v{v}\b")),
        ("docs/**/*.md", re.compile(rf"dockitchen@v{v}\b")),
        ("docs/**/*.md", re.compile(rf'\{{"version":"{v}"')),
        ("plugins/*/README.md", re.compile(rf"dockitchen@v{v}\b")),
        ("tests/test_package.py", re.compile(rf'(?:"dockitchen |== "){v}"')),
        ("tests/test_entry_points.py", re.compile(rf'(?:"dockitchen |== "){v}"')),
    ]


def _dependency_line(line: str, old: str) -> bool:
    """A dependency specifier names the version after a comparison: `<0.7.0`, `>=0.7.1`, `~=0.7`, `==0.7.1`."""
    return re.search(rf"(?:<|>|~=|==|!=)=?\s*v?{re.escape(old)}\b", line) is not None


def _bump_text(text: str, pattern: re.Pattern, old: str, new: str) -> str:
    out, last = [], 0
    for m in pattern.finditer(text):
        start, end = m.start("v"), m.end("v")
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", end)
        line = text[line_start: len(text) if line_end < 0 else line_end]
        if _dependency_line(line, old):
            continue
        out.append(text[last:start])
        out.append(new)
        last = end
    out.append(text[last:])
    return "".join(out)


def _changelog(text: str, new: str, date: str) -> str:
    return re.sub(r"^## Unreleased[ \t]*$", f"## {new} ({date})", text, count=1, flags=re.M)


def plan(root: Path, old: str, new: str, date: str) -> dict[Path, str]:
    """Every file that changes -> its new text."""
    texts: dict[Path, str] = {}
    for glob, pattern in _rules(old):
        for path in sorted(root.glob(glob)):
            if not path.is_file() or any(part in (".venv", "node_modules", ".git") for part in path.parts):
                continue
            current = texts.get(path) or path.read_text(encoding="utf-8")
            texts[path] = _bump_text(current, pattern, old, new)
    log = root / "CHANGELOG.md"
    if log.is_file():
        texts[log] = _changelog(log.read_text(encoding="utf-8"), new, date)
    return {p: t for p, t in texts.items() if t != p.read_text(encoding="utf-8")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bump_version.py", description="Bump DocKitchen's own release version strings.")
    ap.add_argument("old", help="the version now, X.Y.Z (pyproject.toml's)")
    ap.add_argument("new", help="the new version, X.Y.Z")
    ap.add_argument("--dry-run", action="store_true", help="print the files it would change; write nothing")
    ap.add_argument("--date", default=datetime.date.today().isoformat(), help="the release date (default: today)")
    ap.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    for v in (args.old, args.new):
        if not VERSION.fullmatch(v):
            print(f"bump_version: {v!r} is not a version X.Y.Z", file=sys.stderr)
            return 2
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.date):
        print(f"bump_version: --date {args.date!r} is not YYYY-MM-DD", file=sys.stderr)
        return 2
    root = args.root.resolve()
    m = re.search(r'^version = "([^"]+)"$', (root / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    if not m or m.group(1) != args.old:
        print(f"bump_version: pyproject.toml says version {m.group(1) if m else '(none)'}, not {args.old}",
              file=sys.stderr)
        return 2
    changes = plan(root, args.old, args.new, args.date)
    log = root / "CHANGELOG.md"
    if log.is_file() and log not in changes:
        print("bump_version: warning: CHANGELOG.md has no `## Unreleased` heading; add the release notes by hand",
              file=sys.stderr)
    verb = "would change" if args.dry_run else "changed"
    for path, text in sorted(changes.items()):
        if not args.dry_run:
            path.write_text(text, encoding="utf-8", newline="")   # LF as read (universal newlines), CRLF on no OS
        print(f"{verb} {path.relative_to(root).as_posix()}")
    print(f"{'dry run: ' if args.dry_run else ''}{len(changes)} files, {args.old} -> {args.new}")
    if args.old.split(".")[:2] != args.new.split(".")[:2]:
        print("a new minor version: raise the dockitchen>= floors by hand (plugins/dockitchen-ghost/pyproject.toml, "
              "the plugin kit); tests/test_version_pins.py names them")
    return 0


if __name__ == "__main__":
    sys.exit(main())
