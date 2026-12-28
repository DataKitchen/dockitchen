"""The index: where people find packs and plugins. One git repo of YAML entries, read as plain files, never checked out.

    dockitchen.index.yaml      index_version: 1, name: public
    entries/<name>.yaml        one entry: a pack (by its git repo) or a plugin (by its PyPI name); the schema is
                               index-entry.schema.json (published as docs/reference/schemas/index-entry.schema.json)

Which indexes are read (`sources`), in this order:

1. The public index, DataKitchen/dockitchen-index (PUBLIC_URL). `$DOCKITCHEN_PUBLIC_INDEX` replaces its URL (a mirror,
   or a local folder's full path), or turns it off with `off`. A server sets it from its config's `packs:
   public_index:` for itself and its workers (backends/env.py TUNING), never from its shell.
2. The `indexes:` list of the workspace file, then of the org pack: a team's private indexes. Each item is a git URL,
   or `{url: ..., name: ...}`:

       indexes:
         - https://git.example.com/team/dockitchen-index.git
         - {name: team, url: git@git.example.com:team/dockitchen-index.git}

Each index is fetched the way a pack is (packs/fetch.py: a throwaway bare repo, one ref at depth 1, only https, ssh or
file, no hooks, no checkout), but only `dockitchen.index.yaml` and `entries/*.yaml` are read, with size limits. What
was read is kept as JSON in `<cache>/indexes/`; a copy younger than TTL is used as it is, and when a fetch fails
(offline) the last copy is used and the result says how old it is. With no copy at all, a failed fetch is not tried
again for RETRY (so a missing index doesn't cost a fetch on every search); `refresh` always tries. An entry that
doesn't pass the schema is left out and named in the index's `problems`: the index's own CI should have refused it.

Updates need no index change: a pack entry names a repo, and `newest_tag` asks that repo for its newest release tag
(`v1.2.3` or `1.2.3`; pre-releases are skipped), cached for TTL too. `pack add <name>` (P13) finds the entry with
`lookup(name)`, takes that tag and pins its commit in packs.lock.

`search(words)` finds packs and plugins together across every index: each word must appear in the name, tags, summary,
maintainer or package; a name match ranks first. Withdrawn entries are left out unless asked for. Nothing here installs
anything or makes a model call.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import yaml

from . import PackError

INDEX_VERSION = 1
ROOT_FILE = "dockitchen.index.yaml"
ENTRIES = "entries"
PUBLIC_NAME = "public"
PUBLIC_URL = "https://github.com/DataKitchen/dockitchen-index.git"
PUBLIC_ENV = "DOCKITCHEN_PUBLIC_INDEX"
SHARE_COMMAND = "dockitchen pack share <pack> --list"          # what an empty index or search points people at
SHARE_URL = "https://datakitchen.github.io/dockitchen/how-to/share-a-pack/"
TTL = 24 * 3600                 # seconds a cached index or tag stays fresh
RETRY = 15 * 60                 # seconds before a failed fetch (no copy at all) or tag lookup is tried again
MAX_ENTRY = 16 * 1024           # bytes in one entry file
MAX_ENTRIES = 5000
SCHEMA = Path(__file__).with_name("index-entry.schema.json")
KINDS = ("pack", "plugin")
STATUSES = ("active", "unmaintained", "withdrawn")
_INDEX_NAME = re.compile(r"\A[a-z][a-z0-9-]{0,38}[a-z0-9]\Z")
_VERSION_TAG = re.compile(r"\Av?(\d+)(?:\.(\d+))?(?:\.(\d+))?\Z")
_ENTRY_PATH = re.compile(r"\Aentries/([a-z][a-z0-9-]{0,38}[a-z0-9])\.yaml\Z")


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    public: bool = False


@dataclass
class Index:
    """What one index holds: its name and version, its good entries, and a line per entry it left out."""
    name: str
    version: int
    entries: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@dataclass
class Loaded:
    """One index as `search` read it: `fetched_at` (epoch seconds) of the copy used, `stale` when that copy is older
    than TTL because the fetch failed, `error` the fetch's failure (with no copy at all: no entries)."""
    source: Source
    entries: list[dict]
    fetched_at: float | None = None
    commit: str = ""
    stale: bool = False
    error: str = ""
    problems: list[str] = field(default_factory=list)

    def record(self) -> dict:
        return {"name": self.source.name, "url": self.source.url, "public": self.source.public,
                "entries": len(self.entries), "fetched_at": _iso(self.fetched_at), "commit": self.commit,
                "stale": self.stale, "error": self.error, "problems": list(self.problems)}


def _iso(t: float | None) -> str | None:
    if t is None:
        return None
    import datetime as dt
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).replace(microsecond=0).isoformat()


# -- the entry format ---------------------------------------------------------------------------------------------

def schema() -> dict:
    return json.loads(SCHEMA.read_text(encoding="utf-8"))


_VALIDATOR = None


def entry_problems(data, filename: str | None = None) -> list[str]:
    """Every problem with one entry (already parsed): the schema, and the file name matching `name`."""
    global _VALIDATOR
    import jsonschema
    if _VALIDATOR is None:
        _VALIDATOR = jsonschema.Draft202012Validator(schema())
    where = filename or "entry"
    if not isinstance(data, dict):
        return [f"{where}: not a mapping"]
    out = []
    for e in sorted(_VALIDATOR.iter_errors(data), key=lambda e: list(map(str, e.absolute_path))):
        at = ".".join(map(str, e.absolute_path))
        msg = e.message if len(e.message) < 200 else e.message[:200] + "..."
        if e.validator == "not":
            msg = f"a {data.get('kind')} entry can't have that key ({_wrong_keys(data)})"
        elif e.validator == "unevaluatedProperties":
            msg = "unknown key(s): " + ", ".join(sorted(set(data) - set(schema()["properties"])))
        out.append(f"{where}: {at + ': ' if at else ''}{msg}")
    if filename is not None and isinstance(data.get("name"), str):
        stem = PurePosixPath(filename).name.removesuffix(".yaml")
        if stem != data["name"]:
            out.append(f"{where}: name is {data['name']!r}; the file must be entries/{data['name']}.yaml")
    from . import names
    if isinstance(data.get("name"), str) and (why := names.problem(data["name"])) and data.get("kind") == "pack":
        out.append(f"{where}: {why}")
    return out


def _wrong_keys(data: dict) -> str:
    plugin_only, pack_only = ("package", "source", "plugin_kinds", "api"), ("repo", "samples")
    wrong = plugin_only if data.get("kind") == "pack" else pack_only
    return ", ".join(k for k in wrong if k in data)


def parse_entry(text: str, filename: str | None = None) -> tuple[dict | None, list[str]]:
    where = filename or "entry"
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        return None, [f"{where}: YAML does not parse: {str(e).splitlines()[0]}"]
    return (data if isinstance(data, dict) else None), entry_problems(data, filename)


def parse_root(text: str) -> tuple[dict | None, list[str]]:
    """The index's own file: `index_version` (1; a newer one is refused with what to do) and an optional name."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        return None, [f"{ROOT_FILE}: YAML does not parse: {str(e).splitlines()[0]}"]
    if not isinstance(data, dict):
        return None, [f"{ROOT_FILE}: not a mapping"]
    v = data.get("index_version")
    if not isinstance(v, int) or isinstance(v, bool) or v < 1:
        return data, [f"{ROOT_FILE}: add index_version: {INDEX_VERSION}"]
    if v > INDEX_VERSION:
        return data, [f"{ROOT_FILE}: index_version {v} is newer than this DocKitchen reads ({INDEX_VERSION}); "
                      "upgrade DocKitchen"]
    name = data.get("name")
    if name is not None and (not isinstance(name, str) or not _INDEX_NAME.match(name)):
        return data, [f"{ROOT_FILE}: name {name!r}: lowercase letters, digits and dashes"]
    extra = sorted(set(data) - {"index_version", "name", "description"})
    if extra:
        return data, [f"{ROOT_FILE}: unknown key(s): {', '.join(map(str, extra))}"]
    return data, []


def read_files(files: dict[str, bytes], default_name: str) -> Index:
    """An Index from its files ({path: bytes}); PackError when the root file is missing or unreadable."""
    if ROOT_FILE not in files:
        raise PackError(f"not a DocKitchen index: no {ROOT_FILE}")
    root, problems = parse_root(files[ROOT_FILE].decode("utf-8", "replace"))
    if problems or root is None:
        raise PackError("; ".join(problems))
    idx = Index(name=str(root.get("name") or default_name), version=int(root["index_version"]))
    for path in sorted(files):
        if path == ROOT_FILE:
            continue
        if not _ENTRY_PATH.match(path):
            continue
        raw = files[path]
        if len(raw) > MAX_ENTRY:
            idx.problems.append(f"{path}: over {MAX_ENTRY // 1024} KB")
            continue
        data, bad = parse_entry(raw.decode("utf-8", "replace"), path)
        if bad or data is None:
            idx.problems += bad or [f"{path}: not a mapping"]
            continue
        idx.entries.append(data)
    return idx


def read_folder(folder: str | Path) -> Index:
    """An Index from a folder on disk (a clone of an index repo: what its CI checks)."""
    folder = Path(folder)
    files: dict[str, bytes] = {}
    f = folder / ROOT_FILE
    if f.is_file():
        files[ROOT_FILE] = f.read_bytes()
    d = folder / ENTRIES
    if d.is_dir():
        for p in sorted(d.iterdir()):
            if p.is_file() and not p.is_symlink() and not p.name.startswith("."):
                files[f"{ENTRIES}/{p.name}"] = p.read_bytes()
    idx = read_files(files, folder.name or "index")
    for p in sorted(d.iterdir()) if d.is_dir() else []:
        rel = f"{ENTRIES}/{p.name}"
        if p.name.startswith(".") or p.name == "README.md":
            continue
        if p.is_symlink() or not p.is_file() or not _ENTRY_PATH.match(rel):
            idx.problems.append(f"{rel}: an entry is a file entries/<name>.yaml (lowercase name, .yaml)")
    return idx


# -- which indexes ----------------------------------------------------------------------------------------------------

def _derived_name(url: str) -> str:
    last = re.split(r"[/:\\]", url.rstrip("/\\"))[-1].removesuffix(".git").lower()
    last = re.sub(r"[^a-z0-9-]+", "-", last).strip("-") or "index"
    if not last[0].isalpha():
        last = "i-" + last
    return last[:40].rstrip("-") or "index"


def _configured(value, src: str) -> list[Source]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise PackError(f"{src}: indexes must be a list of git URLs (or {{name, url}} mappings)")
    out = []
    for item in value:
        if isinstance(item, str):
            name, url = _derived_name(item), item
        elif isinstance(item, dict) and isinstance(item.get("url"), str):
            url = item["url"]
            name = item.get("name") or _derived_name(url)
        else:
            raise PackError(f"{src}: indexes: {item!r} is not a git URL or a {{name, url}} mapping")
        if not isinstance(name, str) or not _INDEX_NAME.match(name) or name == PUBLIC_NAME:
            raise PackError(f"{src}: indexes: name {name!r}: lowercase letters, digits and dashes, not 'public'")
        from . import fetch
        fetch.protocol(url)                                  # refuses http://, git://, a relative path...
        out.append(Source(name, url))
    return out


def public_source() -> Source | None:
    env = os.environ.get(PUBLIC_ENV, "").strip()
    if env.lower() in ("off", "none", "0", "false"):
        return None
    return Source(PUBLIC_NAME, env or PUBLIC_URL, public=True)


def sources() -> list[Source]:
    """The public index (unless turned off), then the workspace's `indexes:`, then the org pack's; one per URL."""
    from dockitchen.workspace import FILE, WorkspaceError, settings
    out: list[Source] = []
    pub = public_source()
    if pub is not None:
        out.append(pub)
    try:
        s = settings()
    except WorkspaceError:
        s = None
    if s is not None:
        out += _configured(s.extra.get("indexes"), FILE)
        if s.org is not None and s.org_root is not None:
            from dockitchen import orgpack
            try:
                pack = orgpack.read(s.org.name, s.org_root)
            except orgpack.OrgError:
                pack = None
            if pack is not None:
                out += _configured(pack.extra.get("indexes"), f"org pack {s.org.name}")
    seen, uniq = set(), []
    names_seen: dict[str, int] = {}
    for src in out:
        if src.url in seen:
            continue
        seen.add(src.url)
        n = names_seen.get(src.name, 0)
        names_seen[src.name] = n + 1
        uniq.append(src if n == 0 else Source(f"{src.name}-{n + 1}", src.url, src.public))
    return uniq


# -- fetching ------------------------------------------------------------------------------------------------------

def cache_root() -> Path:
    from dockitchen.orgpack import cache_base
    return cache_base() / "indexes"


def _cache_file(url: str) -> Path:
    return cache_root() / (hashlib.sha256(url.encode()).hexdigest()[:20] + ".json")


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
    os.replace(tmp, path)


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _git_tmp(base: Path) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=base, prefix=".fetch-"))
    subprocess.run(["git", "init", "--bare", "--quiet", str(tmp / "repo.git")], capture_output=True, timeout=60,
                   env=_env())
    return tmp


def _env() -> dict:
    from . import fetch
    return fetch._env(Path("."))


def fetch_files(url: str) -> tuple[dict[str, bytes], str]:
    """({path: bytes} of the index's root file and entries at its default branch's newest commit, the commit).
    PackError when it can't be fetched or holds too much."""
    from . import fetch
    proto, real = fetch.protocol(url)
    tmp = _git_tmp(cache_root())
    try:
        p = fetch._git(tmp, proto, "fetch", "--quiet", "--depth=1", f"--filter=blob:limit={MAX_ENTRY}", "--no-tags",
                       "--no-recurse-submodules", "--no-write-fetch-head", "--", real, "+HEAD:refs/dockitchen/index")
        if p.returncode != 0:
            raise PackError(f"can't fetch the index at {url}: {fetch._tail(p)}")
        p = fetch._git(tmp, proto, "rev-parse", "--verify", "--quiet", "refs/dockitchen/index^{commit}")
        commit = p.stdout.decode().strip()
        if p.returncode != 0 or not fetch._SHA.match(commit):
            raise PackError(f"the index at {url} has no commit")
        p = fetch._git(tmp, proto, "ls-tree", "-z", "--full-tree", commit, "--", ROOT_FILE, f"{ENTRIES}/")
        want = []
        for rec in p.stdout.decode("utf-8", "replace").split("\0"):
            if not rec:
                continue
            meta, path = rec.split("\t", 1)
            mode, kind, sha = meta.split()
            if mode == "100644" and kind == "blob" and (path == ROOT_FILE or _ENTRY_PATH.match(path)):
                want.append((path, sha))
        if len(want) > MAX_ENTRIES + 1:
            raise PackError(f"the index at {url} lists over {MAX_ENTRIES} entries")
        sizes = fetch._sizes(tmp, proto, [sha for _, sha in want])
        files = {}
        for path, sha in want:
            if sizes.get(sha) is None:
                files[path] = b"x" * (MAX_ENTRY + 1)              # too big: the filter left it out
                continue
            b = fetch._git(tmp, proto, "cat-file", "blob", sha)
            if b.returncode == 0:
                files[path] = b.stdout
        return files, commit
    except subprocess.TimeoutExpired:
        raise PackError(f"git timed out fetching the index at {url}") from None
    finally:
        fetch.rmtree(tmp)


def load(source: Source, refresh: bool = False, now: float | None = None) -> Loaded:
    """One index: its cached copy while fresh, else fetched again; on a failed fetch, the last copy (stale)."""
    now = time.time() if now is None else now
    cf = _cache_file(source.url)
    cached = _read_json(cf)
    if cached is not None and (cached.get("url") != source.url or not isinstance(cached.get("entries"), list)):
        cached = None
    if cached is not None and not refresh and now - float(cached.get("fetched_at") or 0) < TTL:
        return _from_cache(source, cached)
    failed = cf.with_suffix(".failed")
    gone = _read_json(failed) if cached is None and not refresh else None
    if gone is not None and gone.get("url") == source.url and now - float(gone.get("at") or 0) < RETRY:
        return Loaded(source, [], error=str(gone.get("error") or "can't be fetched"))
    try:
        files, commit = fetch_files(source.url)
        idx = read_files(files, source.name)
    except PackError as e:
        if cached is not None:
            out = _from_cache(source, cached)
            out.stale, out.error = True, str(e)
            return out
        try:
            _write_json(failed, {"url": source.url, "at": now, "error": str(e)})
        except OSError:
            pass
        return Loaded(source, [], error=str(e))
    data = {"url": source.url, "name": idx.name, "index_version": idx.version, "commit": commit, "fetched_at": now,
            "entries": idx.entries, "problems": idx.problems}
    try:
        _write_json(cf, data)
        failed.unlink(missing_ok=True)
    except OSError:
        pass
    return _from_cache(source, data)


def _from_cache(source: Source, data: dict) -> Loaded:
    entries = [dict(e, index=source.name) for e in data.get("entries") or [] if isinstance(e, dict)]
    return Loaded(source, entries, fetched_at=float(data.get("fetched_at") or 0) or None,
                  commit=str(data.get("commit") or ""), problems=list(data.get("problems") or []))


# -- the author's tags ----------------------------------------------------------------------------------------------

def version_key(tag: str) -> tuple[int, int, int] | None:
    m = _VERSION_TAG.match(tag)
    return None if not m else tuple(int(x or 0) for x in m.groups())     # type: ignore[return-value]


def remote_tags(repo: str) -> dict[str, str]:
    """{tag: commit} of a repo's tags (peeled: an annotated tag gives its commit). PackError when it can't be read."""
    from . import fetch
    proto, real = fetch.protocol(repo)
    tmp = _git_tmp(cache_root())
    try:
        p = fetch._git(tmp, proto, "ls-remote", "--tags", "--", real)
        if p.returncode != 0:
            raise PackError(f"can't read the tags of {repo}: {fetch._tail(p)}")
    except subprocess.TimeoutExpired:
        raise PackError(f"git timed out reading the tags of {repo}") from None
    finally:
        fetch.rmtree(tmp)
    out: dict[str, str] = {}
    peeled: dict[str, str] = {}
    for line in p.stdout.decode("utf-8", "replace").splitlines():
        parts = line.split("\t")
        if len(parts) != 2 or not parts[1].startswith("refs/tags/"):
            continue
        sha, ref = parts
        tag = ref[len("refs/tags/"):]
        if tag.endswith("^{}"):
            peeled[tag[:-3]] = sha
        else:
            out[tag] = sha
    out.update(peeled)
    return out


def newest(tags: dict[str, str]) -> tuple[str, str] | None:
    """(tag, commit) of the highest release tag (`v1.2.3`, `1.2`, ...), or None."""
    best = None
    for tag, sha in tags.items():
        k = version_key(tag)
        if k is not None and (best is None or k > best[0]):
            best = (k, tag, sha)
    return None if best is None else (best[1], best[2])


def newest_tag(repo: str, refresh: bool = False, now: float | None = None) -> dict | None:
    """{tag, commit, checked_at} of a pack repo's newest release tag, cached for TTL; None when it has none or can't
    be read (and nothing is cached). This is how an author's update reaches people with no index change."""
    now = time.time() if now is None else now
    f = cache_root() / "tags.json"
    data = _read_json(f) or {}
    hit = data.get(repo)
    fresh = TTL if isinstance(hit, dict) and not hit.get("failed") else RETRY
    if isinstance(hit, dict) and not refresh and now - float(hit.get("at") or 0) < fresh:
        return {"tag": hit.get("tag"), "commit": hit.get("commit"), "checked_at": _iso(hit.get("at"))} \
            if hit.get("tag") else None
    try:
        got = newest(remote_tags(repo))
    except PackError:
        if isinstance(hit, dict) and hit.get("tag"):
            return {"tag": hit["tag"], "commit": hit.get("commit"), "checked_at": _iso(hit.get("at"))}
        data = _read_json(f) or {}
        data[repo] = {"tag": None, "commit": None, "at": now, "failed": True}
        try:
            _write_json(f, data)
        except OSError:
            pass
        return None
    data = _read_json(f) or {}
    data[repo] = {"tag": got[0] if got else None, "commit": got[1] if got else None, "at": now}
    try:
        _write_json(f, data)
    except OSError:
        pass
    return None if got is None else {"tag": got[0], "commit": got[1], "checked_at": _iso(now)}


# -- search ---------------------------------------------------------------------------------------------------------

def _score(e: dict, words: list[str]) -> int:
    name = str(e.get("name", "")).lower()
    tags = [str(t).lower() for t in e.get("tags") or []]
    hay = " ".join([name, *tags, str(e.get("summary", "")), str(e.get("maintainer", "")), str(e.get("package", "")),
                    str(e.get("kind", "")), " ".join(e.get("plugin_kinds") or [])]).lower()
    total = 0
    for w in words:
        if w not in hay:
            return 0
        total += 10 if name == w else 5 if w in name else 4 if w in tags else 1
    return total or 1


def search(words: list[str] | str = (), kind: str | None = None, include_withdrawn: bool = False,
           refresh: bool = False, tags: bool = True, limit: int = 50) -> tuple[list[dict], list[Loaded]]:
    """(results, the indexes read). Each result is the entry plus `index` (where it was found), `latest` (a pack's
    newest tag, when `tags`) and `add` (the command that adds or installs it)."""
    if isinstance(words, str):
        words = words.split()
    ws = [w.lower() for w in words if w.strip()]
    if kind is not None and kind not in KINDS:
        raise PackError(f"kind {kind!r}: one of {', '.join(KINDS)}")
    loaded = [load(s, refresh=refresh) for s in sources()]
    hits = []
    for order, ld in enumerate(loaded):
        for e in ld.entries:
            if kind and e.get("kind") != kind:
                continue
            if e.get("status") == "withdrawn" and not include_withdrawn:
                continue
            s = _score(e, ws) if ws else 1
            if s:
                hits.append((-s, str(e.get("name")), order, e))
    hits.sort(key=lambda h: h[:3])
    out = []
    for _, _, _, e in hits[:limit]:
        r = dict(e)
        r.setdefault("status", "active")
        if e.get("kind") == "pack":
            r["latest"] = newest_tag(str(e["repo"]), refresh=refresh) if tags else None
            r["add"] = f"dockitchen pack add {e['name']}"
        else:
            r["latest"] = None
            r["add"] = f"pip install {e['package']}"
        out.append(r)
    return out, loaded


def public_empty(loaded: list[Loaded]) -> bool:
    """True when the public index was read (fresh, or an older copy) and lists no entries at all, as it does when it
    starts. An index that can't be read is not called empty."""
    return any(ld.source.public and not ld.entries and not (ld.error and not ld.stale) for ld in loaded)


def share_hint() -> dict:
    return {"command": SHARE_COMMAND, "url": SHARE_URL}


def find(name: str, refresh: bool = False) -> list[dict]:
    """Every index's entry named `name` (the public index's first), withdrawn ones included: what `pack add <name>`
    looks up."""
    return [dict(e) for s in sources() for e in load(s, refresh=refresh).entries if e.get("name") == name]


def lookup(name: str, refresh: bool = False) -> dict | None:
    """The pack entry `pack add <name>` (P13) adds, plus `index` (where it was found). `<index>:<name>` names the
    index. A bare name searches the private indexes first (the workspace's, then the org pack's) and the public one
    last; when more than one index lists a pack by that name, PackError asks for `<index>:<name>`, so a public entry
    can never stand in for a team's own pack (or the other way round) by its name alone. None when no index lists a
    pack by that name. A withdrawn entry is returned too, with `status: withdrawn` and `reason`, so the caller can
    refuse it and say why."""
    from . import PackError
    idx, _, bare = str(name).rpartition(":")
    srcs = sources()
    if idx:
        srcs = [s for s in srcs if s.name == idx]
        if not srcs:
            raise PackError(f"no index named {idx!r} (the indexes: {', '.join(s.name for s in sources()) or 'none'})")
    srcs = [s for s in srcs if not s.public] + [s for s in srcs if s.public]       # private first, public last
    found = [dict(e) for s in srcs for e in load(s, refresh=refresh).entries
             if e.get("name") == bare and e.get("kind") == "pack"]
    if len({e.get("index") for e in found}) > 1:
        where = ", ".join(f"{e.get('index')}:{bare}" for e in found)
        raise PackError(f"more than one index lists a pack named {bare!r}: name the one you mean ({where})")
    return found[0] if found else None
