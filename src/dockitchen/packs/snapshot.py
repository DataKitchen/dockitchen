"""Snapshots: the pack files a document used, copied into the document.

    <doc>/recipe/packs/<pack>/personas/reviewers/seo-editor.md
    <doc>/recipe/packs/<pack>/personas/writers/plain-seo/SKILL.md   (and the *.md beside it)
    <doc>/recipe/packs/<pack>/locked.yaml                           {source, tag, commit} the files were copied at

`take(doc, refs)` copies each pack persona a step uses (runner.run_step) or the template names (lockfile.write), once:
a file already in the snapshot stays as it is, and a later one comes from the commit locked.yaml records. While a document's steps are hashed or run (`packs.reading(doc)`), a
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


def take(doc: str, refs, *, installed_version: bool = False) -> list[str]:
    """Copy each pack persona in `refs` into the document, unless it is there already; the files written (relative to
    recipe/packs/). The first copy of a pack comes from the installed version (or the commit the document's pack
    template was taken at), recorded in locked.yaml; every later one from that recorded commit, fetched again when
    the cache lacks it, so one snapshot never mixes two versions of a pack. PackError when that commit can't be had.
    `installed_version`: copy from the installed version whatever was recorded (`pack use`, after dropping the copy)."""
    from . import root
    written = []
    recorded: set[str] = set()
    sources: dict[str, tuple[Path | None, dict | None]] = {}
    for ref in sorted({str(r) for r in refs if r}):
        pack, rest = names.split(ref)
        if pack is None or "/" not in rest:
            continue
        if path(doc, pack, "personas", f"{rest}.md").exists() or path(doc, pack, "personas", f"{rest}/SKILL.md").exists():
            continue
        if pack not in sources:
            sources[pack] = (root(pack), None) if installed_version else _source(doc, pack)
        src, at = sources[pack]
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
                _record(doc, pack, at)
    return written


def _template_at(doc: str, pack: str) -> dict | None:
    """{source, tag, commit} the document's template was taken at, when it is this pack's (source.yaml `pack:`)."""
    import yaml
    from dockitchen.engine.config import doc_paths
    f = doc_paths(doc).recipe / "template" / "source.yaml"
    try:
        src = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    at = src.get("pack") if isinstance(src, dict) else None
    if names.split(str(src.get("template") or ""))[0] != pack or not isinstance(at, dict) or not at.get("commit"):
        return None
    return {k: str(at.get(k) or "") for k in ("source", "tag", "commit")}


def _source(doc: str, pack: str) -> tuple[Path | None, dict | None]:
    """(the pack folder to copy from, the {source, tag, commit} it holds, or None for the installed version)."""
    from . import PackError, _fetch_entry, fetch, installed, lock, root
    at = locked(doc, pack) or _template_at(doc, pack)
    if at is None:
        return root(pack), None
    try:
        e = installed().get(pack)
    except PackError:
        e = None
    if e is not None and e.commit == at["commit"]:
        return root(pack), at
    if (d := fetch.cached(pack, at["commit"])) is not None:
        return d, at
    try:
        return _fetch_entry(lock.Entry(name=pack, source=at["source"], tag=at["tag"], commit=at["commit"],
                                       approved_by="", approved_at="")), at
    except PackError as err:
        raise PackError(f"{doc}: its copy of pack {pack} is from {at['tag'] or 'a commit'} ({at['commit'][:12]}), "
                        f"and that commit can't be fetched now ({err}); a persona from another version is not mixed "
                        f"in. `dockitchen pack use {doc} {pack}` moves the document to the installed version") from None


def _record(doc: str, pack: str, at: dict | None = None) -> None:
    """Write recipe/packs/<pack>/locked.yaml the first time a pack's files are copied: `at` (the commit they were
    copied from), else packs.lock's entry; the commit the snapshot holds, whatever packs.lock says later
    (recipe/lock.yaml and `pack use` read it)."""
    import yaml
    from . import PackError, installed
    f = base(doc) / pack / LOCKED
    if f.exists():
        return
    if at is None:
        try:
            e = installed().get(pack)
        except PackError:
            e = None
        if e is None:
            return
        at = {"source": e.source, "tag": e.tag, "commit": e.commit}
    f.write_text(yaml.safe_dump({k: at[k] for k in ("source", "tag", "commit")}, sort_keys=False,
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
