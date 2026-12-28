"""Settings, Packs, Browse (0.7, P12): find packs and plugins in the indexes, read a sample, then go to Add.

    GET  /api/packs/browse?q=<words>&kind=pack|plugin&refresh=1
            {results: [...], indexes: [{name, url, public, entries, fetched_at, stale, error}], sample_text,
             public_empty, share: {command, url}}
            The same search as `dockitchen search` (packs/index.py): each result is its index entry plus `index`,
            `latest` (a pack's newest release tag) and `add` (the command). `samples` are the author's: what each
            reviewer or voice made of the built-in `sample_text`. `public_empty` is true when the public index was
            read and lists nothing yet; `share` is the command and guide the page points to when nothing is found.
    POST /api/packs/browse/preview   {index, name} -> {name, tag, commit, files: [{path, bytes}], personas:
            [{key, opening}]}: the pack at its newest tag, fetched the safe way (packs/fetch.py, the allowlist), so a
            person can read every file it would add before going to Add. Nothing is installed.

Adding is P13's (`pack add`, the Add page): the page links each pack to `/settings/packs?add=<name>&index=<index>`.
Everything here only reads; nothing makes a model call. Entry text is shown as text (the page uses textContent).
"""
from __future__ import annotations

from dockitchen.app.routes import ApiError, Request, route

MAX_OPENING = 400


def _bool(v) -> bool:
    return str(v or "").lower() in ("1", "true", "yes")


@route("GET", "/api/packs/browse")
def browse(req: Request):
    from dockitchen.packs import PackError, index, index_ci
    q = str(req.query.get("q") or "")[:200]
    kind = req.query.get("kind") or None
    if kind not in (None, "pack", "plugin"):
        raise ApiError(400, "kind is pack or plugin")
    try:
        results, loaded = index.search(q, kind=kind, refresh=_bool(req.query.get("refresh")))
    except PackError as e:
        raise ApiError(400, str(e)) from None
    from dockitchen.packs.search_cli import _record
    return {"results": [_record(r) for r in results], "indexes": [ld.record() for ld in loaded],
            "sample_text": index_ci.SAMPLE_TEXT.read_text(encoding="utf-8"),
            "public_empty": index.public_empty(loaded), "share": index.share_hint()}


@route("POST", "/api/packs/browse/preview")
def preview(req: Request):
    from dockitchen import packs
    from dockitchen.packs import PackError, index
    body = req.body or {}
    name, where = body.get("name"), body.get("index")
    if not isinstance(name, str) or not isinstance(where, str):
        raise ApiError(400, "name and index are needed")
    entry = next((e for s in index.sources() if s.name == where for e in index.load(s).entries
                  if e.get("name") == name), None)
    if entry is None or entry.get("kind") != "pack":
        raise ApiError(404, f"no pack {name} in the index {where}")
    if entry.get("status") == "withdrawn":
        raise ApiError(409, f"{name} is withdrawn: {entry.get('reason', '')}")
    latest = index.newest_tag(entry["repo"])
    if latest is None:
        raise ApiError(409, f"{name} has no release tag yet")
    try:
        got = packs.preview(entry["repo"], latest["tag"], name)
    except PackError as e:
        raise ApiError(409, str(e)) from None
    files = sorted(p for p in got.root.rglob("*") if p.is_file() and not p.name.startswith("."))
    personas = []
    for p in files:
        rel = p.relative_to(got.root).as_posix()
        parts = rel.split("/")
        if parts[0] == "personas" and (len(parts) == 3 or parts[-1] == "SKILL.md"):
            key = f"{parts[1]}/{parts[2].removesuffix('.md')}"
            text = p.read_text(encoding="utf-8", errors="replace").strip()
            personas.append({"key": key, "opening": text[:MAX_OPENING] + ("…" if len(text) > MAX_OPENING else "")})
    return {"name": name, "index": where, "tag": latest["tag"], "commit": got.commit,
            "files": [{"path": p.relative_to(got.root).as_posix(), "bytes": p.stat().st_size} for p in files],
            "personas": personas}
