"""`recipe/lock.yaml`: a record of what a document was made with (Step 2.1).

    lock: 1
    template: {name, version, snapshot: recipe/template, hash}   # absent without a template snapshot
    personas: {<ref>: <load_persona(ref).hash>}                  # every step's personas, the template's voice and panel
    destinations: {<name>: <sha of its yaml>}                    # the snapshot's destinations
    packs: {<name>: {source, tag, commit}}                       # only when the document used a pack (0.7)
    saved_with: dockitchen <version>

A pack persona's ref carries its pack (`seo:reviewers/seo-editor`). `write` first copies the pack personas the
document uses into recipe/packs/ (packs/snapshot.py), and every hash here reads that copy, so the lock describes what
a replay will read. `packs` is what each snapshot was copied at (recipe/packs/<name>/locked.yaml); a snapshot older
than that file reads packs.lock ("unknown" fields once the pack was removed from the workspace).

`template.hash` is the sha of the sorted `<path>:<sha>` lines of every file under `recipe/template/`, so it changes when
the snapshot does. The lock is only a record: nothing reads it to hash a step, so writing it never makes a step stale.

It is not `recipe/locks.yaml` (the facts a revision must keep, hashed into guard steps). This module never reads or
writes that file.
"""
from __future__ import annotations

from pathlib import Path

import yaml

from dockitchen.engine.config import doc_paths
from dockitchen.engine.store import sha
from dockitchen.engine import memo

LOCK = 1
NAME = "lock.yaml"
SNAPSHOT = "recipe/template"
MISSING = "missing"


def path(doc: str) -> Path:
    return doc_paths(doc).recipe / NAME


def _template(doc: str) -> dict | None:
    d = doc_paths(doc).root / SNAPSHOT
    src = d / "source.yaml"
    if not src.is_file():
        return None
    source = memo.safe_load(src.read_text()) or {}
    lines = sorted(f"{p.relative_to(d).as_posix()}:{sha(p.read_bytes())}" for p in d.rglob("*")
                   if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc")
    tmpl = (memo.safe_load((d / "template.yaml").read_text()) or {}) if (d / "template.yaml").is_file() else {}
    return {"name": source.get("template") or tmpl.get("name") or "",
            "version": int(source.get("version") or tmpl.get("version") or 1),
            "snapshot": SNAPSHOT, "hash": sha("\n".join(lines))}


def _persona_refs(doc: str) -> set[str]:
    """Every persona the document's steps use, the voice picked for it, and the template snapshot's voice, panel and
    meta-review persona.
    Steps are read in no particular order: every step counts, whatever its id (old `sNNN`, `seed`-adopted or new)."""
    from dockitchen.engine import runner
    from dockitchen.engine.steps import list_steps
    from dockitchen.workspace import WorkspaceError
    refs: set[str] = set()
    for st in list_steps(doc):
        try:
            refs.update(r for r in runner._persona_refs(st) if r)
        except WorkspaceError:          # a writing step with no persona and no workspace defaults.voice
            continue
    sf = doc_paths(doc).state_file      # the voice picked for the document (0.7: a pack's is pinned in its snapshot)
    picked = (memo.safe_load(sf.read_text()) or {}).get("voice") if sf.is_file() else None
    if picked:
        refs.add(str(picked))
    t = doc_paths(doc).root / SNAPSHOT / "template.yaml"
    tmpl = (memo.safe_load(t.read_text()) or {}) if t.is_file() else {}
    if tmpl.get("voice"):
        refs.add(str(tmpl["voice"]))
    review = tmpl.get("review") or {}
    from dockitchen.engine.personas import qualify
    refs.update(qualify(r, "reviewers") for r in map(str, review.get("panel") or []))
    if (review.get("meta") or {}).get("persona"):
        refs.add(str(review["meta"]["persona"]))
    return refs


def _persona_hash(ref: str) -> str:
    from dockitchen.engine.personas import load_persona
    try:
        return load_persona(ref).hash
    except FileNotFoundError:
        return MISSING


def _destinations(doc: str) -> dict[str, str]:
    from dockitchen.engine.content import find
    f = doc_paths(doc).root / SNAPSHOT / "destinations.yaml"
    rows = (memo.safe_load(f.read_text()) or []) if f.is_file() else []
    names = sorted({str(r["name"] if isinstance(r, dict) else r) for r in rows if r})
    out = {}
    for name in names:
        y = find("destinations", f"{name}.yaml")
        out[name] = sha(y.read_bytes()) if y.is_file() else MISSING
    return out


def _template_pack(doc: str) -> tuple[str, dict | None] | None:
    """(pack, {source, tag, commit} the template was taken at, or None) when the document's template is a pack's
    (`seo:seo-post`); None otherwise."""
    from dockitchen.packs.names import split
    f = doc_paths(doc).root / SNAPSHOT / "source.yaml"
    source = (memo.safe_load(f.read_text()) or {}) if f.is_file() else {}
    pack = split(str(source.get("template") or ""))[0]
    if pack is None:
        return None
    at = source.get("pack")
    ok = isinstance(at, dict) and at.get("commit")
    return pack, ({k: str(at.get(k) or "") for k in ("source", "tag", "commit")} if ok else None)


def _packs(doc: str) -> dict:
    from dockitchen import packs
    from dockitchen.packs import snapshot
    used = snapshot.packs_of(doc)
    tmpl_pack = _template_pack(doc)
    if tmpl_pack is not None and tmpl_pack[0] not in used:
        used = sorted([*used, tmpl_pack[0]])
    if not used:
        return {}
    try:
        locked = packs.installed()
    except packs.PackError:
        locked = {}
    out = {}
    for name in used:
        if (snap := snapshot.locked(doc, name)) is not None:     # the commit the snapshot was copied at
            out[name] = snap
            continue
        if tmpl_pack is not None and tmpl_pack[0] == name and tmpl_pack[1]:   # only its template: where that came from
            out[name] = tmpl_pack[1]
            continue
        e = locked.get(name)              # a snapshot made before 0.7's locked.yaml: packs.lock as it is now
        out[name] = ({"source": e.source, "tag": e.tag, "commit": e.commit} if e is not None
                     else {"source": "unknown", "tag": "unknown", "commit": "unknown"})
    return out


def build(doc: str) -> dict:
    from dockitchen import packs
    with packs.reading(doc):
        return _build(doc)


def _build(doc: str) -> dict:
    from dockitchen import __version__
    out: dict = {"lock": LOCK}
    t = _template(doc)
    if t is not None:
        out["template"] = t
    out["personas"] = {ref: _persona_hash(ref) for ref in sorted(_persona_refs(doc))}
    out["destinations"] = _destinations(doc)
    if p := _packs(doc):
        out["packs"] = p
    out["saved_with"] = f"dockitchen {__version__}"
    return out


def write(doc: str) -> Path:
    from dockitchen import packs
    from dockitchen.packs import snapshot
    with packs.reading(doc):
        snapshot.take(doc, _persona_refs(doc))
    p = path(doc)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(build(doc), sort_keys=False, allow_unicode=True))
    return p
