"""Snapshots: the pack files a document used, copied into the document.

    <doc>/recipe/packs/<pack>/personas/reviewers/seo-editor.md
    <doc>/recipe/packs/<pack>/personas/writers/plain-seo/SKILL.md   (and the *.md beside it)
    <doc>/recipe/packs/<pack>/locked.yaml                           {source, tag, commit} the files were copied at

`take(doc, refs)` copies each pack persona a step uses (runner.run_step) or the template names (lockfile.write), once:
a file already in the snapshot stays as it is. While a document's steps are hashed or run (`packs.reading(doc)`), a
pack name resolves to its snapshot first, so a replay gives the same text after the pack is removed or updated. A pack
template's own files are kept in the template snapshot (recipe/template/files/@<pack>/...), which the engine already
reads instead of the live template. The snapshot is part of the document's folder and is committed with it.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from . import names

DIR = "packs"
LOCKED = "locked.yaml"      # the packs.lock entry (source, tag, commit) a pack's files were first copied at


def base(doc: str) -> Path:
    from dockitchen.engine.config import doc_paths
    return doc_paths(doc).recipe / DIR


def path(doc: str, pack: str, kind: str, rest: str) -> Path:
    return base(doc).joinpath(pack, kind, *rest.split("/"))


def _persona_files(pack_root: Path, rest: str) -> list[str]:
    """The files (relative to personas/) one persona ref needs: `<group>/<name>.md`, or a writer's folder."""
    if rest.startswith("writers/"):
        folder = pack_root / "personas" / rest
        return sorted(p.relative_to(pack_root / "personas").as_posix() for p in folder.rglob("*.md")
                      if p.is_file()) if folder.is_dir() else []
    return [f"{rest}.md"]


def take(doc: str, refs) -> list[str]:
    """Copy each pack persona in `refs` from the installed pack into the document, unless it is there already; the
    files written (relative to recipe/packs/)."""
    from . import root
    written = []
    recorded: set[str] = set()
    for ref in sorted({str(r) for r in refs if r}):
        pack, rest = names.split(ref)
        if pack is None or "/" not in rest:
            continue
        if path(doc, pack, "personas", f"{rest}.md").exists() or path(doc, pack, "personas", f"{rest}/SKILL.md").exists():
            continue
        src = root(pack)
        if src is None:
            continue                    # not installed and not in the snapshot: the step says the persona is missing
        for rel in _persona_files(src, rest):
            f = src / "personas" / rel
            if not f.is_file():
                continue
            dst = path(doc, pack, "personas", rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, dst)
            written.append(f"{pack}/personas/{rel}")
            if pack not in recorded:
                recorded.add(pack)
                _record(doc, pack)
    return written


def _record(doc: str, pack: str) -> None:
    """Write recipe/packs/<pack>/locked.yaml from packs.lock the first time a pack's files are copied: the commit the
    snapshot holds, whatever packs.lock says later (recipe/lock.yaml and `pack use` read it)."""
    import yaml
    from . import PackError, installed
    f = base(doc) / pack / LOCKED
    if f.exists():
        return
    try:
        e = installed().get(pack)
    except PackError:
        e = None
    if e is None:
        return
    f.write_text(yaml.safe_dump({"source": e.source, "tag": e.tag, "commit": e.commit}, sort_keys=False,
                                allow_unicode=True), encoding="utf-8")


def locked(doc: str, pack: str) -> dict | None:
    """{source, tag, commit} the document's snapshot of a pack was copied at (locked.yaml), or None for a snapshot
    made before it was recorded."""
    import yaml
    f = base(doc) / pack / LOCKED
    try:
        data = yaml.safe_load(f.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(data, dict) or not data.get("commit"):
        return None
    return {k: str(data.get(k) or "") for k in ("source", "tag", "commit")}


def packs_of(doc: str) -> list[str]:
    """The packs a document holds a snapshot of."""
    b = base(doc)
    return sorted(p.name for p in b.iterdir() if p.is_dir()) if b.is_dir() else []
