"""Write requirements.txt from uv.lock, for dependency scanners (Snyk, Dependabot, OSV) that cannot read uv.lock.

Nobody installs from that file: DocKitchen installs with uv. It lists every runtime dependency, extras included,
pinned at its locked version, without DocKitchen itself, the dev group or hashes. Run it after any change to uv.lock:

    uv run python scripts/export_requirements.py           # rewrite requirements.txt
    uv run python scripts/export_requirements.py --check   # exit 1 when it is out of date

tests/test_requirements_txt.py fails when the file and uv.lock disagree.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "requirements.txt"
COMMAND = "uv run python scripts/export_requirements.py"
EXPORT = ["export", "--frozen", "--no-dev", "--all-extras", "--no-hashes", "--no-emit-project", "--no-header",
          "--no-annotate", "--format", "requirements-txt"]
HEADER = f"""\
# GENERATED from uv.lock for dependency scanners only (Snyk, Dependabot, OSV cannot read uv.lock).
# Do not install from it and do not edit it: install DocKitchen with uv (docs/how-to/install-on-your-laptop.md).
# Snyk resolves it with the Python version set in .snyk.
# After any change to uv.lock, regenerate it with: {COMMAND}
"""


def render() -> str:
    """The text requirements.txt should hold: HEADER, then uv's export of uv.lock."""
    uv = shutil.which("uv")
    if uv is None:
        raise SystemExit("uv is not on PATH: install it (https://docs.astral.sh/uv/) and run again")
    body = subprocess.run([uv, *EXPORT], cwd=ROOT, check=True, capture_output=True, text=True).stdout
    lines = [ln.rstrip() for ln in body.splitlines() if ln.strip() and not ln.startswith("#")]
    return HEADER + "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="exit 1 when requirements.txt is out of date")
    args = ap.parse_args(argv)
    text = render()
    if args.check:
        if not OUT.is_file() or OUT.read_text(encoding="utf-8") != text:
            print(f"requirements.txt is out of date with uv.lock: run {COMMAND}", file=sys.stderr)
            return 1
        return 0
    OUT.write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
