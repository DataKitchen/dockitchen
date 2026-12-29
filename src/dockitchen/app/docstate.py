"""A document's state (Step 2.5, Design call 7): one function, so the Documents status, the top bar's status and action
and the panel the canvas opens on always agree.

`state(doc)` reads, in memory, `flow_canvas.light(doc)` (the parts of the canvas a state reads), `heads.yaml`, `published.json`, `recipe/lock.yaml` and the
live jobs, and writes nothing. Precedence and copy (the mockup's):

    key        word                         tone  guide
    running    by job tool (WORDS)          run   Running now. Progress is in Jobs.
    review_waiting   Waiting for <name>     wait  Waiting for <name>'s review[, due <date>]. ... (0.7, human_review.py)
    published  Published                    ok    Published. Change a paragraph and rebuild to update the page.
    review_changes   Changes asked for by <name>  wait  Next: make the changes, then ask for a review again.
    review_needed    Human review needed    wait  Next: ask for a review. <destination> needs a person's yes ...
    review_accepted  Accepted by <name>     ok    Accepted. Anyone who can publish can publish it now.
    changed    Changed since publish        wait  Publish again to update the page.
    picks      Waiting for your picks       wait  Next: pick review points, then rebuild.
                                                  (on a named version: Next: check the picks on the <Label> version...)
    brief      Brief only                   idle  Next: write the first draft. One model call.
    versions   <n> versions                 idle  <Label> is the picked version.
    draft      Draft ready                  ok    Next: run a review.

`picks`: `main` is a document-scope review with a finished run and no apply-review names it in `from_review`.
`changed`: the text `main` shows (for a version's publish: the version's step) is not the text the newest publish
carried (the same rendered-text hash a publish request pins). A document saved with a newer dockitchen (`lock.yaml` `saved_with`) is read-only:
no action, and the guide says to upgrade. A document that does not read is `broken` ("Can't read", `problem` says
why); `state` never raises.

0.2.2: a state (and the canvas's data.json, `canvas_json`) is kept until any file it may read changes: see the cache
section below. A list page passes `running_jobs()` once and holds one `memo.scope()` for all its documents.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
import threading
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

from dockitchen import __version__
from dockitchen.jobs import LIVE as LIVE_JOBS
from dockitchen.engine import memo

WORDS = {"draft": "Drafting", "review": "Review running", "publish": "Publishing", "rebuild": "Rebuilding",
         "apply_points": "Rebuilding", "image.make": "Making an image",
         "make_image": "Making an image"}
RUNNING_WORD = "Running"
GUIDE = {
    "running": "Running now. Progress is in Jobs.",
    "published": "Published. Change a paragraph and rebuild to update the page.",
    "changed": "Publish again to update the page.",
    "picks": "Next: pick review points, then rebuild.",
    "picks_version": "Next: check the picks on the {label} version, then rebuild.",
    "brief": "Next: write the first draft. One model call.",
    "versions": "{label} is the picked version.",
    "versions_none": "Next: pick a version.",
    "draft": "Next: run a review.",
    # a human review before publishing (0.7): the same words as the canvas's box before Publish
    "review_waiting": "Waiting for {by}'s review{due}. It is not published live until they accept it.",
    "review_changes": "Next: make the changes {by} asked for, then ask for a review again.",
    "review_needed": "Next: ask for a review. {to} needs a person's yes before it goes live.",
    "review_accepted": "Accepted. Anyone who can publish can publish it now.",
}
REBUILD_IDLE = "Edit the text, comment or switch a point first"
READ_ONLY = "Saved with dockitchen {version}. Upgrade to edit."
_RUN_NAME = re.compile(r"\d+-([a-z0-9]{1,16})-(\d{12})")
_SAVED_WITH = re.compile(r"dockitchen (\d+(?:\.\d+)*)")


@dataclass
class Action:
    key: str            # what the page runs: draft, rebuild
    label: str
    enabled: bool
    primary: bool
    title: str = ""     # the tooltip (why it is disabled)


@dataclass
class DocState:
    doc: str
    title: str
    template: str | None
    key: str
    word: str
    tone: str
    guide: str
    action: Action | None
    last_step: dict | None          # {id, label}
    words: int | None
    published: dict | None          # {target, label, url, at, path, links: [{target, label, url}]}
    changed_by: str | None
    changed_at: str | None
    saved_with: str | None
    read_only: bool
    versions: list[dict] = field(default_factory=list)     # {name, label, step, picked}
    open_on: dict = field(default_factory=lambda: {"step": None, "panel": "diagram"})
    job: dict | None = None
    problem: str | None = None
    image_maker: dict | None = None     # {name, max_calls}: the plugin the Make image button runs; None hides the button
    matching_calls: int = 0             # paid attribution (0.6.2): 1 when on, the most an apply or revise adds after it
    review: dict | None = None          # the human review state (0.7, human_review.state), on a team server


def _matching_calls() -> int:
    from dockitchen import attribution
    return 1 if attribution.enabled() else 0


def as_json(s: DocState) -> dict:
    return asdict(s)


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


class _Unreadable(Exception):
    """A file of the document does not read: one line naming it."""


def _version(text: str) -> tuple[int, ...] | None:
    m = _SAVED_WITH.fullmatch(str(text).strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def newer_than_this(saved_with: str | None) -> bool:
    """Was the document saved by a newer dockitchen than this one? (`writer-phase1` and other old marks: no.)"""
    saved = _version(saved_with or "")
    mine = _version(f"dockitchen {re.match(r'[0-9.]*', __version__).group(0).rstrip('.')}")
    return saved is not None and mine is not None and saved > mine


def _load_yaml(p: Path, name: str):
    if not p.is_file():
        return None
    try:
        return memo.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise _Unreadable(f"{name} does not parse: {' '.join(str(e).split())[:200]}") from None


def _load_json(p: Path, name: str):
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise _Unreadable(f"{name} does not parse: {' '.join(str(e).split())[:200]}") from None


def _live_jobs(live_jobs: list[dict] | None) -> list[dict]:
    return live_jobs if live_jobs is not None else running_jobs()


def running_jobs() -> list[dict]:
    """The workspace's running jobs (a page that lists many documents reads them once and passes them to `state`)."""
    from dockitchen import jobs
    from dockitchen.workspace import settings
    return [j for j in jobs.list_jobs(settings().root) if j.get("status") in jobs.LIVE]


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).astimezone().isoformat(timespec="minutes")


def _last_change(root: Path) -> tuple[str | None, str | None]:
    """(who, when) of the newest run of any step; the brief's time when nothing has run."""
    best: tuple[float, str | None] | None = None
    for run in (root / "build").glob("*/runs/*"):
        if not run.is_dir():
            continue
        m = _RUN_NAME.fullmatch(run.name)
        if m:
            when = dt.datetime.strptime(m.group(2), "%y%m%d%H%M%S").replace(tzinfo=dt.timezone.utc).timestamp()
            who = m.group(1)
        else:
            when, who = run.stat().st_mtime, None
        if best is None or when > best[0]:
            best = (when, who)
    if best is None:
        seed = root / "recipe" / "seed.md"
        return None, _iso(seed.stat().st_mtime) if seed.is_file() else None
    return best[1], _iso(best[0])


def _published(recs) -> tuple[str, dict] | None:
    """The newest published.json entry that is not marked unpublished (unpublish.py): (key, record)."""
    if not isinstance(recs, dict):
        return None
    from dockitchen.unpublish import live
    rows = [(str(k), v) for k, v in live(recs).items() if isinstance(v, dict)]
    return max(rows, key=lambda kv: str(kv[1].get("at", ""))) if rows else None


def _links(recs) -> list[dict]:
    """URL display (0.5.2): each live destination's page address (unpublish.is_page_url), [{target, label, url}]."""
    from dockitchen.library import publish_label
    from dockitchen.unpublish import live_links
    return [{**r, "label": publish_label(r["target"])} for r in live_links(recs)]


def _text_hash(doc: str, step: str) -> str | None:
    """The sha of the text `step`'s latest run shows (what a publish of it would carry); None without one."""
    from dockitchen.engine import store
    d = store.latest_document(doc, step)
    return store.sha(d.render()) if d is not None else None


def _picked_head(hs: dict, main: str) -> str | None:
    """The picked version: the head marked `picked: true`, else the one whose step or trail holds `main`."""
    for name, h in hs.items():
        if (h or {}).get("picked") is True:
            return str(name)
    for name, h in hs.items():
        h = h or {}
        if str(h.get("step")) == main or main in [str(x) for x in h.get("trail") or []]:
            return str(name)
    return None


def _label(hs: dict, name: str | None) -> str | None:
    return str((hs.get(name) or {}).get("label") or name) if name else None


def _broken(doc: str, problem: str) -> DocState:
    return DocState(doc=doc, title=doc, template=None, key="broken", word="Can't read", tone="wait",
                    guide=f"Can't read this document: {problem}", action=None, last_step=None, words=None,
                    published=None, changed_by=None, changed_at=None, saved_with=None, read_only=True,
                    problem=problem)


def state(doc: str, live_jobs: list[dict] | None = None, step: str | None = None) -> DocState:
    """The document's state (`step`: the step a step link names, which the canvas opens on). Never raises: a
    document that does not read is `broken`. Kept per document until any file it may read changes (`_signature`)."""
    try:
        with memo.scope():
            jobs = _live_jobs(live_jobs)
            job = next((j for j in jobs if j.get("doc") == doc and j.get("status") in LIVE_JOBS), None)
            return _cached("state", doc, job, step, lambda: _state(doc, jobs, step), copy.deepcopy)
    except _Unreadable as e:
        return _broken(doc, str(e))
    except Exception as e:  # noqa: BLE001 - one broken document must not break a page
        return _broken(doc, f"{type(e).__name__}: {' '.join(str(e).split())[:200]}")


def list_keys(doc: str) -> dict:
    """What the Documents listing sorts and filters on, without building the state (0.7.1): {changed_at, template,
    published (a live publish: bool), broken}, each the same as `state(doc)`'s (`published` is `state(...).published is
    not None`), and a broken document's as `_broken`'s. Never raises; kept like a state. The listing builds the full
    state only for the rows on its page, and checks those rows' keys against their states (app/api/documents.py)."""
    try:
        with memo.scope():
            return _cached("keys", doc, None, None, lambda: _keys(doc), dict)
    except Exception:  # noqa: BLE001 - as `state`: a document that does not read is a broken row
        return dict(BROKEN_KEYS)


def unpublish_choices(doc: str) -> list[dict]:
    """`unpublish.choices(doc)`, what a Documents row's Unpublish offers, kept like a state (0.7.2): it reads the
    document's published.json and template snapshot and the workspace's destinations, all in the signature. It was
    most of a warm whole listing's time (every published row read every destination file again). Never raises: a
    row that cannot say offers no Unpublish."""
    from dockitchen import unpublish
    try:
        with memo.scope():
            return _cached("unpublish", doc, None, None, lambda: unpublish.choices(doc), copy.deepcopy)
    except Exception:  # noqa: BLE001 - the listing still lists
        return []


BROKEN_KEYS = {"changed_at": None, "template": None, "published": False, "broken": True}


def _keys(doc: str) -> dict:
    """`list_keys` uncached: the reads `_state` makes before its canvas build (the same checks, so a document `_state`
    calls unreadable is broken here too), the template snapshot, published.json and the newest run's time."""
    from dockitchen.engine import heads
    from dockitchen.engine.config import doc_paths, state_file_for
    root = doc_paths(doc).root
    if not (root / "recipe" / "seed.md").is_file():
        raise _Unreadable("it has no recipe/seed.md")
    for p, name in ((state_file_for(root), state_file_for(root).name), (heads.path(root), "heads.yaml")):
        data = _load_yaml(p, name)
        if data is not None and not isinstance(data, dict):
            raise _Unreadable(f"{name} is not a mapping")
    _load_yaml(root / "recipe" / "lock.yaml", "recipe/lock.yaml")
    recs = _load_json(root / "published.json", "published.json")
    try:
        from dockitchen.engine import templates_lib as tl
        snap = tl.read_snapshot(doc)
        template = snap.name if snap is not None and snap.name else None
    except Exception:  # noqa: BLE001 - as `_state`: a broken snapshot leaves the template out
        template = None
    return {"changed_at": _last_change(root)[1], "template": template, "published": _published(recs) is not None,
            "broken": False}


# ---------- the cache: a document's state, until a file it may read changes ----------
#
# A slot is (what: a state, its list keys or a canvas; document folder, step, the document's running job); its
# signature is every entry under the document's folder and under the workspace folders a state reads (templates,
# personas, destinations, actions), the workspace and user config files, the user and the DOCKITCHEN_/WRITER_
# environment: each entry's (path, size, mtime_ns, ctime_ns, inode), so a write, a rename over it, or a `touch` back
# to an old mtime all change it. A state is not kept while any entry is younger than RACY_NS: two writes in one clock
# tick with the same size are then caught too.
#
# The quick check (0.7.1): signing a document walks its folders (about 20 folder listings and 60 stats each), which
# was most of a warm Documents listing. While the app's watcher runs (`watching`), a kept value also remembers the
# workspace's token: the change stamp every `dockitchen` command replaces when it ends (changestamp.py: every write
# to a document is one, from the app, a job's worker, the MCP or a terminal) and the watcher's generation, which it
# moves (`changed`) before it sends any event (a hand edit, a `git pull`: what the open page refetches on). While the
# token is the one the value was checked under, and for at most TRUST_S seconds, the value is served without signing
# anything; else the full signature decides, as before. With no watcher running (the CLI, the tests that call this
# directly) every call signs, as before.

RACY_NS = 2_000_000_000
CACHE_SLOTS = 1024
TRUST_S = 60.0
_cache: OrderedDict[tuple, list] = OrderedDict()        # slot -> [signature, value, token, checked (monotonic)]
_cache_lock = threading.Lock()
_cache_stats = {"hit": 0, "quick": 0}
_generation = 0
_watchers = 0


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def changed() -> None:
    """Something in the workspace changed (the watcher saw it): every kept value is signed again before it is served."""
    global _generation
    with _cache_lock:
        _generation += 1


def watching(on: bool) -> None:
    """A watcher thread started (True) or stopped (False): the quick check is on while at least one runs."""
    global _watchers, _generation
    with _cache_lock:
        _watchers = max(0, _watchers + (1 if on else -1))
        _generation += 1


def _token() -> tuple | None:
    """The workspace's token (once per scope), or None when no watcher runs (then every value is signed)."""
    if not _watchers:
        return None

    def read() -> tuple | None:
        from dockitchen import changestamp
        from dockitchen.workspace import settings
        with _cache_lock:
            gen = _generation
        stamp = changestamp.signature(settings().root)
        if stamp is None:       # no stamp (its folder gone): commands leave no mark, so every value is signed
            return None
        return (gen, str(settings().root), stamp)
    return memo.remember(("docstate-token",), read)


def _cached(what: str, doc: str, job: dict | None, step: str | None, build, copier):
    """The kept value of `what` for `doc` when it is still good, else `build()` (kept when it may be); `copier` makes
    the copy a caller gets (and the one kept)."""
    token = _token()            # read before any file: a change after this moves it for the next call
    slot, sig, newest = None, None, 0
    from dockitchen.engine.config import doc_paths
    key = (what, str(doc_paths(doc).root), step, json.dumps(job, sort_keys=True, default=str))
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None and token is not None and hit[2] == token and time.monotonic() - hit[3] < TRUST_S:
            _cache.move_to_end(key)
            _cache_stats["quick"] += 1
            return copier(hit[1])
    slot, sig, newest = _signature(doc, job, step)
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None and hit[0] == sig:
            hit[2], hit[3] = token, time.monotonic()
            _cache.move_to_end(key)
            _cache_stats["hit"] += 1
            return copier(hit[1])
    value = build()
    _keep(key, sig, newest, copier(value), token)
    return value


SKIP = frozenset({".git", ".venv", "node_modules", "__pycache__"})       # never read by a state or a canvas


def _entries(top: Path) -> tuple[tuple, int]:
    """(every entry under `top`, recursive, as (relative path, size, mtime_ns, ctime_ns, inode), the newest time).
    Folders named in SKIP are left out."""
    out: list[tuple] = []
    newest = 0
    try:
        st = os.stat(top)
        out.append(("", st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino))
        newest = max(st.st_mtime_ns, st.st_ctime_ns)
    except OSError:
        return (), 0
    stack, seen = [(str(top), "")], {(st.st_dev, st.st_ino)}      # `seen`: a linked folder is walked once
    while stack:
        d, rel = stack.pop()
        try:
            with os.scandir(d) as it:
                found = list(it)
        except OSError:
            continue
        for e in found:
            if e.name in SKIP:
                continue
            try:
                st = e.stat(follow_symlinks=True)
                folder = e.is_dir(follow_symlinks=True)
                if folder and not st.st_ino:
                    # Windows: a listing's stat has no inode (0 for every folder), and NTFS updates the copy of a
                    # folder's times its parent's listing holds only now and then, so the listing still shows the
                    # old mtime after a file was added in it. Ask the folder itself.
                    st = os.stat(e.path)
            except OSError:
                continue
            name = rel + e.name
            out.append((name, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino))
            newest = max(newest, st.st_mtime_ns, st.st_ctime_ns)
            if folder and (st.st_dev, st.st_ino) not in seen:
                seen.add((st.st_dev, st.st_ino))
                stack.append((e.path, name + "/"))
    out.sort()
    return tuple(out), newest


def _workspace_signature() -> tuple[tuple, int]:
    """The workspace part of every document's signature (once per scope: a page's listing signs it once)."""
    def sign() -> tuple[tuple, int]:
        from dockitchen import identity, userconfig
        from dockitchen.engine.content import content_dirs
        from dockitchen.workspace import FILE, settings
        ws = settings()
        folders = [d for kind in ("templates", "personas", "destinations") for d in content_dirs(kind)]
        if ws.actions is not None:
            folders.append(ws.actions)
        folders += [*ws.plugins.values(), *ws.publishers.values(), *ws.procedures.values()]
        if ws.instructions is not None:
            folders.append(ws.instructions)
        if ws.org_root is not None:     # the pack's own settings: labels, include_labels, kind_accent, ...
            from dockitchen.orgpack import PACK_FILE
            folders.append(ws.org_root / PACK_FILE)
        parts, newest = [], 0
        for f in [*folders, ws.root / FILE, userconfig.path().parent]:      # config.yaml and trust.yaml
            sig, n = _entries(Path(f))
            parts.append((str(f), sig))
            newest = max(newest, n)
        env = tuple(sorted((k, v) for k, v in os.environ.items() if k.startswith(("DOCKITCHEN_", "WRITER_"))))
        return (str(ws.root), tuple(parts), env, identity.user(), __version__), newest
    return memo.remember(("docstate-workspace",), sign)


def _signature(doc: str, job: dict | None, step: str | None) -> tuple[tuple, tuple, int]:
    """(the cache slot, the signature, the newest file time in it)."""
    from dockitchen.engine.config import doc_paths
    root = doc_paths(doc).root
    ws, ws_newest = _workspace_signature()
    files, newest = _entries(root)
    slot = (str(root), step, json.dumps(job, sort_keys=True, default=str))
    return slot, (ws, files), max(newest, ws_newest)


def canvas_json(doc: str) -> bytes:
    """`flow_canvas.build(doc)` as the canvas page's data.json, kept like a state: until any file in the document's
    or the workspace's signature changes. Each live `doc` event refetches it; an unchanged document is not built
    again."""
    from dockitchen import flow_canvas
    with memo.scope():
        return _cached("canvas", doc, None, None,
                       lambda: json.dumps(flow_canvas.build(doc), ensure_ascii=False).encode("utf-8"), lambda b: b)


def _keep(slot: tuple, sig: tuple, newest: int, value, token: tuple | None = None) -> None:
    if newest < time.time_ns() - RACY_NS:          # a file written this instant may change again in the same tick
        with _cache_lock:
            _cache[slot] = [sig, value, token, time.monotonic()]
            _cache.move_to_end(slot)
            while len(_cache) > CACHE_SLOTS:
                _cache.popitem(last=False)


def _state(doc: str, live_jobs: list[dict], step: str | None) -> DocState:
    from dockitchen import flow_canvas
    from dockitchen.engine import heads, store
    from dockitchen.engine.config import doc_paths, state_file_for
    from dockitchen.engine.steps import list_steps

    root = doc_paths(doc).root
    if not (root / "recipe" / "seed.md").is_file():
        raise _Unreadable("it has no recipe/seed.md")
    for p, name in ((state_file_for(root), state_file_for(root).name), (heads.path(root), "heads.yaml")):
        data = _load_yaml(p, name)
        if data is not None and not isinstance(data, dict):
            raise _Unreadable(f"{name} is not a mapping")
    lock = _load_yaml(root / "recipe" / "lock.yaml", "recipe/lock.yaml")
    recs = _load_json(root / "published.json", "published.json")
    saved_with = str(lock.get("saved_with")) if isinstance(lock, dict) and lock.get("saved_with") else None
    read_only = newer_than_this(saved_with)

    data = flow_canvas.light(doc)        # title, labels, timeline and nodes: the same as build's
    by_id = {s.id: s for s in list_steps(doc)}
    main = heads.main(doc)
    hs = {str(k): (v or {}) for k, v in (heads.heads(doc) or {}).items()}
    shown = heads.shown_step(doc, main)
    words = flow_canvas.words(heads.main_text(doc)) if shown != heads.SEED else None

    try:
        from dockitchen.engine import templates_lib as tl
        snap = tl.read_snapshot(doc)
        template = snap.name if snap is not None and snap.name else None
        snap_template = snap.template if snap is not None else {}
    except Exception:  # noqa: BLE001 - a broken snapshot leaves the template out
        template, snap_template = None, {}

    last_step = None
    if main != heads.SEED and main in by_id:
        row = next((r for r in data.get("timeline") or [] if r.get("step") == main), None)
        lab = (data.get("labels") or {}).get(main)
        text = row["label"] if row else (f"Step {lab}" if lab else main)
        lanes = [n for n, h in hs.items() if str(h.get("step") or "") == main]     # the version(s) this step is the head of
        if lanes:
            text += f" ({_label(hs, next((n for n in lanes if n == _picked_head(hs, main)), lanes[0]))})"
        last_step = {"id": main, "label": text}

    published = None
    changed = False
    newest = _published(recs)
    if newest is not None:
        key, rec = newest
        target = key.split("@", 1)[0]
        from dockitchen.library import publish_label
        from dockitchen.unpublish import page_address      # a local-site page: this laptop server's port today
        published = {"target": target, "label": publish_label(target), "url": page_address(rec), "at": rec.get("at"),
                     "path": rec.get("path"), "links": _links(recs)}
        pub = str(rec["step"]) if rec.get("step") else None
        if pub is not None:
            head = rec.get("head")
            ref = str((hs.get(str(head)) or {}).get("step") or main) if head else main
            changed = _text_hash(doc, heads.shown_step(doc, ref)) != _text_hash(doc, pub)

    picks_review = None
    st = by_id.get(main)
    if st is not None and st.action == "review" and st.scope == "document" \
            and store.latest_run(doc, main) is not None \
            and not any(s.action == "apply-review" and s.from_review == main for s in by_id.values()):
        picks_review = main
    n_picks = 0
    if picks_review:
        meta = next((n for n in data.get("nodes") or [] if n.get("id") == f"{picks_review}-pick"), None)
        n_picks = sum(1 for p in (meta or {}).get("points") or [] if p.get("picked"))

    picked = _picked_head(hs, main) if hs else None
    versions = [{"name": name, "label": _label(hs, name), "step": str(h.get("step")) if h.get("step") else None,
                 "picked": name == picked} for name, h in hs.items()]

    job = next((j for j in live_jobs if j.get("doc") == doc and j.get("status") in LIVE_JOBS), None)
    from dockitchen import human_review
    review = human_review.state(doc) if shown != heads.SEED else None
    rkind = review["kind"] if review else None
    if job is not None:
        key, word, tone, guide = "running", WORDS.get(str(job.get("tool")), RUNNING_WORD), "run", GUIDE["running"]
    elif rkind == "waiting":
        key, word, tone = "review_waiting", review["word"], "wait"
        guide = GUIDE["review_waiting"].format(by=review["by"], due=f", due {review['due']}" if review.get("due") else "")
    elif published is not None and not changed:
        key, word, tone, guide = "published", "Published", "ok", GUIDE["published"]
    elif rkind == "changes":
        key, word, tone, guide = "review_changes", review["word"], "wait", GUIDE["review_changes"].format(by=review["by"])
    elif rkind == "needed":
        from dockitchen.human_review import label as dest_label
        key, word, tone = "review_needed", review["word"], "wait"
        guide = GUIDE["review_needed"].format(to=dest_label(str(review.get("to") or "")))
    elif rkind == "accepted":
        key, word, tone, guide = "review_accepted", review["word"], "ok", GUIDE["review_accepted"]
    elif published is not None:
        key, word, tone, guide = "changed", "Changed since publish", "wait", GUIDE["changed"]
    elif picks_review:
        key, word, tone = "picks", "Waiting for your picks", "wait"
        guide = GUIDE["picks_version"].format(label=_label(hs, picked)) if picked else GUIDE["picks"]
    elif shown == heads.SEED:
        key, word, tone, guide = "brief", "Brief only", "idle", GUIDE["brief"]
    elif len(hs) >= 2:
        key, word, tone = "versions", f"{len(hs)} versions", "idle"
        guide = GUIDE["versions"].format(label=_label(hs, picked)) if picked else GUIDE["versions_none"]
    else:
        key, word, tone, guide = "draft", "Draft ready", "ok", GUIDE["draft"]

    if read_only:
        action = None
        guide = READ_ONLY.format(version=saved_with.split(" ", 1)[1])
    elif key == "running":
        action = None
    elif key == "brief":
        action = Action("draft", "Write the first draft", True, True)
    elif key == "picks":
        action = Action("rebuild", f"Rebuild ({plural(n_picks, 'pick')})", True, True)
    else:
        action = Action("rebuild", "Rebuild", False, False, REBUILD_IDLE)

    if step is not None and (step == heads.SEED or step in by_id):
        open_on = {"step": step, "panel": "picks" if step in by_id and by_id[step].action == "review" else "text"}
    elif picks_review:
        open_on = {"step": picks_review, "panel": "picks"}
    elif shown != heads.SEED:
        open_on = {"step": shown, "panel": "text"}
    else:
        open_on = {"step": None, "panel": "diagram"}

    from dockitchen.engine import runner
    maker = runner.image_maker_for(doc, snap_template)
    image_maker = None if maker is None else {"name": maker, "max_calls": runner.plugin_max_calls(maker)}

    changed_by, changed_at = _last_change(root)
    return DocState(doc=doc, title=str(data.get("title") or doc), template=template, key=key, word=word, tone=tone,
                    guide=guide, action=action, last_step=last_step, words=words, published=published,
                    changed_by=changed_by, changed_at=changed_at, saved_with=saved_with, read_only=read_only,
                    versions=versions, open_on=open_on, job=job, problem=None, image_maker=image_maker,
                    matching_calls=_matching_calls(), review=review)
