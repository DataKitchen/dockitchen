#!/usr/bin/env python3
"""The fixture writer's check: fails on em dashes and on the banned words SKILL.md lists (rule 3).

Usage: python3 check.py <file> [<file> ...]   Exit 1 if any line fails."""
import re
import sys

BANNED = ("delve", "leverage", "seamless", "robust")


def problems(text):
    out = []
    for i, line in enumerate(text.split("\n"), 1):
        if "—" in line:
            out.append(f"  L{i}: em dash")
        for w in BANNED:
            if re.search(rf"\b{w}\w*", line, re.I):
                out.append(f"  L{i}: banned word: {w}")
    return out


def main(paths):
    fails = []
    for p in paths:
        fails += problems(open(p, encoding="utf-8").read())
    if fails:
        print(f"FAIL ({len(fails)})\n" + "\n".join(fails))
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
