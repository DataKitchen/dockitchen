"""dockitchen leaks: a gate any repo can run in CI. One regex (never printed) is looked for in the git-tracked text
files and, with --history, in every commit's author, committer and message."""
import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

NO_WORDS = "no leak words: set $DOCKITCHEN_LEAK_WORDS or pass --words-file"
FIELDS = ("author", "author-email", "committer", "committer-email", "message")


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True).stdout


def _hit(line: str, words: re.Pattern, allow: list[re.Pattern]) -> bool:
    for a in allow:
        line = a.sub("", line)
    return bool(words.search(line))


def scan_tree(root: Path, words: re.Pattern, allow: list[re.Pattern]) -> list[str]:
    """`<path>:<line>: <text>` for each hit in the files git tracks. Binary files (a NUL, or not UTF-8) are skipped."""
    out = []
    for rel in _git(root, "ls-files", "-z").decode().split("\0"):
        f = root / rel
        if not rel or not f.is_file():
            continue
        try:
            data = f.read_bytes()
            text = data.decode("utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if b"\0" in data:
            continue
        for no, line in enumerate(text.splitlines(), 1):
            if _hit(line, words, allow):
                out.append(f"{rel}:{no}: {line.strip()[:100]}")
    return out


def scan_history(root: Path, words: re.Pattern, allow: list[re.Pattern]) -> list[str]:
    """`commit <sha7> <field>: <text>` for each hit in a commit's author, committer or message, on every ref."""
    raw = _git(root, "log", "--all", "--format=%H%x00%an%x00%ae%x00%cn%x00%ce%x00%B%x1e").decode("utf-8", "replace")
    out = []
    for rec in raw.split("\x1e"):
        parts = rec.strip("\n").split("\0", 5)
        if len(parts) < 6:
            continue
        sha, values = parts[0], parts[1:]
        for field, value in zip(FIELDS, values):
            for line in value.splitlines() or [value]:
                if _hit(line, words, allow):
                    out.append(f"commit {sha[:7]} {field}: {line.strip()[:100]}")
    return out


def _patterns(lines: list[str]) -> list[re.Pattern]:
    return [re.compile(ln, re.I) for ln in (x.strip() for x in lines) if ln and not ln.startswith("#")]


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen leaks", description="Look for leak words in a git repo's tracked files.")
    ap.add_argument("root", nargs="?", default=".", help="the git repo to scan (default: the current folder)")
    ap.add_argument("--history", action="store_true", help="also scan every commit's author, committer and message")
    ap.add_argument("--words-file", help="a file with one regex per line (default: $DOCKITCHEN_LEAK_WORDS)")
    ap.add_argument("--allow-file", help="a file with one regex per line, cut out of a line before the match "
                                         "(default: <root>/.leaks-allow when it exists)")
    a = ap.parse_args(argv)
    root = Path(a.root)
    try:
        if a.words_file:
            source = Path(a.words_file).read_text().splitlines()
        else:
            source = os.environ.get("DOCKITCHEN_LEAK_WORDS", "").split("\n")
        pats = [p.pattern for p in _patterns(source)]
        words = re.compile("|".join(pats), re.I) if pats else None
        allow_path = Path(a.allow_file) if a.allow_file else root / ".leaks-allow"
        allow = _patterns(allow_path.read_text().splitlines()) if allow_path.is_file() else []
    except OSError as e:
        print(f"leaks: cannot read {e.filename}: check the path and run again.", file=sys.stderr)
        return 2
    except re.error:
        print("leaks: a words or allow line is not a valid regex: fix that line and run again.", file=sys.stderr)
        return 2
    if words is None:
        print(NO_WORDS, file=sys.stderr)
        return 2
    try:
        _git(root, "rev-parse", "--git-dir")
    except (subprocess.CalledProcessError, OSError):
        print(f"leaks: {root} is not a git repository: pass the repo's folder as ROOT.", file=sys.stderr)
        return 2
    hits = scan_tree(root, words, allow)
    commits = scan_history(root, words, allow) if a.history else []
    for h in hits + commits:
        print(h)
    files = len({h.split(":", 1)[0] for h in hits})
    extra = f" (+ {len({h.split()[1] for h in commits})} commits)" if a.history else ""
    print(f"leaks: {len(hits)} hits in {files} files{extra}")
    return 1 if hits or commits else 0
