"""dockitchen leaks: a gate any repo can run in CI. One regex (never printed) is looked for in the git-tracked text
files and file names and, with --history, in every commit's and annotated tag's author, tagger and message. A hit
prints only the matched text, never the line around it.

`--path <folder>` scans every file under a folder instead (no git needed; `.git` is skipped), with the BUILTIN
patterns on top of the words: an email address, an internal host name or private address, and the shapes of common
keys. A pack runs it before it is saved or shared (packs/make.py). With --path the words are optional: with none set,
only the built-in patterns run."""
import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

NO_WORDS = "no leak words: set $DOCKITCHEN_LEAK_WORDS or pass --words-file"
FIELDS = ("author", "author-email", "committer", "committer-email", "message")
TAG_FIELDS = ("tagger", "tagger-email", "message")


# The built-in patterns of --path: (what it is, regex). A key's hit shows only its first characters, never the key.
_EXAMPLE = r"(?:[a-z0-9-]+\.)*(?:example\.(?:com|org|net)|localhost)\b"
_EMAIL_DOMAIN = r"@(?!" + _EXAMPLE + r")[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"
_EMAIL = re.compile(r"\b(?!git@)[A-Za-z0-9._%+-]+" + _EMAIL_DOMAIN)
_HOST = re.compile(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:internal|corp|intranet|lan|local|home\.arpa)\b", re.I)


class _Email:
    """`_EMAIL.search` in linear time. A plain search tries every start in a long run of name characters and
    scans the run each time (quadratic: a 40 KB minified line took seconds). The local part of a match ends at the
    first `@` after its start, and the part after the `@` does not depend on the start, so each `@` is checked once
    and only the first good one looks back for its leftmost start. Same matches as `_EMAIL.search`."""
    pattern = _EMAIL.pattern
    _domain = re.compile(_EMAIL_DOMAIN)
    _start = re.compile(r"\b(?!git@)[A-Za-z0-9._%+-]")
    _not_local = re.compile(r"[^A-Za-z0-9._%+@-]")

    def search(self, text: str) -> re.Match | None:
        run = 0                                     # where the run of local-part characters before this @ starts
        at = text.find("@")
        while at != -1:
            gaps = list(self._not_local.finditer(text, run, at))
            if gaps:
                run = gaps[-1].end()
            if run < at and self._domain.match(text, at):
                s = self._start.search(text, run, at + 1)
                if s and s.start() < at:
                    return _EMAIL.match(text, s.start())
            run = at + 1
            at = text.find("@", run)
        return None


class _Host:
    """`_HOST.search` in linear time. A match lies inside one dotted chain of labels and ends at one of the
    endings (`.internal`, `.corp` ...), so only a chain with an ending is searched, and only up to its last
    ending. Same matches as `_HOST.search`."""
    pattern = _HOST.pattern
    _chain = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*", re.I)
    _end = re.compile(r"\.(?:internal|corp|intranet|lan|local|home\.arpa)\b", re.I)

    def search(self, text: str) -> re.Match | None:
        for c in self._chain.finditer(text):
            ends = list(self._end.finditer(text, c.start(), min(c.end() + 1, len(text))))
            if ends:
                m = _HOST.search(text, c.start(), min(ends[-1].end() + 1, len(text)))
                if m:
                    return m
        return None


BUILTIN = (
    ("email", _Email()),
    ("internal host", _Host()),
    ("private address", re.compile(r"\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])"
                                   r"(?:\.\d{1,3}){2}|127(?:\.\d{1,3}){3}|169\.254(?:\.\d{1,3}){2})\b")),
    # IPv6 unique-local (fc00::/7) and link-local (fe80::/10) addresses
    ("private address", re.compile(r"(?<![0-9A-Za-z:])(?:f[cd][0-9a-f]{2}|fe[89ab][0-9a-f]):(?:[0-9a-f]{0,4}:){1,6}"
                                   r"[0-9a-f]{0,4}(?![0-9A-Za-z:])", re.I)),
    ("key", re.compile(r"(?:\bsk-[A-Za-z0-9_-]{20,}|\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}"
                       r"|\bAKIA[0-9A-Z]{16}\b|\bxox[abprs]-[A-Za-z0-9-]{10,}|\bAIza[0-9A-Za-z_-]{35}"
                       r"|\bglpat-[A-Za-z0-9_-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
                       r"|\b[rs]k_live_[A-Za-z0-9]{10,}"                                    # Stripe live keys
                       r"|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"     # a JWT
                       r"|https://hooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9/_-]{8,})")),
)
WORDS_FILE = ".leaks-words"      # a workspace's own leak words, one regex per line, beside .leaks-allow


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


def _builtin(text: str, allow: list[re.Pattern]) -> str | None:
    """The first built-in pattern's hit in `text` as it is shown: `email: a@b.co`, `key: sk-ab…`."""
    for a in allow:
        text = a.sub("", text)
    for what, rx in BUILTIN:
        m = rx.search(text)
        if m:
            got = m.group(0)
            return f"{what}: {got[:6]}…" if what == "key" else f"{what}: {got[:100]}"
    return None


def scan_path(folder: Path, words: re.Pattern | None, allow: list[re.Pattern],
              builtin: bool = True) -> tuple[list[tuple[str, str, int | None, str]], int, int]:
    """(hits as (path, text, line or None, matched text), binary files skipped, text files scanned) for every file
    under `folder` (`.git` skipped, symlinks never followed): the words, and with `builtin` the BUILTIN patterns."""
    hits, binary, scanned = [], 0, 0

    def look(text: str) -> str | None:
        m = _match(text, words, allow) if words is not None else None
        return m or (_builtin(text, allow) if builtin else None)

    for f in sorted(folder.rglob("*")):
        rel = f.relative_to(folder).as_posix()
        if rel == ".git" or rel.startswith(".git/"):
            continue
        m = look(rel)
        if m:
            hits.append((rel, f"{rel}: (file name) {m}", None, m))
        if f.is_symlink():
            m = look(os.readlink(f))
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
            m = look(line)
            if m:
                hits.append((rel, f"{rel}:{no}: {m}", no, m))
    return hits, binary, scanned


def words_from(words_file: str | None = None, workspace: Path | None = None) -> re.Pattern | None:
    """The leak words as one regex: `words_file`'s lines, else $DOCKITCHEN_LEAK_WORDS' plus, with `workspace`, its
    `.leaks-words` file's (so the app and a team server's workers use the workspace's words); None when there are
    none. LeaksError for an unreadable file, a bad regex or words that match everything."""
    if words_file:
        lines = _lines(Path(words_file))
    else:
        lines = [(i, ln.strip()) for i, ln in enumerate(os.environ.get("DOCKITCHEN_LEAK_WORDS", "").split("\n"), 1)
                 if ln.strip() and not ln.strip().startswith("#")]
        if workspace is not None and (Path(workspace) / WORDS_FILE).is_file():
            lines += _lines(Path(workspace) / WORDS_FILE)
    if not lines:
        return None
    words = _compile("|".join(f"(?:{ln})" for _, ln in lines), "a words line")
    if words.search(""):
        raise LeaksError("the leak words match everything: make each line specific and run again.")
    return words


def allow_from(path: Path) -> list[re.Pattern]:
    """The allow patterns of a `.leaks-allow` file ([] when it doesn't exist)."""
    allow = []
    if path.is_file():
        for n, ln in _lines(path):
            p = _compile(ln, f"allow pattern on line {n}")
            if p.search("") or p.fullmatch("\x01"):
                raise LeaksError(f"allow pattern on line {n} matches everything; make it specific.")
            allow.append(p)
    return allow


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
    ap.add_argument("root", nargs="?", default=None, help="the git repo to scan (default: the current folder)")
    ap.add_argument("--path", help="scan every file under this folder instead (no git needed), with the built-in "
                                   "patterns for emails, internal hosts and keys; the words are then optional")
    ap.add_argument("--history", action="store_true", help="also scan every commit and annotated tag")
    ap.add_argument("--words-file", help="a file with one regex per line (default: $DOCKITCHEN_LEAK_WORDS)")
    ap.add_argument("--allow-file", help="a file with one regex per line, cut out of a line before the match "
                                         "(default: <root>/.leaks-allow when it exists)")
    a = ap.parse_args(argv)
    if a.path is not None and (a.root is not None or a.history):
        print("leaks: --path scans a folder: leave out the repo and --history", file=sys.stderr)
        return 2
    root = Path(a.path if a.path is not None else a.root or ".")
    history, n_log = [], 0
    try:
        words = words_from(a.words_file)
        if words is None and a.path is None:
            raise LeaksError(NO_WORDS)
        allow_path = Path(a.allow_file) if a.allow_file else root / ".leaks-allow"
        allow = allow_from(allow_path)
        skip = set()
        try:
            skip.add(allow_path.resolve().relative_to(root.resolve()).as_posix())
        except ValueError:
            pass
        if a.path is not None:
            if not root.is_dir():
                raise LeaksError(f"{root} is not a folder: give the folder to scan.")
            found, binary, scanned = scan_path(root, words, allow)
            found = [h for h in found if h[0] not in skip]
        else:
            _git(root, "rev-parse", "--git-dir")
            found, binary, scanned = _scan_tree(root, words, allow, skip)
            history, n_log = _history_hits(root, words, allow) if a.history else ([], 0)
        commits = [h for h, _, _ in history]
    except LeaksError as e:
        print(f"leaks: {e}" if str(e) != NO_WORDS else NO_WORDS, file=sys.stderr)
        return 2
    from dockitchen import jsonout
    jsonout.put(hits=[{"path": rel, "line": no, "word": m} for rel, _, no, m in found]
                + [{"path": where, "line": None, "word": m} for _, where, m in history])
    if a.path is not None and words is None:
        jsonout.warn("no leak words set: only the built-in patterns (emails, internal hosts, keys) ran")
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
