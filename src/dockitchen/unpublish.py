"""Unpublish (0.5.2): take a published document off a destination, keep its file, and remember that it was taken off.

    dockitchen unpublish <doc> --from <destination> [--head <version>]

The destination does the work through its optional `unpublish(doc, settings, record)` (publishers/base.py): the
bundled `website` and a website publisher in the org pack set `draft: true` in the page's front matter, so the page
leaves the site and the file stays; a `command` destination runs its `unpublish` argv. A destination without one
(a file, a webhook, a command with no `unpublish` argv, a Google Doc) cannot unpublish: the command refuses plainly
and the app shows no Unpublish for it.

On a server with `publish.push` set, an unpublish from a website publisher goes through the same site push as a
publish (sitepush.unpublish): the clone's lock, a sync, then one commit holding only the post, "Unpublish <doc> from
<target> (requested by <name>)", pushed to the branch. A sync or push failure fails the unpublish, puts the clone
back and raises the server's `git_sync_failed` alert, as for a publish.

After it worked, the document's published.json keeps the entry and marks it `unpublished: {at, by}` (plus the site
commit when one was pushed). Every reader that asks "is this document published?" reads only the entries that are
not marked (`live`): the document shows as not published, and the website lock on deleting and pruning no longer
applies. A publish again replaces the entry, and with it the mark; the publish writes the page without the draft
flag, so it is live again. The Publish box's history shows the publish and the unpublish.

Agents may take a live post down (0.6.5, live_gate.py), and the mark then records who did it (`agent: {name, for,
step}`). With `publish: agents_live: false` (0.6.2's gate), an entry that is live, and not a draft an agent
published, is unpublished only when a person asked (the app's Unpublish, or a yes at the terminal's prompt);
anything else is Refused with live_gate.UNPUBLISH_REFUSED.

Which destination an entry belongs to: an entry is keyed `<publisher>[:<site or audience>][@<version>]` (engine/cli
._publish_step), so a destination matches an entry when its publisher and its `site` (or `audience`) setting give the
same key; a command destination's entry (`kind: command`) is keyed by the destination's own name; a post in a service
(`kind: service`, 0.7) by `<publisher>:<destination>` (service.key; a 0.7 pre-release used the first form); an entry
that records its destination (`target`) must name this one.
"""
from __future__ import annotations

import ast
import datetime as dt
import json
import logging
import os
import re
from pathlib import Path

LOG = logging.getLogger(__name__)


class Refused(ValueError):
    """An unpublish that cannot be asked for: the destination cannot unpublish, or the document is not published there."""


def is_live(rec) -> bool:
    """A published.json entry that is not marked unpublished."""
    return not (isinstance(rec, dict) and rec.get("unpublished"))


def live(recs) -> dict:
    """The entries of a published.json mapping that are not marked unpublished ({} for anything else)."""
    return {k: v for k, v in recs.items() if is_live(v)} if isinstance(recs, dict) else {}


def _file(doc: str) -> Path:
    from dockitchen.engine.config import doc_paths
    return doc_paths(doc).root / "published.json"


def _read(doc: str) -> dict:
    try:
        data = json.loads(_file(doc).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def is_published(doc: str) -> bool:
    """Does `doc` have any live publish (a published.json entry not marked unpublished)? Reads only."""
    return bool(live(_read(doc)))


def site_key(publisher: str, settings: dict) -> str:
    """The published.json key (without `@<version>`) a publish with these settings records (engine/cli._publish_step)."""
    site = settings.get("site") or settings.get("audience") or ""
    return f"{publisher}:{site}".rstrip(":")


_READ = object()


def destination(doc: str, target: str, snap=_READ) -> tuple[dict, str, dict]:
    """(the destination file, its publisher, its settings for `doc`: the file's, then the document's template's).
    `snap`: the document's template snapshot when the caller has read it already (None: it has none)."""
    from dockitchen.engine import templates_lib as tl
    d = tl.load_destination(target)
    settings = dict(d.get("settings") or {})
    if snap is _READ:
        try:
            snap = tl.read_snapshot(doc)
        except Exception:  # noqa: BLE001 - no snapshot: the file's settings
            snap = None
    for s in (snap.destinations if snap is not None else []):
        if s.get("name") == target:
            settings = dict(s.get("settings") or settings)
    return d, str(d.get("how") or ""), settings


_DEFINES: dict[tuple, bool] = {}


def _defines(path: Path, anywhere: bool) -> bool:
    """Does the Python file define a function `unpublish` (at its top level, or `anywhere`, a class's method too)? Read
    as text, never run. The Documents table asks this for every document, so the answer is remembered per file and
    modification time: a load reads each destination's publisher file once, not once per document."""
    path = Path(path)
    try:
        key = (str(path), path.stat().st_mtime_ns, anywhere)
    except OSError:
        return False
    if key not in _DEFINES:
        _DEFINES[key] = _read_defines(path, anywhere)
    return _DEFINES[key]


def _read_defines(path: Path, anywhere: bool) -> bool:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return False
    nodes = list(ast.walk(tree) if anywhere else tree.body)
    names = ("unpublish", "take_down") if anywhere else ("unpublish",)   # take_down: a ServiceDestination's (0.7 P3)
    for n in nodes:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names:
            return True
        if isinstance(n, ast.ImportFrom) and any((a.asname or a.name) == "unpublish" for a in n.names):
            return True         # `from helpers import unpublish`: brought in, still the module's own
    for n in tree.body:         # `unpublish = _take_down`
        targets = n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, ast.AnnAssign) else []
        if any(isinstance(t, ast.Name) and t.id == "unpublish" for t in targets):
            return True
    return False


def capable(publisher: str, settings: dict) -> bool:
    """Can destination `publisher` unpublish with these settings? Decided without loading a workspace's or pack's code
    (a publisher file is read as text)."""
    from dockitchen.publishers.base import can_unpublish
    from dockitchen.publishers import map_entry
    try:
        path = map_entry(publisher)          # a map entry named like a built-in is never used (decision B)
        if path is not None:
            return _defines(path, anywhere=False)
        from dockitchen.plugins import registry
        obj = registry.find("destination", publisher).obj
        if isinstance(obj, dict):           # a `plugins:` manifest: its module, as text
            return bool(obj.get("module")) and _defines(Path(obj.get("_path", "")).parent / str(obj["module"]),
                                                        anywhere=True)
        return can_unpublish(obj() if isinstance(obj, type) else obj, settings)
    except Exception:  # noqa: BLE001 - a destination that cannot be judged cannot unpublish
        return False


def entries(doc: str, target: str, publisher: str, settings: dict, recs: dict | None = None) -> list[tuple[str, dict]]:
    """The live published.json entries of `doc` that destination `target` published, newest first."""
    want = site_key(publisher, settings)
    post = f"{publisher}:{target}" if target != publisher else publisher    # a post in a service (service.key)
    out = []
    for key, rec in live(_read(doc) if recs is None else recs).items():
        if not isinstance(rec, dict):
            continue
        base = str(key).split("@", 1)[0]
        if rec.get("kind") == "command":
            mine = base == target       # a command's is keyed by its name
        else:
            mine = base == want or (rec.get("kind") == "service" and base == post)
        if not mine:
            continue
        named = rec.get("target") or rec.get("destination")
        if named and named != target:
            continue
        out.append((str(key), rec))
    return sorted(out, key=lambda kv: str(kv[1].get("at") or ""), reverse=True)


def choices(doc: str) -> list[dict]:
    """What the app's Unpublish offers for `doc`: [{target, label, url, path, head, at}], one per live publish whose
    destination can unpublish (the template's destinations first). Reads only."""
    from dockitchen.engine import templates_lib as tl
    recs = _read(doc)
    if not live(recs):
        return []
    try:
        snap = tl.read_snapshot(doc)
    except Exception:  # noqa: BLE001 - no snapshot: each destination file's own settings
        snap = None
    try:
        mine = [d["name"] for d in (snap.destinations if snap is not None else [])]
    except Exception:  # noqa: BLE001
        mine = []
    names = tl.list_destinations()
    out, seen = [], set()
    for name in dict.fromkeys([n for n in mine if n in names] + list(names)):
        try:
            d, publisher, settings = destination(doc, name, snap)     # the snapshot read once, not per destination
        except Exception:  # noqa: BLE001 - a destination file that does not read offers nothing
            continue
        found = [(k, r) for k, r in entries(doc, name, publisher, settings, recs) if k not in seen]
        if not found or not capable(publisher, settings):
            continue
        for key, rec in found:
            seen.add(key)
            out.append({"target": name, "label": str(d.get("label") or name), "url": page_address(rec),
                        "path": rec.get("path"), "head": rec.get("head"), "at": rec.get("at")})
    return out


def mark(doc: str, key: str, by: str, also: tuple | list = (), **extra) -> dict:
    """Mark published.json's entry `key` (and the entries named in `also`) unpublished: `unpublished: {at, by, ...}`;
    the entries stay. One atomic write (a temp file, then a rename)."""
    data = _read(doc)
    if not isinstance(data.get(key), dict):
        raise Refused(f"{doc} has no publish record {key}")
    stamp = {"at": dt.datetime.now().astimezone().isoformat(timespec="minutes"), "by": by,
             **{k: v for k, v in extra.items() if v}}
    for k in (key, *also):
        if isinstance(data.get(k), dict):
            data[k]["unpublished"] = dict(stamp)
    f = _file(doc)
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n")
    os.replace(tmp, f)
    return data


def _same_file(a: dict, b: dict) -> bool:
    """Do two published.json entries name one post file? Compared from the last `/sites/` on, as the pack does, so a
    laptop record and the server's match."""
    def norm(r):
        p = str(r.get("path") or "").replace("\\", "/")
        i = p.rfind("/sites/")
        return p[i:] if i >= 0 else p
    return bool(norm(a)) and norm(a) == norm(b)


def _label(d: dict, target: str) -> str:
    return str(d.get("label") or target)


def run(doc: str, target: str, head: str | None = None) -> dict:
    """Unpublish `doc` from destination `target` (the version `head`, when it was published more than once there).
    {status: done, doc, target, label, path, url?, pushed?, site_commit?, branch?, note?} or {status: failed, error,
    site_sync_failed?} when the destination or the site push failed (nothing is marked). Refused (nothing runs) when
    the destination cannot unpublish or the document is not published there."""
    from dockitchen import sitepush
    from dockitchen.engine import templates_lib as tl
    from dockitchen.engine.config import doc_paths
    from dockitchen.publishers import get_publisher
    from dockitchen.publishers.base import can_unpublish
    if not (doc_paths(doc).root / "recipe" / "seed.md").is_file():
        raise Refused(f"no document {doc!r}")
    try:
        d, publisher, settings = destination(doc, target)
    except tl.TemplateError as e:
        raise Refused(str(e)) from None
    label = _label(d, target)
    if not capable(publisher, settings):
        raise Refused(f"{label} cannot unpublish: its destination ({publisher}) has no unpublish. Take the page down "
                      f"where it was published")
    found_all = found = entries(doc, target, publisher, settings)
    if head:
        found = [(k, r) for k, r in found if (r.get("head") or None) == head]
    if not found:
        raise Refused(f"{doc} is not published to {label}" + (f" (version {head})" if head else ""))
    if len(found) > 1 and not all(_same_file(r, found[0][1]) for _, r in found):   # one post: nothing to choose
        heads = ", ".join(str(r.get("head") or "(none)") for _, r in found)
        raise Refused(f"{doc} is published to {label} more than once (versions {heads}); name one with --head")
    key, rec = found[0]
    _person_for_a_live_post(doc, label, [r for _, r in found])
    out = {"doc": doc, "target": target, "label": label, "path": rec.get("path"),
           "url": page_address(rec) or sitepush.page_url(rec, settings, target)}     # the destination's page_url too
    settings = {**settings, "doc_root": str(doc_paths(doc).root)}
    if rec.get("slug"):
        settings["slug"] = rec["slug"]
    if rec.get("head"):
        settings["head"] = rec["head"]
    try:
        dest = get_publisher(publisher)
        if not can_unpublish(dest, settings):
            raise Refused(f"{label} cannot unpublish: its destination ({publisher}) has no unpublish")
        document = None
        if rec.get("step"):
            from dockitchen.engine import store
            try:
                document = store.latest_document(doc, str(rec["step"]))
            except Exception:  # noqa: BLE001 - the step is gone: the destination works from the record
                document = None
        result = sitepush.unpublish(dest, document, settings, dict(rec), publisher=publisher, doc_name=doc,
                                    target=target)
    except Refused:
        raise
    except (ValueError, OSError) as e:
        error = str(e) or type(e).__name__
        return {**out, "status": "failed", "error": error,
                **({"site_sync_failed": True} if sitepush.MARK in error else {})}
    r = result.record
    # Another live entry for the same destination that names the same post file (two versions published to one post)
    # is down too, so it is marked in the same write: leaving it live would show a page that is gone as Published.
    twins = [k for k, o in found_all if k != key and _same_file(o, rec)]
    landed = {k: r[k] for k in ("pushed", "site_commit", "branch", "note", "local", "title", "live_in_service")
              if k in r}      # live_in_service: recorded as a draft, live in the service (a server audits it live)
    from dockitchen import live_gate
    who = live_gate.agent()         # an agent's unpublish names it and its person (0.6.5)
    try:
        mark(doc, key, sitepush.requester_name(), also=twins, site_commit=r.get("site_commit"),
             agent={**who, **({"step": rec["step"]} if rec.get("step") else {})} if who else None)
    except (Refused, OSError, ValueError) as e:
        # The page is down (and pushed, when a push is set) but published.json still says it is live. Say so, loudly.
        msg = (f"the page was taken down but {doc}'s published.json was not updated ({str(e) or type(e).__name__}), "
               f"so it still shows as published. Run `dockitchen unpublish {doc} --from {target}` again: it is safe to "
               f"repeat, finds nothing left to change in the site, and records it")
        LOG.error("unpublish %s from %s: %s", doc, target, msg)
        return {**out, "status": "failed", "error": msg, "page_down": True, "record_not_updated": True, **landed}
    return {**out, "status": "done", "path": r.get("path") or rec.get("path"), **landed,
            **({"also_marked": twins} if twins else {})}


def _person_for_a_live_post(doc: str, label: str, recs: list[dict]) -> None:
    """With `publish: agents_live: false` (live_gate.py, 0.6.2), agents never take a live post down: Refused unless a
    person asked (the app's button, or a yes at the terminal's prompt). A draft (an agent's own publish) may be taken
    down by anyone. With `agents_live` (the default, 0.6.5) anyone may; a person at a terminal is asked first (0.7;
    `--yes` answers for a script)."""
    from dockitchen import live_gate
    if all(r.get("draft") is True for r in recs):
        return
    if live_gate.agents_live():
        if live_gate.at_terminal() and not live_gate.confirm(f"Take {doc} off {label}? It is live there."):
            raise Refused(live_gate.DECLINED_TAKEDOWN)
        return
    if not live_gate.person(f"Take {doc} off {label}? It is live there."):
        raise Refused(live_gate.UNPUBLISH_REFUSED)


def line(r: dict) -> str:
    """The command's one line about a result. A `local-site` one (0.5.3) is plain: "<title> is no longer on your
    site."."""
    if r.get("status") != "done":
        return f"failed {r.get('doc')} <- {r.get('target')}: {r.get('error')}"
    if r.get("local"):
        return f"{r.get('title') or r.get('doc')} is no longer on your site."
    if r.get("path") and "pushed" not in r:      # a site publisher that committed nothing: its file is marked, not pushed
        return f"Marked as draft in {r['path']}. Commit and push it to take the page down."
    kept = f"; {r['path']} is kept" if r.get("path") else ""
    pushed = f"; pushed to {r.get('branch')} as {str(r.get('site_commit'))[:12]}" if r.get("pushed") else ""
    url = f"; {r['url']} leaves the site" if r.get("url") else ""
    gone = "; the site deploys in a few minutes" if r.get("pushed") else ""
    return f"unpublished {r.get('doc')} from {r.get('target')}{kept}{pushed}{url}{gone}"


LAPTOP_ENV = "DOCKITCHEN_LAPTOP"        # "1" in a laptop server and its workers (server.prepare): loopback pages count
_LOOPBACK = re.compile(r"http://(?:127\.0\.0\.1|localhost):[0-9]{1,5}/\S*")


def laptop_mode() -> bool:
    """Is this a laptop server (`laptop: true`) or one of its workers? Only there is a loopback page address a page."""
    return os.environ.get(LAPTOP_ENV) == "1"


def is_page_url(url, loopback: bool | None = None) -> bool:
    """Is `url` a page address to show as a link: `https://` with no whitespace, or (only when `loopback`, which
    defaults to `laptop_mode()`) `http://127.0.0.1:<port>/...` or `http://localhost:<port>/...`."""
    if not isinstance(url, str) or any(c.isspace() for c in url):
        return False
    if url.startswith("https://"):
        return True
    return bool(_LOOPBACK.fullmatch(url)) and (laptop_mode() if loopback is None else loopback)


_SITE_PATH = re.compile(r"/site/[A-Za-z0-9._~/-]*")


def page_address(rec) -> str | None:
    """The address to show for a published.json entry: a `local-site` one (`local: true` with `site_path`) is rebuilt
    from this laptop server's own address (`DOCKITCHEN_PUBLIC_URL`), since the port can change between starts; any other
    entry's `url` as it was recorded."""
    if not isinstance(rec, dict):
        return None
    path, public = rec.get("site_path"), os.environ.get("DOCKITCHEN_PUBLIC_URL", "").strip().rstrip("/")
    if rec.get("local") and isinstance(path, str) and _SITE_PATH.fullmatch(path) and ".." not in path and public \
            and laptop_mode():
        return public + path
    url = rec.get("url")
    return url if isinstance(url, str) else None


def _host(url: str) -> str:
    rest = url.split("://", 1)[-1]
    return re.split(r"[/?#]", rest, maxsplit=1)[0].rsplit("@", 1)[-1].split(":", 1)[0].lower()


def live_links(recs, loopback: bool | None = None) -> list[dict]:
    """URL display (0.5.2): [{target, url}] for each live entry (not unpublished) that recorded a page address
    (`is_page_url`: https, or a loopback one on a laptop server), newest first; one per destination. A Google Doc is
    not a page: an entry keyed `gdoc...` or whose host is docs.google.com is left out, and so is a command's entry
    (`kind: command`) unless its destination said `website: true`, and so is a draft (`draft: true`, 0.6.2)."""
    if not isinstance(recs, dict):
        return []
    rows = sorted(((str(k), v) for k, v in live(recs).items() if isinstance(v, dict)),
                  key=lambda kv: str(kv[1].get("at") or ""), reverse=True)
    out, seen = [], set()
    for key, rec in rows:
        url, target = page_address(rec), key.split("@", 1)[0]
        if target.startswith("gdoc") or not is_page_url(url, loopback) or url in seen:
            continue
        if _host(url) == "docs.google.com":
            continue
        if rec.get("kind") == "command" and rec.get("website") is not True:
            continue
        if rec.get("draft") is True:            # an agent's draft (0.6.2) is not on the live site
            continue
        seen.add(url)
        out.append({"target": target, "url": url})
    return out
