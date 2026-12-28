"""Pull and update packs (0.7, P13): what `dockitchen pack add`, `update`, `remove`, `use` and the app's Packs page do.

    preview_add(spec)        fetch and check a pack, change nothing: its files, what it adds, any warning
    preview_update(name)     the author's newest tag, and the diff from what is installed (None: up to date)
    updates()                each installed pack's newest tag, for the app's "Update available"
    add(preview, ...)        record exactly the previewed commit in packs.lock (one commit), after a person's yes
    request(action, ...)     an agent's ask: a pending request a person approves in the app; never installs
    use(doc, name)           move one document from its snapshot to the installed version (an explicit choice)

Every add and update installs the commit the person saw: the lock is written from the preview's commit, fetched again
with `expect`, so a tag that moved after the preview is refused. Updates follow the author's tags: a pack added at a
version tag (`v1.2.0`, `1.3`) is offered the newest version tag; one added at a branch is offered that branch's new
commit; one pinned to a commit is never offered anything.

Who says yes (`person`): the app's button (a command the app runs, `Requested-by: ... (app)`), a yes at a terminal's
prompt, or `--yes` in a person's own shell (on a terminal; with no terminal only with DOCKITCHEN_PACKS_CI=1, a CI
job someone set up). A command an MCP agent caused (`(mcp)`) is refused with what to do: ask
with `request_pack`, which a person approves in the app. The approval records the agent (`requested_by`) and the
person (`approved_by`).
"""
from __future__ import annotations

import datetime as dt
import difflib
import json
import os
import re
import secrets
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import PackError, fetch, lock, names

ACTIONS = ("add", "update", "remove")
REQUESTS = Path(".dockitchen") / "packs" / "requests"
REQUEST_ID = r"r[0-9]{8}-[0-9]{6}-[0-9a-f]{6}"
_REQUEST_RE = re.compile(rf"\A{REQUEST_ID}\Z")
_VERSION = re.compile(r"\Av?(\d{1,9})(?:\.(\d{1,9}))?(?:\.(\d{1,9}))?\Z")
_SHA = re.compile(r"\A[0-9a-f]{40}\Z")
_AGENT = re.compile(r"[^A-Za-z0-9 ._()/-]")
MAX_DIFF = 200_000          # characters of diff text shown

AGENT_ASKS = ("An agent cannot add, update or remove a pack: it can only ask. Use the request_pack tool; the request "
              "waits for a person's yes on the app's Packs page (Settings, Packs).")
NOT_A_PERSON = ("A pack changes only with a person's yes: read the preview, then answer the prompt on a terminal, or "
                "pass --yes.")
NOT_INDEXED = "not from an index: nobody reviewed this pack; read every file before you say yes"
NO_VERSION_TAG = ("the pack has no version tag: it is added at its default branch, and an update takes that branch's "
                  "newest commit")
CI_ENV = "DOCKITCHEN_PACKS_CI"      # =1: a CI job's --yes counts as its person's (a workflow someone wrote and runs)
NO_TERMINAL = (f"--yes counts as a person's yes only on a terminal, or in CI with {CI_ENV}=1. Without one, ask for "
               "the change instead: `dockitchen pack request ...` (or the request_pack tool) waits for a person's yes "
               "on the app's Packs page (Settings, Packs) or `dockitchen pack approve <id>` at a terminal.")


class NeedsPerson(PackError):
    """Nobody who may say yes is behind this command (an agent, or no terminal and no --yes)."""


# ---- where a pack comes from ---------------------------------------------------------------------------------------

def is_source(spec: str) -> bool:
    """Does `spec` name a repo (an https or ssh URL, file://, or a local folder's full path), not an index name?"""
    try:
        fetch.protocol(spec)
        return True
    except PackError:
        return False


def resolve(spec: str) -> tuple[str, str | None]:
    """(source, the index's name for it or None). A pack name (`seo`, or `<index>:seo` for one index's) is looked up
    in the indexes (P12's `dockitchen.packs.index.lookup`: private indexes first; a name more than one index lists
    must name its index): its entry's `repo`, or PackError for a withdrawn entry, with the entry's reason. Anything
    else must be a repo."""
    s = str(spec).strip()
    if is_source(s):
        return s, None
    idx, _, bare = s.rpartition(":")
    if names.NAME_RE.match(bare) and (not idx or names.NAME_RE.match(idx)):
        from . import index             # the indexes (P12): the private ones first, then the public one
        found = index.lookup(s)
        if found and found.get("status") == "withdrawn":
            raise PackError(f"{s!r} is withdrawn from the {found.get('index') or 'pack'} index"
                            + (f": {found['reason']}" if found.get("reason") else "")
                            + "; it is not added. Add it by its git URL only if you know why it was withdrawn")
        if found and found.get("repo"):
            return str(found["repo"]), s
        raise PackError(f"{s!r}: not in an index this DocKitchen can read; add the pack by its git URL "
                        "(https://... or git@host:owner/repo.git) or a local folder's full path")
    raise PackError(f"{s!r}: give a pack's git URL (https:// or ssh), a local folder's full path, or its index name")


# ---- where a team server may take a pack from (0.7, decision C) ------------------------------------------------------

ALLOW_URLS_ENV = "DOCKITCHEN_PACKS_ALLOW_URLS"     # the server config's `packs: allow_urls:` (a JSON list), for workers


def team_server() -> bool:
    """A team server or one of its workers (not laptop mode): packs come only from trusted indexes there."""
    return os.environ.get("DOCKITCHEN_SERVER") == "1" and os.environ.get("DOCKITCHEN_LAPTOP") != "1"


def _norm(url: str) -> str:
    u = str(url or "").strip().rstrip("/")
    u = re.sub(r"\.git\Z", "", u)
    m = re.match(r"\A([A-Za-z][A-Za-z0-9+.-]*://)([^/]*)(.*)\Z", u)
    return (m.group(1).lower() + m.group(2).lower() + m.group(3)) if m else u


def allow_urls() -> list[str]:
    try:
        v = json.loads(os.environ.get(ALLOW_URLS_ENV) or "[]")
    except ValueError:
        return []           # a broken value lets nothing extra through
    return [str(x) for x in v if isinstance(x, str)] if isinstance(v, list) else []


def _local(source: str) -> bool:
    """A repo on this computer (file:// or a folder's path), which only a private index may list."""
    try:
        return fetch.protocol(source)[0] == "file"
    except PackError:
        return False


def trusted_repos() -> set[str]:
    """The repos the trusted indexes list for packs (the public index and the `indexes:` list), withdrawn ones left
    out, plus the admin's `packs: allow_urls:`; normalized. A folder on this computer (file://) counts only from a
    private index, never from the public one."""
    from . import index
    out = {_norm(u) for u in allow_urls()}
    for src in index.sources():
        for e in index.load(src).entries:
            if e.get("kind") == "pack" and e.get("repo") and e.get("status") != "withdrawn":
                if src.public and _local(str(e["repo"])):
                    continue
                out.add(_norm(e["repo"]))
    return out


def require_trusted(source: str, listed: str | None = None) -> None:
    """On a team server, refuse a pack whose source no trusted index lists and the admin did not let through (0.7,
    decision C). `listed`: the index name it was found under (already a trusted index; a folder on this computer is
    looked at again, since only a private index may list one). A laptop only warns."""
    if not team_server():
        return
    local = _local(source)
    if listed is not None and not local:
        return
    if _norm(source) in trusted_repos():
        return
    raise PackError(f"{source}: on a team server a pack comes from a trusted index (the public index or the "
                    "workspace's indexes: list), or from a URL the admin lets through in the server config's "
                    "packs: allow_urls:. Ask the admin, or add it by its index name"
                    + ("; a folder on this computer comes only from a private index (the workspace's indexes: list), "
                       "never the public one" if local else ""))


def guess_name(source: str) -> str:
    """A first guess at a pack's name from its repo (`.../dockitchen-seo.git` -> `seo`); the pack file decides."""
    base = re.split(r"[/:\\]", str(source).rstrip("/"))[-1]
    base = re.sub(r"\.git\Z", "", base).lower()
    base = re.sub(r"\A(dockitchen-pack-|dockitchen-|pack-)", "", base)
    base = re.sub(r"[^a-z0-9-]+", "-", base).strip("-")
    base = re.sub(r"-{2,}", "-", base)
    if not base or not base[0].isalpha():
        base = f"pack-{base}".strip("-")
    base = base[:40].rstrip("-")
    return base if not names.problem(base) else "unnamed-pack"


def version_of(tag: str) -> tuple[int, int, int] | None:
    """(major, minor, patch) for a version tag (`v1.2.0`, `1.3`, `v2`), else None."""
    m = _VERSION.match(str(tag))
    return tuple(int(x or 0) for x in m.groups()) if m else None      # type: ignore[return-value]


def newest(tags) -> str | None:
    """The newest version tag of `tags` (None when none is a version)."""
    versions = [(version_of(t), t) for t in tags if version_of(t) is not None]
    return max(versions)[1] if versions else None


def remote_refs(source: str) -> dict[str, str]:
    """{`tags/<tag>` or `heads/<branch>` or `HEAD`: commit} at the source, read with `git ls-remote` under the same
    protocol rules as a fetch. PackError when it can't be read."""
    import subprocess
    proto, url = fetch.protocol(source)
    base = fetch.cache_root()
    base.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=base, prefix=".refs-"))
    try:
        p = subprocess.run(["git", "init", "--bare", "--quiet", str(tmp / "repo.git")], capture_output=True,
                           env=fetch._env(tmp), timeout=fetch.TIMEOUT)
        if p.returncode != 0:
            raise PackError(f"git init failed: {fetch._tail(p)}")
        try:
            p = fetch._git(tmp, proto, "ls-remote", "--", url)
        except subprocess.TimeoutExpired:
            raise PackError(f"git timed out listing {source}") from None
        if p.returncode != 0:
            raise PackError(f"can't list the tags of {source}: {fetch._tail(p)}")
    finally:
        fetch.rmtree(tmp)
    out: dict[str, str] = {}
    peeled: dict[str, str] = {}
    for line in p.stdout.decode("utf-8", "replace").splitlines():
        sha, _, ref = line.partition("\t")
        if not _SHA.match(sha):
            continue
        if ref == "HEAD":
            out["HEAD"] = sha
        elif ref.startswith("refs/tags/") and ref.endswith("^{}"):
            peeled[ref[len("refs/"):-3]] = sha
        elif ref.startswith(("refs/tags/", "refs/heads/")):
            out[ref[len("refs/"):]] = sha
    out.update(peeled)                  # an annotated tag: the commit it names
    return out


def tags_of(refs: dict[str, str]) -> list[str]:
    return [r[len("tags/"):] for r in refs if r.startswith("tags/")]


def default_ref(source: str) -> tuple[str, list[str]]:
    """(the ref to add: the author's newest version tag, else the default branch `HEAD`; warnings)."""
    refs = remote_refs(source)
    tag = newest(tags_of(refs))
    if tag:
        return tag, []
    return "HEAD", [NO_VERSION_TAG]


def follow(entry: lock.Entry, refs: dict[str, str]) -> tuple[str | None, str | None]:
    """(the ref an update would take, its commit) for an installed pack, by the author's tags: the newest version tag
    when it was added at one, the same branch (or HEAD) when it was added at a branch, nothing when pinned to a commit.
    (None, None) when there is nothing newer."""
    if _SHA.match(entry.tag or ""):
        return None, None
    if version_of(entry.tag) is not None:
        tag = newest(tags_of(refs))
        if tag is None or version_of(tag) <= version_of(entry.tag):     # type: ignore[operator]
            return None, None           # (a tag that moved under the pin is never taken: fetch refuses it)
        return tag, refs.get(f"tags/{tag}")
    key = "HEAD" if entry.tag == "HEAD" else f"heads/{entry.tag}"
    commit = refs.get(key) or refs.get(f"tags/{entry.tag}")
    if commit and commit != entry.commit:
        return entry.tag, commit
    return None, None


# ---- preview and diff ----------------------------------------------------------------------------------------------

@dataclass
class Preview:
    """What a person reads before saying yes."""
    action: str                     # add | update
    name: str
    source: str
    ref: str
    commit: str
    root: Path
    manifest: dict
    files: list[dict]               # [{path, size}]
    adds: list[str]                 # the names that appear in the pickers: seo:reviewers/seo-editor ...
    warnings: list[str] = field(default_factory=list)
    old: lock.Entry | None = None   # an update's installed entry
    added: list[str] = field(default_factory=list)       # an update's file changes
    removed: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    diff: str = ""

    def as_dict(self) -> dict:
        out = {"action": self.action, "name": self.name, "source": self.source, "ref": self.ref,
               "commit": self.commit, "summary": str(self.manifest.get("summary") or ""),
               "licence": str(self.manifest.get("licence") or ""),
               "maintainer": str(self.manifest.get("maintainer") or ""), "files": self.files, "adds": self.adds,
               "warnings": self.warnings}
        if self.action == "update":
            out.update({"from_ref": self.old.tag if self.old else "", "from_commit": self.old.commit if self.old else "",
                        "added": self.added, "removed": self.removed, "changed": self.changed, "diff": self.diff})
        return out


def tree(root: Path) -> dict[str, bytes]:
    """{relative path: bytes} of a fetched pack's files (the cache marker left out)."""
    root = Path(root)
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and p.name != fetch.MARKER}


def adds_of(name: str, files) -> list[str]:
    """The pack names its files add, as the pickers show them."""
    out = []
    for rel in sorted(files):
        parts = rel.split("/")
        if len(parts) == 3 and parts[0] == "personas" and parts[1] != "writers" and parts[2].endswith(".md"):
            out.append(f"{name}:{parts[1]}/{parts[2][:-3]}")
        elif len(parts) == 4 and parts[:2] == ["personas", "writers"] and parts[3] == "SKILL.md":
            out.append(f"{name}:writers/{parts[2]}")
        elif len(parts) == 3 and parts[0] == "templates" and parts[2] == "template.yaml" and parts[1] != "_shared":
            out.append(f"{name}:{parts[1]}")
    return out


def compare(old: dict[str, bytes], new: dict[str, bytes]) -> tuple[list[str], list[str], list[str], str]:
    """(added, removed, changed paths, a unified diff of every change), the diff cut at MAX_DIFF characters."""
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    changed = sorted(p for p in set(old) & set(new) if old[p] != new[p])
    chunks = []
    for p in sorted(added + removed + changed):
        a = old.get(p, b"").decode("utf-8", "replace").splitlines(True)
        b = new.get(p, b"").decode("utf-8", "replace").splitlines(True)
        chunks.append("".join(difflib.unified_diff(a, b, f"a/{p}" if p in old else "/dev/null",
                                                   f"b/{p}" if p in new else "/dev/null")))
    text = "".join(c if c.endswith("\n") else c + "\n" for c in chunks if c)
    if len(text) > MAX_DIFF:
        text = text[:MAX_DIFF] + "\n... (diff cut here; read the pack's repo for the rest)\n"
    return added, removed, changed, text


def _fetch_named(source: str, ref: str, name: str | None) -> fetch.Fetched:
    """Fetch and check the pack; without a name, the pack file's own name (a first guess from the URL, then the name
    the pack gives itself)."""
    want = name or guess_name(source)
    try:
        return fetch.fetch(source, ref, want)
    except fetch.NameMismatch as e:
        if name is not None or not isinstance(e.declared, str) or names.problem(e.declared):
            raise
        return fetch.fetch(source, ref, e.declared)


def _manifest(root: Path) -> dict:
    from . import manifest
    return manifest.parse((root / manifest.FILE).read_text(encoding="utf-8"))[0] or {}


def preview_add(spec: str, ref: str | None = None, name: str | None = None) -> Preview:
    """Fetch and check a pack for `pack add`; nothing in the workspace changes. PackError when it is refused, or when
    the workspace has a pack of that name already (update it instead)."""
    from . import installed
    if name is not None and (why := names.problem(name)):
        raise PackError(why)
    source, listed = resolve(spec)
    require_trusted(source, listed)         # a team server: trusted indexes and allow_urls only (0.7)
    warnings = []
    if ref is None:
        ref, warnings = default_ref(source)
    got = _fetch_named(source, ref, name)
    have = installed().get(got.name)
    if have is not None:
        raise PackError(f"this workspace has a pack named {got.name} already (from {have.source} at {have.tag}): "
                        f"`dockitchen pack update {got.name}` takes a newer one, `pack remove {got.name}` takes it out")
    if listed is None:
        warnings.append(NOT_INDEXED)
    files = tree(got.root)
    return Preview("add", got.name, source, got.ref, got.commit, got.root, _manifest(got.root),
                   [{"path": p, "size": len(b)} for p, b in files.items()], adds_of(got.name, files), warnings)


def preview_update(name: str, ref: str | None = None) -> Preview | None:
    """The newer version an update would take and its diff from what is installed; None when it is up to date.
    `ref`: a tag, branch or commit to move to instead of following the author's tags."""
    from . import installed, root
    old = installed().get(name)
    if old is None:
        raise PackError(f"no pack {name!r} in this workspace (`dockitchen pack list` shows them)")
    require_trusted(old.source)
    if ref is None:
        ref, _ = follow(old, remote_refs(old.source))
        if ref is None:
            return None
    got = fetch.fetch(old.source, ref, name)
    if got.commit == old.commit:
        return None
    before = root(name)
    old_files = tree(before) if before is not None else {}
    new_files = tree(got.root)
    added, removed, changed, diff = compare(old_files, new_files)
    warnings = [] if before is not None else [f"the installed {old.tag} could not be read, so every file shows as new"]
    return Preview("update", name, old.source, got.ref, got.commit, got.root, _manifest(got.root),
                   [{"path": p, "size": len(b)} for p, b in new_files.items()], adds_of(name, new_files), warnings,
                   old, added, removed, changed, diff)


def updates() -> list[dict]:
    """[{name, tag, commit, newest, newest_commit, update, error?}] for each installed pack (one ls-remote each)."""
    from . import installed
    out = []
    for name, e in installed().items():
        row = {"name": name, "tag": e.tag, "commit": e.commit, "newest": "", "newest_commit": "", "update": False}
        try:
            ref, commit = follow(e, remote_refs(e.source))
        except PackError as err:
            row["error"] = str(err)
        else:
            if ref:
                row.update(newest=ref, newest_commit=commit or "", update=True)
        out.append(row)
    return out


# ---- who says yes --------------------------------------------------------------------------------------------------

def requested_via() -> str:
    """"app", "mcp" or "" from the command's Requested-by (`Name <email> (app)`): who caused this command."""
    m = re.search(r"\((app|mcp)\)\s*\Z", os.environ.get("DOCKITCHEN_REQUESTED_BY", ""))
    return m.group(1) if m else ""


def requester() -> str:
    """`Name <email>` of the account a server command runs for ("" outside one)."""
    return re.sub(r"\s*\((app|mcp)\)\s*\Z", "", os.environ.get("DOCKITCHEN_REQUESTED_BY", "")).strip()


def agent_name() -> str:
    """The MCP client that asked (its own name for itself, `DOCKITCHEN_AGENT`), cleaned; "an agent" when unknown."""
    raw = _AGENT.sub("", os.environ.get("DOCKITCHEN_AGENT", ""))[:64].strip()
    return raw or "an agent"


def _git_person() -> str:
    import subprocess
    def get(key: str) -> str:
        try:
            p = subprocess.run(["git", "config", key], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return ""
        return p.stdout.strip() if p.returncode == 0 else ""
    name, email = get("user.name"), get("user.email")
    who = f"{name} <{email}>" if name and email else name or os.environ.get("USER", "") or os.environ.get("USERNAME", "")
    return re.sub(r"[\x00-\x1f\x7f]", "", who).strip()


def refuse_agent() -> None:
    """NeedsPerson at once for a command an MCP agent caused, or a server's job the app didn't start: checked before
    anything is fetched."""
    via = requested_via()
    if via == "mcp" or (via != "app" and (os.environ.get("DOCKITCHEN_SERVER") == "1"
                                          or os.environ.get("DOCKITCHEN_SERVER_JOB") == "1")):
        raise NeedsPerson(AGENT_ASKS)


def person(question: str, yes: bool) -> str:
    """The person who says yes to this change (`approved_by`); "" when they answered no at the prompt; NeedsPerson
    when nobody who may say yes is there. The app's button: its signed-in account. A terminal: a yes to `question`,
    or `--yes` in a person's own shell. Never an MCP agent's command, and never a server's job the app didn't
    start."""
    from dockitchen import live_gate
    via = requested_via()
    if via == "mcp":
        raise NeedsPerson(AGENT_ASKS)
    if via == "app":
        if not yes:
            raise NeedsPerson(NOT_A_PERSON)
        who = requester()
        if not who:
            raise NeedsPerson("the app's request names no account")
        return who
    if os.environ.get("DOCKITCHEN_SERVER") == "1" or os.environ.get("DOCKITCHEN_SERVER_JOB") == "1":
        raise NeedsPerson(AGENT_ASKS)
    if not yes:
        if not live_gate.can_prompt():
            raise NeedsPerson(NOT_A_PERSON)
        if not live_gate.ask(question):
            return ""
    elif not live_gate.can_prompt() and os.environ.get(CI_ENV) != "1":
        raise NeedsPerson(NO_TERMINAL)      # no terminal: an agent's shell or a script, not a person's yes
    who = _git_person()
    if not who:
        raise NeedsPerson("no name to record: set git config user.name, then try again")
    return who


# ---- install, update, remove ---------------------------------------------------------------------------------------

def add(p: Preview, *, approved_by: str, requested_by: str = "", root: str | Path | None = None) -> lock.Entry:
    """Record exactly the previewed commit in packs.lock (one commit). The tag must still name it (a tag that moved
    since the preview is refused: look again)."""
    if not str(approved_by).strip():
        raise PackError("a pack is added only with a person's yes: approved_by is empty")
    got = fetch.fetch(p.source, p.ref, p.name, expect=p.commit)
    e = lock.Entry(name=p.name, source=p.source, tag=p.ref, commit=got.commit, approved_by=approved_by.strip(),
                   approved_at=lock.now(), requested_by=requested_by.strip())
    lock.write_entry(e, root)
    return e


def used_by(name: str) -> list[str]:
    """The documents that used the pack: a snapshot of its personas, or of one of its templates."""
    from . import users
    from dockitchen.engine.config import docs_root
    found = set(users(name))
    try:
        base = docs_root()
    except Exception:  # noqa: BLE001 - no workspace: no documents
        return sorted(found)
    found |= {p.parents[3].name for p in base.glob(f"*/recipe/template/files/@{name}") if p.is_dir()}
    return sorted(found)


# ---- an agent's requests -------------------------------------------------------------------------------------------

def requests_dir(ws: str | Path | None = None) -> Path:
    if ws is None:
        from dockitchen.workspace import settings
        ws = settings().root
    return Path(ws) / REQUESTS


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def requests(ws: str | Path | None = None) -> list[dict]:
    """The pending requests, oldest first."""
    d = requests_dir(ws)
    out = []
    for f in sorted(d.glob("r*.json")) if d.is_dir() else []:
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("id") == f.stem and _REQUEST_RE.match(f.stem):
            out.append(rec)
    return sorted(out, key=lambda r: (str(r.get("asked_at")), r["id"]))


def get_request(rid: str, ws: str | Path | None = None) -> dict:
    if not _REQUEST_RE.match(str(rid)):
        raise PackError(f"{rid!r} is not a request id")
    for rec in requests(ws):
        if rec["id"] == rid:
            return rec
    raise PackError(f"no pending pack request {rid} (it was approved, declined or never made)")


def drop_request(rid: str, ws: str | Path | None = None) -> None:
    get_request(rid, ws)
    (requests_dir(ws) / f"{rid}.json").unlink(missing_ok=True)


def request(action: str, *, spec: str = "", ref: str | None = None, name: str | None = None,
            ws: str | Path | None = None) -> dict:
    """An agent asks for a pack change: it is checked now (add and update fetch and check the pack) and recorded as
    pending, for a person to approve in the app. Nothing is installed. A pending request for the same pack and action
    is replaced."""
    if action not in ACTIONS:
        raise PackError(f"action {action!r}: add, update or remove")
    from . import installed
    rec: dict = {"action": action}
    if action == "add":
        if (requested_via() == "mcp" and os.environ.get("DOCKITCHEN_SERVER") == "1" and is_source(spec)
                and fetch.protocol(spec)[0] == "file"):
            raise PackError("an agent asks for a pack by its https or ssh git URL (or its index name), never a "
                            "folder on the server")
        p = preview_add(spec, ref, name)
        rec.update(name=p.name, source=p.source, ref=p.ref, commit=p.commit, adds=p.adds, warnings=p.warnings)
    else:
        if not name or names.problem(name):
            raise PackError(f"{action}: name the installed pack")
        e = installed().get(name)
        if e is None:
            raise PackError(f"no pack {name!r} in this workspace")
        rec.update(name=name, source=e.source)
        if action == "update":
            p = preview_update(name, ref)
            if p is None:
                raise PackError(f"{name} is up to date at {e.tag}: nothing to ask for")
            rec.update(ref=p.ref, commit=p.commit, from_ref=e.tag, from_commit=e.commit)
        else:
            rec["used_by"] = used_by(name)
    rid = "r" + dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
    rec.update(id=rid, asked_at=_now(), agent=agent_name(), person=requester(),
               requested_by=f"{agent_name()} (for {requester()})" if requester() else agent_name())
    d = requests_dir(ws)
    d.mkdir(parents=True, exist_ok=True)
    ignore = d.parent / ".gitignore"
    if not ignore.is_file() or ignore.read_text(encoding="utf-8") != "*\n":
        ignore.write_text("*\n", encoding="utf-8")
    for old in requests(ws):
        if old.get("name") == rec["name"] and old.get("action") == action:
            (d / f"{old['id']}.json").unlink(missing_ok=True)
    tmp = d / f".{rid}.tmp"
    tmp.write_text(json.dumps(rec, indent=1), encoding="utf-8")
    os.replace(tmp, d / f"{rid}.json")
    return rec


def warnings_now(source: str, ref: str) -> list[str]:
    """The warnings a preview of `source` at `ref` shows, worked out now (never read from a stored request): no
    index lists the repo, or an index withdrew it; it is added at its default branch."""
    from . import index
    out = []
    listed = []
    try:
        for src in index.sources():
            listed += [e for e in index.load(src).entries if e.get("kind") == "pack" and _norm(e.get("repo")) ==
                       _norm(source)]
    except PackError:
        listed = []
    if not listed:
        out.append(NOT_INDEXED)
    elif all(e.get("status") == "withdrawn" for e in listed):
        e = listed[0]
        out.append(f"withdrawn from the {e.get('index') or 'pack'} index"
                   + (f": {e['reason']}" if e.get("reason") else ""))
    if ref == "HEAD":
        out.append(NO_VERSION_TAG)
    return out


def request_preview(rec: dict) -> Preview | None:
    """The preview of a pending add or update, pinned to the commit the agent's request named (None for a remove).
    Its warnings are worked out again now (`warnings_now`), never taken from the stored request."""
    if rec.get("action") in ("add", "update"):      # the rule as it is now, not when the agent asked
        require_trusted(rec["source"])
    if rec.get("action") == "add":
        got = fetch.fetch(rec["source"], rec["ref"], rec["name"], expect=rec["commit"])
        files = tree(got.root)
        return Preview("add", got.name, rec["source"], rec["ref"], got.commit, got.root, _manifest(got.root),
                       [{"path": p, "size": len(b)} for p, b in files.items()], adds_of(got.name, files),
                       warnings_now(rec["source"], rec["ref"]))
    if rec.get("action") == "update":
        from . import installed, root
        old = installed().get(rec["name"])
        if old is None:
            raise PackError(f"{rec['name']} is no longer in this workspace")
        got = fetch.fetch(old.source, rec["ref"], rec["name"], expect=rec["commit"])
        before = root(rec["name"])
        new_files = tree(got.root)
        added, removed, changed, diff = compare(tree(before) if before is not None else {}, new_files)
        warnings = [w for w in warnings_now(old.source, rec["ref"]) if w != NO_VERSION_TAG]
        if before is None:
            warnings.append(f"the installed {old.tag} could not be read, so every file shows as new")
        return Preview("update", rec["name"], old.source, rec["ref"], got.commit, got.root, _manifest(got.root),
                       [{"path": p, "size": len(b)} for p, b in new_files.items()], adds_of(rec["name"], new_files),
                       warnings, old, added, removed, changed, diff)
    return None


# ---- move a document to the installed version ----------------------------------------------------------------------

def snapshot_refs(doc: str, name: str) -> list[str]:
    """The pack persona refs a document holds a snapshot of (`seo:reviewers/seo-editor`, `seo:writers/plain`)."""
    from . import snapshot
    base = snapshot.base(doc) / name / "personas"
    refs = set()
    for f in base.rglob("*.md") if base.is_dir() else []:
        parts = f.relative_to(base).as_posix().split("/")
        if parts[0] == "writers" and len(parts) >= 3:
            refs.add(f"{name}:writers/{parts[1]}")
        elif len(parts) == 2:
            refs.add(f"{name}:{parts[0]}/{parts[1][:-3]}")
    return sorted(refs)


def doc_commit(doc: str, name: str) -> str:
    """The pack commit a document's snapshot was copied at (recipe/packs/<name>/locked.yaml), else what its recipe
    lock records ("" when neither does)."""
    import yaml
    from dockitchen.engine.config import doc_paths
    from . import snapshot
    if (snap := snapshot.locked(doc, name)) is not None:
        return snap["commit"]
    f = doc_paths(doc).recipe / "lock.yaml"
    try:
        data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return ""
    row = ((data.get("packs") or {}).get(name) or {}) if isinstance(data, dict) else {}
    return str(row.get("commit") or "") if isinstance(row, dict) else ""


def doc_diff(doc: str, name: str) -> tuple[list[str], list[str], list[str], str]:
    """What moving `doc` to the installed version would change in its pack persona snapshot."""
    from . import root, snapshot
    src = root(name)
    if src is None:
        raise PackError(f"pack {name} is not installed (or can't be fetched); `dockitchen pack list` shows the packs")
    base = snapshot.base(doc) / name / "personas"
    old = {f"personas/{k}": v for k, v in tree(base).items()} if base.is_dir() else {}
    new = {}
    for ref in snapshot_refs(doc, name):
        rest = names.split(ref)[1]
        for rel in snapshot._persona_files(src, rest):
            f = src / "personas" / rel
            if f.is_file():
                new[f"personas/{rel}"] = f.read_bytes()
    return compare(old, new)


def retake(doc: str, name: str) -> list[str]:
    """Drop the document's snapshot of the pack's personas and copy them again from the installed version; the files
    written."""
    from . import reading, snapshot
    refs = snapshot_refs(doc, name)
    d = snapshot.base(doc) / name
    if d.is_dir():
        shutil.rmtree(d)
    with reading(doc):
        return snapshot.take(doc, refs, installed_version=True)
