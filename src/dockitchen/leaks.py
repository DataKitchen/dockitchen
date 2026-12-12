"""dockitchen leaks: a gate any repo can run in CI. One regex (never printed) is looked for in the git-tracked text
files and file names and, with --history, in every commit's and annotated tag's author, tagger and message. A hit
prints only the matched text, never the line around it."""
import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

NO_WORDS = "no leak words: set $DOCKITCHEN_LEAK_WORDS or pass --words-file"
FIELDS = ("author", "author-email", "committer", "committer-email", "message")
TAG_FIELDS = ("tagger", "tagger-email", "message")


class LeaksError(Exception):
    """A usage or git problem: one sentence with the next step, exit 2."""


def _git(root: Path, *args: str) -> bytes:
    try:
        return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True).stdout
    except (subprocess.CalledProcessError, OSError) as e:
        raise LeaksError(f"git {args[0]} failed in {root}: check that it is a healthy git repository.") from e


def _match(text: str, words: re.Pattern, allow: list[re.Pattern]) -> str | None:
    """The matched text, after the allow patterns are cut out; None for no match."""
    for a in allow:
        text = a.sub("", text)
    m = words.search(text)
    return m.group(0)[:100] if m else None


def _scan_tree(root, words, allow, skip) -> tuple[list[tuple[str, str, int | None, str]], int, int]:
    """(hits as (path, text, line or None, matched text), binary files skipped, text files scanned)."""
    hits, binary, scanned = [], 0, 0
    for raw in _git(root, "ls-files", "-z").split(b"\0"):
        if not raw:
            continue
        rel = os.fsdecode(raw)
        f = root / rel
        m = _match(rel, words, allow)
        if m:
            hits.append((rel, f"{rel}: (file name) {m}", None, m))
        if rel in skip:
            continue
        if f.is_symlink():
            m = _match(os.readlink(f), words, allow)
            if m:
                hits.append((rel, f"{rel}: (link target) {m}", None, m))
            continue
        if not f.is_file():
            continue
        try:
            data = f.read_bytes()
        except OSError:
            continue
        if b"\0" in data:
            binary += 1
            continue
        scanned += 1
        for no, line in enumerate(data.decode("utf-8", "replace").split("\n"), 1):
            m = _match(line, words, allow)
            if m:
                hits.append((rel, f"{rel}:{no}: {m}", no, m))
    return hits, binary, scanned


def scan_tree(root: Path, words: re.Pattern, allow: list[re.Pattern], skip: set[str] = frozenset()) -> list[str]:
    """`<path>:<line>: <match>` per hit in the files git tracks, `<path>: (file name) <match>` for a path and
    `<path>: (link target) <match>` for a symlink (never followed). Files with a NUL byte are skipped; other
    non-UTF-8 text is scanned with replacement characters."""
    return [h[1] for h in _scan_tree(root, words, allow, skip)[0]]


def _records(raw: bytes) -> list[list[str]]:
    return [rec.strip("\n").split("\0") for rec in raw.decode("utf-8", "replace").split("\x1e") if rec.strip("\n")]


def scan_history(root: Path, words: re.Pattern, allow: list[re.Pattern]) -> list[str]:
    """`commit <sha7> <field>: <match>` per hit in a commit's author, committer or message on every ref, and
    `tag <name> <field>: <match>` for an annotated tag's tagger and message."""
    return [h for h, _, _ in _history_hits(root, words, allow)[0]]


def _history_hits(root: Path, words: re.Pattern, allow: list[re.Pattern]) -> tuple[list[tuple[str, str, str]], int]:
    """(hits as (text, where: `commit <sha7> <field>` or `tag <name> <field>`, matched text), commits scanned)."""
    out = []
    log = _records(_git(root, "log", "--all", "--format=%H%x00%an%x00%ae%x00%cn%x00%ce%x00%B%x1e"))
    for parts in log:
        if len(parts) < 6:
            continue
        for field, value in zip(FIELDS, parts[1:6]):
            for line in value.split("\n"):
                m = _match(line, words, allow)
                if m:
                    out.append((f"commit {parts[0][:7]} {field}: {m}", f"commit {parts[0][:7]} {field}", m))
    fmt = "%(objecttype)%00%(refname:short)%00%(taggername)%00%(taggeremail)%00%(contents)%x1e"
    for parts in _records(_git(root, "for-each-ref", "refs/tags", f"--format={fmt}")):
        if len(parts) < 5 or parts[0] != "tag":
            continue
        for field, value in zip(TAG_FIELDS, parts[2:5]):
            for line in value.split("\n"):
                m = _match(line, words, allow)
                if m:
                    out.append((f"tag {parts[1]} {field}: {m}", f"tag {parts[1]} {field}", m))
    return out, len(log)


def _lines(path: Path) -> list[tuple[int, str]]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise LeaksError(f"cannot read {path} as UTF-8 text ({type(e).__name__}): fix the file and run again.") from e
    return [(n, ln.strip()) for n, ln in enumerate(text.splitlines(), 1) if ln.strip() and not ln.strip().startswith("#")]


def _compile(src: str, where: str) -> re.Pattern:
    try:
        return re.compile(src, re.I)
    except re.error as e:
        raise LeaksError(f"{where} is not a valid regex: fix that line and run again.") from e


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen leaks", description="Look for leak words in a git repo's tracked files.")
    ap.add_argument("root", nargs="?", default=".", help="the git repo to scan (default: the current folder)")
    ap.add_argument("--history", action="store_true", help="also scan every commit and annotated tag")
    ap.add_argument("--words-file", help="a file with one regex per line (default: $DOCKITCHEN_LEAK_WORDS)")
    ap.add_argument("--allow-file", help="a file with one regex per line, cut out of a line before the match "
                                         "(default: <root>/.leaks-allow when it exists)")
    a = ap.parse_args(argv)
    root = Path(a.root)
    try:
        if a.words_file:
            lines = _lines(Path(a.words_file))
        else:
            lines = [(i, ln.strip()) for i, ln in enumerate(os.environ.get("DOCKITCHEN_LEAK_WORDS", "").split("\n"), 1)
                     if ln.strip() and not ln.strip().startswith("#")]
        if not lines:
            raise LeaksError(NO_WORDS)
        words = _compile("|".join(f"(?:{ln})" for _, ln in lines), "a words line")
        if words.search(""):
            raise LeaksError("the leak words match everything: make each line specific and run again.")
        allow_path = Path(a.allow_file) if a.allow_file else root / ".leaks-allow"
        allow = []
        if allow_path.is_file():
            for n, ln in _lines(allow_path):
                p = _compile(ln, f"allow pattern on line {n}")
                if p.search("") or p.fullmatch("\x01"):
                    raise LeaksError(f"allow pattern on line {n} matches everything; make it specific.")
                allow.append(p)
        _git(root, "rev-parse", "--git-dir")
        skip = set()
        try:
            skip.add(allow_path.resolve().relative_to(root.resolve()).as_posix())
        except ValueError:
            pass
        found, binary, scanned = _scan_tree(root, words, allow, skip)
        history, n_log = _history_hits(root, words, allow) if a.history else ([], 0)
        commits = [h for h, _, _ in history]
    except LeaksError as e:
        print(f"leaks: {e}" if str(e) != NO_WORDS else NO_WORDS, file=sys.stderr)
        return 2
    from dockitchen import jsonout
    jsonout.put(hits=[{"path": rel, "line": no, "word": m} for rel, _, no, m in found]
                + [{"path": where, "line": None, "word": m} for _, where, m in history])
    for _, h, _, _ in found:
        print(h)
    for h in commits:
        print(h)
    if binary:
        print(f"leaks: skipped {binary} binary files")
    n_files = len({h[0] for h in found})
    extra = ""
    if a.history:
        n_commits = len({h.split()[1] for h in commits if h.startswith("commit ")})
        n_tags = len({h.split()[1] for h in commits if h.startswith("tag ")})
        extra = f" (+ {n_commits} commits" + (f", {n_tags} tags" if n_tags else "") + ")"
    seen = f"scanned {scanned} files" + (f", {n_log} commits" if a.history else "")
    print(f"leaks: {len(found)} hits in {n_files} files{extra} ({seen})")
    return 1 if found or commits else 0
