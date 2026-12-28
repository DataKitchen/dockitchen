"""`dockitchen search <words>`: find packs and plugins in the public index and any private index the workspace lists.

    dockitchen search legal                 every entry whose name, tags, summary, maintainer or package has "legal"
    dockitchen search seo editor --kind pack
    dockitchen search                       everything (withdrawn entries only with --all)
    dockitchen search seo --refresh         fetch the indexes and the packs' tags again now, not from the day's copy

One line per result: kind, name, the pack's newest release tag (an author's new tag shows here with no index change),
the index it came from, then the summary and the command that adds it. Unmaintained and withdrawn entries are marked.
When the public index lists nothing yet, a second line says how to share a pack (`pack share <pack> --list`); under
--json that is `public_empty: true` (false otherwise) and `share: {command, url}` (null otherwise). Offline, the last copy of each index is used and a note says how old it is. Nothing is installed: `pack add` (packs)
and `pip install` (plugins) do that, each with a person's yes. Exit 0, also when nothing matches; 1 when no index could
be read at all.
"""
from __future__ import annotations

import argparse

from dockitchen import jsonout


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen search", description="Find packs and plugins in the indexes.")
    ap.add_argument("words", nargs="*", help="words to look for (all must match); none lists everything")
    ap.add_argument("--kind", choices=("pack", "plugin"), help="only packs or only plugins")
    ap.add_argument("--all", action="store_true", help="include withdrawn entries")
    ap.add_argument("--refresh", action="store_true", help="fetch the indexes and tags again now")
    ap.add_argument("--no-tags", action="store_true", help="don't ask each pack's repo for its newest tag")
    a = ap.parse_args(argv)
    from . import PackError, index
    try:
        results, loaded = index.search(a.words, kind=a.kind, include_withdrawn=a.all, refresh=a.refresh,
                                       tags=not a.no_tags)
    except PackError as e:
        raise SystemExit(f"dockitchen search: {e}") from None
    for ld in loaded:
        if ld.error and ld.stale:
            jsonout.warn(f"index {ld.source.name}: offline, using the copy from {index._iso(ld.fetched_at)} "
                         f"({ld.error})")
        elif ld.error:
            jsonout.warn(f"index {ld.source.name}: can't be read ({ld.error})")
    if not loaded:
        print("no index to search: the public index is off and the workspace lists none (indexes:)")
    elif not results:
        print("nothing found" + (f" for {' '.join(a.words)}" if a.words else ""))
    empty = index.public_empty(loaded)
    if empty and not results:
        print(f"The public index has no packs yet. Share yours: {index.SHARE_COMMAND} (see {index.SHARE_URL})")
    for r in results:
        print(_line(r))
    jsonout.put(words=list(a.words), kind=a.kind, results=[_record(r) for r in results],
                indexes=[ld.record() for ld in loaded], public_empty=empty,
                share=index.share_hint() if empty and not results else None)
    return 1 if loaded and all(ld.error and not ld.entries for ld in loaded) else 0


def _line(r: dict) -> str:
    latest = (r.get("latest") or {}).get("tag") if r.get("kind") == "pack" else None
    ver = latest or ("no release tag" if r.get("kind") == "pack" else r.get("package", ""))
    mark = "" if r.get("status", "active") == "active" else f" [{r['status']}: {r.get('reason', '')}]"
    return f"{r['kind']:<6} {r['name']:<24} {ver:<14} ({r['index']}) {r['summary']}{mark}  ->  {r['add']}"


def _record(r: dict) -> dict:
    keys = ("kind", "name", "index", "summary", "licence", "maintainer", "contact", "tags", "status", "reason",
            "repo", "package", "source", "plugin_kinds", "api", "latest", "add", "samples", "sample_model",
            "sample_tag")
    return {k: r[k] for k in keys if k in r}
