"""Write THIRD_PARTY_NOTICES.md: every runtime dependency in uv.lock (version, license, project URL), then what is
copied into the package.

Run it after a dependency change, with every extra installed so each package's metadata can be read:

    uv run --all-extras python scripts/build_third_party_notices.py          # rewrite the file
    uv run --all-extras python scripts/build_third_party_notices.py --check  # exit 1 when the file is out of date

The runtime set is the closure of `[project].dependencies` in uv.lock, and each extra's closure on top of it. Versions
come from uv.lock. License and URL come from the installed package's metadata; a package that cannot be installed on
this platform (a Windows-only or Linux-only one) takes its entry from KNOWN, and a package with neither is an error.
"""
from __future__ import annotations

import argparse
import importlib.metadata as md
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "uv.lock"
OUT = ROOT / "THIRD_PARTY_NOTICES.md"
PROJECT = "dockitchen"

# Packages that only install on another platform: (license, project URL), checked against PyPI when added.
KNOWN = {
    "backports-tarfile": ("MIT", "https://github.com/jaraco/backports.tarfile"),
    "colorama": ("BSD-3-Clause", "https://github.com/tartley/colorama"),
    "httpx2-jsfetch": ("BSD-3-Clause", "https://pypi.org/project/httpx2-jsfetch/"),
    "jeepney": ("MIT", "https://gitlab.com/takluyver/jeepney"),
    "pywin32": ("PSF-2.0", "https://github.com/mhammond/pywin32"),
    "pywin32-ctypes": ("BSD-3-Clause", "https://github.com/enthought/pywin32-ctypes"),
    "secretstorage": ("BSD-3-Clause", "https://github.com/mitya57/secretstorage"),
}

# Trove classifiers to SPDX ids, for packages whose metadata names no license expression.
CLASSIFIERS = {
    "Apache Software License": "Apache-2.0",
    "BSD License": "BSD",
    "MIT License": "MIT",
    "MIT No Attribution License (MIT-0)": "MIT-0",
    "ISC License (ISCL)": "ISC",
    "Python Software Foundation License": "PSF-2.0",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "GNU Lesser General Public License v3 (LGPLv3)": "LGPL-3.0",
    "The Unlicense (Unlicense)": "Unlicense",
}
URL_KEYS = ("homepage", "home", "source", "source code", "repository", "code", "github")

COPIED = """\
## Copied into this package

- **Code ported from DataOps TestGen** (Apache-2.0, Copyright DataKitchen, Inc.,
  https://github.com/DataKitchen/dataops-testgen). Each ported file says so on its first line, naming the TestGen file
  it came from: `server/db.py`, `server/mcp_confirm.py`, `server/mcp_errors.py`, `server/mcp_http.py`,
  `server/middleware.py`, `server/oauth/metadata.py`, `server/oauth/models.py`, `server/oauth/routes.py`,
  `server/oauth/server.py`, `server/oauth/tokens.py`, `server/pg.py` and `server/workers.py`, all under
  `src/dockitchen/`.
- **Personal access tokens**, adapted from DataOps TestGen Enterprise (Copyright DataKitchen, Inc.):
  `src/dockitchen/server/pat.py`, `src/dockitchen/app/api/tokens.py` and the tokens page
  (`src/dockitchen/app/static/pages/tokens.js`, `tokens.css`).
- **PostgreSQL**, the embedded database. It is not copied into this package: the `pixeltable-pgserver` wheel listed
  above ships PostgreSQL's binaries (PostgreSQL License, Copyright The PostgreSQL Global Development Group and The
  Regents of the University of California, https://www.postgresql.org/about/licence/).
- **`src/dockitchen/server/data/common-passwords.txt`**, SecLists'
  `Passwords/Common-Credentials/10k-most-common.txt`, unmodified (MIT, Copyright (c) 2018 Daniel Miessler,
  https://github.com/danielmiessler/SecLists).
"""


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def runtime_sets(lock_path: Path = LOCK) -> tuple[dict[str, str], dict[str, set[str]]]:
    """({package: locked version} for the whole runtime set, {"": the base closure, <extra>: what it adds}). Markers
    are ignored, so a package for any platform is listed."""
    lock = tomllib.loads(lock_path.read_text())
    packages = {norm(p["name"]): p for p in lock["package"]}
    root = packages[PROJECT]

    def closure(names) -> set[str]:
        seen: set[str] = set()
        todo = [norm(n) for n in names]
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            todo += [norm(d["name"]) for d in packages[name].get("dependencies", [])]
        return seen

    base = closure(d["name"] for d in root.get("dependencies", []))
    groups = {"": base}
    for extra, deps in sorted(root.get("optional-dependencies", {}).items()):
        if extra != "all":          # `all` is the other extras together
            groups[extra] = closure(d["name"] for d in deps) - base
    every = set().union(*groups.values())
    return {n: packages[n]["version"] for n in sorted(every)}, groups


def _license(meta) -> str | None:
    expr = (meta.get("License-Expression") or "").strip()
    if expr:
        return expr
    text = (meta.get("License") or "").strip()
    if text and "\n" not in text and len(text) <= 40:
        return text
    first = text.splitlines()[0].strip() if text else ""
    if first and len(first) <= 40 and "licen" in first.lower():     # a whole license text: its title line
        return first
    found = [CLASSIFIERS.get(c.rsplit(" :: ", 1)[-1], c.rsplit(" :: ", 1)[-1])
             for c in meta.get_all("Classifier") or [] if c.startswith("License :: OSI Approved :: ")]
    return " OR ".join(dict.fromkeys(found)) or None


def _url(meta, name: str) -> str:
    urls = {}
    for entry in meta.get_all("Project-URL") or []:
        label, _, url = entry.partition(",")
        urls[label.strip().lower()] = url.strip()
    for key in URL_KEYS:
        if urls.get(key):
            return urls[key]
    home = (meta.get("Home-page") or "").strip()
    return home or f"https://pypi.org/project/{name}/"


def entry(name: str) -> tuple[str, str]:
    """(license, project URL) for an installed package, else from KNOWN. LookupError when neither has it."""
    try:
        meta = md.metadata(name)
    except md.PackageNotFoundError:
        if name in KNOWN:
            return KNOWN[name]
        raise LookupError(f"{name} is not installed and not in KNOWN: run with `uv run --all-extras`, or add it "
                          "to KNOWN") from None
    lic = _license(meta) or (KNOWN.get(name, (None,))[0])
    if not lic:
        raise LookupError(f"{name} names no license in its metadata: add it to KNOWN")
    return lic, _url(meta, name)


def render() -> str:
    versions, groups = runtime_sets()
    out = ["# Third-party notices", "",
           "DocKitchen is licensed under Apache-2.0 (see LICENSE and NOTICE). It runs with the packages below, each "
           "under its own license. This file is made by `scripts/build_third_party_notices.py` from `uv.lock`; do not "
           "edit it by hand.", ""]
    titles = {"": "## Runtime dependencies"}
    for group, names in groups.items():
        out += [titles.get(group, f"## With the `{group}` extra"), ""]
        if group:
            out += [f"Installed only with `dockitchen[{group}]` (or `[all]`).", ""]
        out += ["| Package | Version | License | Project |", "| --- | --- | --- | --- |"]
        for name in sorted(names):
            lic, url = entry(name)
            out.append(f"| {name} | {versions[name]} | {lic.replace('|', '/')} | {url} |")
        out.append("")
    return "\n".join(out) + COPIED


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="exit 1 when THIRD_PARTY_NOTICES.md is out of date")
    args = ap.parse_args(argv)
    try:
        text = render()
    except LookupError as e:
        print(f"build_third_party_notices: {e}", file=sys.stderr)
        return 2
    if args.check:
        if not OUT.is_file() or OUT.read_text() != text:
            print(f"{OUT.name} is out of date: run `uv run --all-extras python scripts/build_third_party_notices.py`",
                  file=sys.stderr)
            return 1
        return 0
    OUT.write_text(text)
    print(f"wrote {OUT.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
