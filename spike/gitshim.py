"""THROWAWAY SPIKE: emulate the `git` command lines DocKitchen's laptop path runs, on Dulwich.

Not production code. `install()` patches subprocess.run so any argv whose program is `git` is answered here
instead of by a git binary; everything else runs for real. `CALLS` records every git argv seen, `MISSES` the
ones this shim does not cover (returned as rc 128 "unsupported"), so a test run doubles as an inventory.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import time
from pathlib import Path

from dulwich import porcelain
from dulwich.index import IndexEntry
from dulwich.objects import Commit
from dulwich.repo import NotGitRepository, Repo

CALLS: list[list[str]] = []
MISSES: list[list[str]] = []
_real_run = subprocess.run


class Fail(Exception):
    def __init__(self, rc: int, msg: str = ""):
        self.rc, self.msg = rc, msg


def _find(start: Path) -> Repo:
    try:
        return Repo.discover(str(start))
    except NotGitRepository:
        raise Fail(128, f"fatal: not a git repository (or any of the parent directories): .git") from None


def _rel(repo: Repo, cwd: Path, p: str) -> str:
    """A pathspec (relative to cwd, or absolute) as a repo-relative posix path ('' for the top)."""
    full = Path(p) if os.path.isabs(p) else cwd / p
    r = os.path.relpath(os.path.realpath(full), os.path.realpath(repo.path))
    return "" if r == "." else Path(r).as_posix()


def _match(path: str, specs: list[str]) -> bool:
    if not specs:
        return True
    return any(s == "" or path == s or path.startswith(s.rstrip("/") + "/") for s in specs)


def _resolve(repo: Repo, rev: str) -> bytes:
    rev = rev.removesuffix("^{commit}")
    if rev in ("@{u}", "@{upstream}") or rev.endswith("@{u}"):
        raise Fail(128, "fatal: no upstream configured")
    try:
        if rev.endswith("^") or "~" in rev:      # parent walking, minimal
            base, n = (rev[:-1], 1) if rev.endswith("^") else (rev.split("~")[0], int(rev.split("~")[1] or 1))
            sha = _resolve(repo, base)
            for _ in range(n):
                sha = repo[sha].parents[0]
            return sha
        obj = porcelain.parse_object(repo, rev)
        return obj.id
    except (KeyError, IndexError, ValueError):
        raise Fail(128, f"fatal: bad revision '{rev}'") from None


def _head(repo: Repo) -> bytes | None:
    try:
        return repo.head()
    except KeyError:
        return None


def _tree_files(repo: Repo, tree_id: bytes | None) -> dict[str, tuple[int, bytes]]:
    out = {}
    if tree_id is None:
        return out
    for e in repo.object_store.iter_tree_contents(tree_id):
        out[e.path.decode()] = (e.mode, e.sha)
    return out


def _changes(repo: Repo, sha: bytes) -> list[str]:
    c = repo[sha]
    old = repo[c.parents[0]].tree if c.parents else None
    a, b = _tree_files(repo, old), _tree_files(repo, c.tree)
    return sorted(p for p in a.keys() | b.keys() if a.get(p) != b.get(p))


def _status_entries(repo: Repo, untracked: str, specs: list[str]) -> list[tuple[str, str]]:
    """[(XY, path)] like `git status --porcelain` v1."""
    st = porcelain.status(repo, untracked_files="no" if untracked == "no" else "all")
    xy: dict[str, list[str]] = {}
    for kind, code in (("add", "A"), ("delete", "D"), ("modify", "M")):
        for p in st.staged[kind]:
            xy.setdefault(p.decode() if isinstance(p, bytes) else p, [" ", " "])[0] = code
    index = repo.open_index()
    for p in st.unstaged:
        p = p.decode() if isinstance(p, bytes) else p
        gone = not os.path.lexists(os.path.join(repo.path, p))
        xy.setdefault(p, [" ", " "])[1] = "D" if gone else "M"
    out = [("".join(v), k) for k, v in xy.items()]
    if untracked != "no":
        for p in st.untracked:
            p = p.decode() if isinstance(p, bytes) else p
            out.append(("??", p))
    return sorted((x, p) for x, p in out if _match(p, specs))


_FMT = {"H": lambda r, c: c.id.decode(), "h": lambda r, c: c.id.decode()[:7],
        "ct": lambda r, c: str(c.commit_time), "at": lambda r, c: str(c.author_time),
        "B": lambda r, c: c.message.decode(), "s": lambda r, c: c.message.decode().split("\n")[0],
        "an": lambda r, c: c.author.decode().rsplit(" <", 1)[0], "ae": lambda r, c: c.author.decode().rsplit(" <", 1)[1][:-1],
        "cn": lambda r, c: c.committer.decode().rsplit(" <", 1)[0], "ce": lambda r, c: c.committer.decode().rsplit(" <", 1)[1][:-1],
        "G?": lambda r, c: "N" if not c.gpgsig else "U", "x00": lambda r, c: "\0", "x1e": lambda r, c: "\x1e"}


def _fmt(fmt: str, repo: Repo, c: Commit) -> str:
    out, i = [], 0
    while i < len(fmt):
        if fmt[i] == "%":
            for k in sorted(_FMT, key=len, reverse=True):
                if fmt.startswith(k, i + 1):
                    out.append(_FMT[k](repo, c))
                    i += 1 + len(k)
                    break
            else:
                raise Fail(129, f"unsupported format at {fmt[i:]}")
        else:
            out.append(fmt[i])
            i += 1
    return "".join(out)


def _split(args: list[str]) -> tuple[list[str], list[str]]:
    if "--" in args:
        i = args.index("--")
        return args[:i], args[i + 1:]
    return args, []


def git(args: list[str], cwd: Path, stdin: str | None = None) -> tuple[int, str, str]:
    # global options
    while args and args[0] in ("-C", "--no-optional-locks", "-c"):
        if args[0] == "-C":
            cwd = (cwd / args[1]).resolve()
            args = args[2:]
        elif args[0] == "-c":
            args = args[2:]
        else:
            args = args[1:]
    cmd, rest = args[0], []
    for a in args[1:]:        # split combined short flags: -qm -> -q -m, -am -> -a -m
        if len(a) > 2 and a[0] == "-" and a[1] != "-" and a[1:].isalpha() and cmd in ("commit",):
            rest.extend("-" + ch for ch in a[1:])
        else:
            rest.append(a)
    opts, specs_raw = _split(rest)
    out = io.StringIO()

    if cmd == "--version":
        return 0, "git version 2.48.0 (dulwich shim)\n", ""
    if cmd == "init":
        branch = opts[opts.index("-b") + 1] if "-b" in opts else "main"
        if "--bare" in opts:
            target = Path([o for o in opts if not o.startswith("-") and o != branch][-1])
            target.mkdir(parents=True, exist_ok=True)
            r = Repo.init_bare(str(target))
            r.refs.set_symbolic_ref(b"HEAD", b"refs/heads/" + branch.encode())
            return 0, "", ""
        r = porcelain.init(str(cwd))
        r.refs.set_symbolic_ref(b"HEAD", b"refs/heads/" + branch.encode())
        cfg = r.get_config()
        cfg.set(b"core", b"autocrlf", b"false")
        cfg.set(b"core", b"filemode", b"false" if os.name == "nt" else b"true")
        cfg.set(b"core", b"symlinks", b"false" if os.name == "nt" else b"true")
        cfg.write_to_path()
        return 0, "", ""
    if cmd == "var":
        from dulwich.repo import get_user_identity
        from dulwich.config import StackedConfig
        ident = get_user_identity(StackedConfig.default()).decode()
        return 0, f"{ident} {int(time.time())} +0000\n", ""
    if cmd == "check-ref-format":
        name = opts[-1]
        ok = name and name != "HEAD" and ".." not in name and not name.endswith(".lock") and " " not in name
        return (0, name + "\n", "") if ok else (1, "", "fatal: bad name")

    repo = _find(cwd)
    top = Path(repo.path)
    specs = [_rel(repo, cwd, s) for s in specs_raw]

    if cmd == "rev-parse":
        lines, rc = [], 0
        it = iter(opts)
        for a in it:
            if a == "--show-toplevel":
                lines.append(str(top))
            elif a in ("--absolute-git-dir", "--git-dir"):
                lines.append(str(top / ".git"))
            elif a == "--git-common-dir":
                lines.append(".git" if cwd == top else str(top / ".git"))
            elif a == "--is-inside-work-tree":
                lines.append("true")
            elif a == "--show-prefix":
                r = _rel(repo, cwd, ".")
                lines.append(r + "/" if r else "")
            elif a == "--git-path":
                lines.append(str(top / ".git" / next(it)))
            elif a in ("-q", "--verify"):
                continue
            elif a == "--short":
                lines.append(_resolve(repo, next(it)).decode()[:7])
            elif a == "--abbrev-ref":
                ref = next(it)
                lines.append(repo.refs.follow(b"HEAD")[0][-1].decode().removeprefix("refs/heads/"))
            else:
                try:
                    lines.append(_resolve(repo, a).decode())
                except Fail:
                    return 1 if "-q" in opts else 128, "", f"fatal: ambiguous argument '{a}'"
        return rc, "".join(x + "\n" for x in lines), ""
    if cmd == "symbolic-ref":
        chain = repo.refs.follow(b"HEAD")[0]
        if len(chain) < 2:
            return 1, "", ""
        name = chain[-1].decode()
        return 0, (name.removeprefix("refs/heads/") if "--short" in opts else name) + "\n", ""
    if cmd == "branch" and "--show-current" in opts:
        chain = repo.refs.follow(b"HEAD")[0]
        return 0, (chain[-1].decode().removeprefix("refs/heads/") + "\n") if len(chain) > 1 else "", ""
    if cmd == "remote":
        if opts and opts[0] == "get-url":
            return 2, "", "error: No such remote 'origin'"
        return 0, "", ""
    if cmd == "config":
        key = [o for o in opts if not o.startswith("-")]
        if len(key) == 1:
            sec, _, name = key[0].rpartition(".")
            parts = sec.split(".", 1)
            try:
                v = repo.get_config_stack().get(tuple(x.encode() for x in parts), name.encode())
                return 0, v.decode() + "\n", ""
            except KeyError:
                return 1, "", ""
        if len(key) == 2:
            sec, _, name = key[0].rpartition(".")
            cfg = repo.get_config()
            cfg.set(tuple(x.encode() for x in sec.split(".", 1)), name.encode(), key[1].encode())
            cfg.write_to_path()
            return 0, "", ""
        return 1, "", ""
    if cmd == "add":
        paths = specs or [str(top)]
        index = repo.open_index()
        tracked = {p.decode() for p in index}
        if "-A" in opts or "--all" in opts:   # dulwich add() does not stage deletions: remove gone tracked files
            gone = [p for p in tracked if _match(p, [_rel(repo, top, x) for x in paths]) and not os.path.lexists(top / p)]
            for p in gone:
                del index[p.encode()]
            index.write()
        porcelain.add(repo, [str(top / _rel(repo, top, p)) if _rel(repo, top, p) else str(top) for p in paths])
        return 0, "", ""
    if cmd == "commit":
        msg = opts[opts.index("-m") + 1]
        if specs:          # `git commit -- paths`: only these paths, whatever else is staged
            return _commit_only(repo, specs, msg)
        porcelain.commit(repo, message=msg.encode(), all="-a" in opts)
        return 0, "", ""
    if cmd == "status":
        unt = "all"
        for o in opts:
            if o.startswith("--untracked-files="):
                unt = o.split("=", 1)[1]
        ents = _status_entries(repo, unt, specs)
        prefix = _rel(repo, cwd, ".")
        if "-z" in opts:
            return 0, "".join(f"{x} {p}\0" for x, p in ents), ""
        return 0, "".join(f"{x} {p}\n" for x, p in ents), ""
    if cmd == "log":
        fmt, n, name_only, all_ = "%H", None, False, False
        revs = []
        for o in opts:
            if o.startswith("--format=") or o.startswith("--pretty=format:"):
                fmt = o.split("=", 1)[1].removeprefix("format:")
            elif o == "--name-only":
                name_only = True
            elif o.startswith("-") and o[1:].isdigit():
                n = int(o[1:])
            elif o == "--all":
                all_ = True
            elif not o.startswith("-"):
                revs.append(o)
        heads = [repo.refs[r] for r in repo.refs.allkeys() if r.startswith(b"refs/")] if all_ else \
            [_resolve(repo, revs[0]) if revs else _head(repo)]
        heads = [h for h in heads if h]
        if not heads:
            return 128, "", "fatal: your current branch does not have any commits yet"
        walker = repo.get_walker(include=heads, paths=[s.encode() for s in specs if s] or None, max_entries=n)
        for e in walker:
            c = e.commit
            out.write(_fmt(fmt, repo, c) + "\n")
            if name_only:
                files = [p for p in _changes(repo, c.id) if _match(p, specs)]
                out.write("\n" + "".join(f + "\n" for f in files))
        return 0, out.getvalue(), ""
    if cmd == "ls-files":
        index = repo.open_index()
        z = "-z" in opts
        sep = "\0" if z else "\n"
        if "--others" in opts:
            st = porcelain.status(repo, untracked_files="all")
            files = sorted(p.decode() if isinstance(p, bytes) else p for p in st.untracked)
            files = [f for f in files if _match(f, specs)]
            return 0, "".join(f + sep for f in files), ""
        files = sorted(p.decode() for p in index)
        files = [f for f in files if _match(f, specs)]
        if "--error-unmatch" in opts and not files:
            return 1, "", f"error: pathspec '{specs_raw[0]}' did not match any file(s) known to git"
        if "-s" in opts:
            lines = []
            for f in files:
                e = index[f.encode()]
                lines.append(f"{e.mode:06o} {e.sha.decode()} 0\t{f}")
            return 0, "".join(x + sep for x in lines), ""
        return 0, "".join(f + sep for f in files), ""
    if cmd == "check-ignore":
        hits = list(porcelain.check_ignore(repo, [str(top / s) for s in specs]))
        return (0 if hits else 1), "".join(h + "\n" for h in hits) if "-q" not in opts else "", ""
    if cmd == "diff":
        quiet = "--quiet" in opts
        cached = "--cached" in opts or "--staged" in opts
        revs = [o for o in opts if not o.startswith("-")]
        if any("..." in r or "@{u}" in r for r in revs):
            raise Fail(128, "fatal: no upstream configured")
        if len(revs) == 2:
            a, b = _tree_files(repo, repo[_resolve(repo, revs[0])].tree), _tree_files(repo, repo[_resolve(repo, revs[1])].tree)
            names = sorted(p for p in a.keys() | b.keys() if a.get(p) != b.get(p) and _match(p, specs))
        else:
            ents = _status_entries(repo, "no", specs)
            if cached:
                names = [p for x, p in ents if x[0] != " "]
            else:        # `diff HEAD`: staged or unstaged vs HEAD; plain `diff`: unstaged only
                names = [p for x, p in ents if (x[1] != " " or (revs and x[0] != " "))]
        if quiet:
            return (1 if names else 0), "", ""
        if "--name-only" in opts:
            sep = "\0" if "-z" in opts else "\n"
            return 0, "".join(n + sep for n in names), ""
        buf = io.BytesIO()
        porcelain.diff(repo, revs[0] if revs else None, revs[1] if len(revs) > 1 else None, staged=cached,
                       paths=[s.encode() for s in specs] or None, outstream=buf)
        return 0, buf.getvalue().decode("utf-8", "replace"), ""
    if cmd == "diff-tree":
        sha = _resolve(repo, [o for o in opts if not o.startswith("-")][0])
        return 0, "".join(p + "\n" for p in _changes(repo, sha)), ""
    if cmd == "checkout":
        revs = [o for o in opts if not o.startswith("-")]
        if specs:
            for s in specs:
                porcelain.reset_file(repo, s, target=(revs[0] if revs else "HEAD").encode())
            return 0, "", ""
        raise Fail(128, "unsupported: branch checkout")
    if cmd == "reset":
        revs = [o for o in opts if not o.startswith("-")]
        target = revs[0] if revs else "HEAD"
        if specs:          # unstage: index entries back to target's
            tree = _tree_files(repo, repo[_resolve(repo, target)].tree) if _head(repo) else {}
            index = repo.open_index()
            for p in list(index):
                ps = p.decode()
                if _match(ps, specs) and ps not in tree:
                    del index[p]
            for ps, (mode, sha) in tree.items():
                if _match(ps, specs):
                    st = os.lstat(top / ps) if os.path.lexists(top / ps) else None
                    index[ps.encode()] = IndexEntry(ctime=(0, 0), mtime=(0, 0), dev=0, ino=0, mode=mode, uid=0, gid=0,
                                                    size=0, sha=sha)
            index.write()
            return 0, "", ""
        mode = "hard" if "--hard" in opts else "soft" if "--soft" in opts else "mixed"
        porcelain.reset(repo, mode, target)
        return 0, "", ""
    if cmd == "rev-list":
        rng = [o for o in opts if not o.startswith("-")][0]
        if "@{u}" in rng:
            raise Fail(128, "fatal: no upstream configured")
        if ".." in rng:
            a, b = rng.split("..")
            ex = [_resolve(repo, a)]
            inc = [_resolve(repo, b)]
        else:
            ex, inc = [], [_resolve(repo, rng)]
        shas = [e.commit.id.decode() for e in repo.get_walker(include=inc, exclude=ex)]
        return 0, (f"{len(shas)}\n" if "--count" in opts else "".join(s + "\n" for s in shas)), ""
    if cmd == "merge-base" and "--is-ancestor" in opts:
        a, b = [o for o in opts if not o.startswith("-")]
        return (0 if porcelain.is_ancestor(repo, _resolve(repo, a), _resolve(repo, b)) else 1), "", ""
    if cmd == "cat-file" and "-e" in opts:
        rev, _, path = [o for o in opts if not o.startswith("-")][0].partition(":")
        files = _tree_files(repo, repo[_resolve(repo, rev)].tree)
        return (0 if (not path or path in files) else 128), "", ""
    if cmd == "ls-tree":
        rev = [o for o in opts if not o.startswith("-")][0]
        files = _tree_files(repo, repo[_resolve(repo, rev)].tree)
        hits = sorted({f.split("/")[0] if not any(_match(f, [s]) for s in specs) else f
                       for f in files if _match(f, specs)})
        return 0, "".join(h + "\n" for h in hits), ""
    if cmd == "rm" and "--cached" in opts:
        porcelain.rm(repo, [str(top / s) for s in specs], cached=True)
        return 0, "", ""
    if cmd == "update-index" and "--force-remove" in opts:
        index = repo.open_index()
        for s in specs:
            index.pop(s.encode(), None) if hasattr(index, "pop") else index.__delitem__(s.encode())
        index.write()
        return 0, "", ""
    raise Fail(128, f"unsupported in dulwich shim: git {' '.join(args)}")


def _commit_only(repo: Repo, specs: list[str], msg: str) -> tuple[int, str, str]:
    """`git commit -m msg -- <paths>`: a tree of HEAD plus the index's entries under paths only; the index keeps
    other staged entries staged. Dulwich's commit() always takes the whole index, so this is done by hand."""
    from dulwich.index import commit_tree
    head = _head(repo)
    base = _tree_files(repo, repo[head].tree) if head else {}
    index = repo.open_index()
    blobs = {p: (m, s) for p, (m, s) in base.items() if not _match(p, specs)}
    for p in index:
        ps = p.decode()
        if _match(ps, specs):
            e = index[p]
            blobs[ps] = (e.mode, e.sha)
    if head and blobs == base:
        return 1, "", "nothing to commit"
    tree = commit_tree(repo.object_store, [(p.encode(), s, m) for p, (m, s) in sorted(blobs.items())])
    cfg = repo.get_config_stack()
    from dulwich.repo import get_user_identity
    ident = get_user_identity(cfg)
    now = int(time.time())
    c = Commit()
    c.tree, c.parents = tree, ([head] if head else [])
    c.author = c.committer = ident
    c.author_time = c.commit_time = now
    tz = -time.timezone if not time.localtime().tm_isdst else -time.altzone
    c.author_timezone = c.commit_timezone = tz
    c.message = msg.encode() if msg.endswith("\n") else (msg + "\n").encode()
    repo.object_store.add_object(c)
    repo.refs[b"HEAD"] = c.id          # follows the symref to refs/heads/<branch>
    return 0, "", ""


def _fake_run(argv, *a, **kw):
    if isinstance(argv, (list, tuple)) and argv and os.path.basename(str(argv[0])) in ("git", "git.exe"):
        args = [str(x) for x in argv[1:]]
        CALLS.append(args)
        cwd = Path(kw.get("cwd") or os.getcwd()).resolve()
        inp = kw.get("input")
        try:
            rc, out, err = git(args, cwd, inp)
        except Fail as f:
            rc, out, err = f.rc, "", f.msg
            if "unsupported" in f.msg:
                MISSES.append(args)
        except Exception as e:  # noqa: BLE001
            rc, out, err = 128, "", f"shim crash: {type(e).__name__}: {e}"
            MISSES.append(["CRASH", *args, repr(e)])
        text = kw.get("text") or kw.get("encoding") or kw.get("universal_newlines")
        res = subprocess.CompletedProcess(list(argv), rc, out if text else out.encode(), err if text else err.encode())
        if kw.get("check") and rc != 0:
            raise subprocess.CalledProcessError(rc, argv, res.stdout, res.stderr)
        return res
    return _real_run(argv, *a, **kw)


def install() -> None:
    subprocess.run = _fake_run


if __name__ == "__main__":       # `python gitshim.py <git args>` for poking at it
    rc, o, e = git(sys.argv[1:], Path.cwd())
    sys.stdout.write(o)
    sys.stderr.write(e)
    sys.exit(rc)
