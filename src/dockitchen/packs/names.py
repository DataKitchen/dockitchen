"""Pack names: `<pack>:<path>`, as personas, voices, templates and the lock name a pack's contents.

    seo:reviewers/seo-editor     a reviewer (in a reviewer list, `seo:seo-editor` means the same)
    seo:writers/plain-seo        a writer voice
    seo:seo-post                 a template
    score>=8:seo:clarity         a loop target with a pack rubric (split at the first `:`)

A pack name is 2-40 lowercase letters, digits and dashes, starting with a letter, never a reserved word. A bare name
(`reviewers/skeptic`) is a built-in or workspace name, as before: those win over pack names because a pack's contents
are reached only through its prefix. A name never becomes a path as it is (Windows forbids `:`): `to_path` turns
`seo:x/y.md` into `@seo/x/y.md`, which no workspace name can start with.
"""
from __future__ import annotations

import re

PACK_NAME = r"[a-z][a-z0-9-]{0,38}[a-z0-9]"
NAME_RE = re.compile(rf"\A{PACK_NAME}\Z")
_REF = re.compile(rf"\A({PACK_NAME}):(.+)\Z", re.S)
RESERVED = frozenset({
    "personas", "templates", "destinations", "library", "reviewers", "writers", "judges", "rubrics", "illustrators",
    "workspace", "org", "product", "builtin", "starter", "local", "dockitchen", "packs", "pack",
    "score", "loop", "review", "none", "http", "https", "file", "ssh", "git",
})


def problem(name: str) -> str | None:
    """Why `name` can't be a pack's name, or None."""
    if not isinstance(name, str) or not NAME_RE.match(name):
        return (f"pack name {name!r}: 2-40 lowercase letters, digits and dashes, starting with a letter and not "
                "ending with a dash")
    if "--" in name:
        return f"pack name {name!r}: no double dash"
    if name in RESERVED:
        return f"pack name {name!r} is reserved"
    return None


def split(ref: str) -> tuple[str | None, str]:
    """(pack, rest) for `<pack>:<rest>`, else (None, ref)."""
    m = _REF.match(str(ref))
    if m and m.group(1) not in RESERVED:
        return m.group(1), m.group(2)
    return None, str(ref)


def pack_of(ref: str) -> str | None:
    return split(ref)[0]


def join(pack: str | None, rest: str) -> str:
    return f"{pack}:{rest}" if pack else rest


def qualify(name: str, group: str) -> str:
    """A persona ref from a name in a list: `skeptic` -> `reviewers/skeptic`, `seo:seo-editor` ->
    `seo:reviewers/seo-editor`; a name that already has its group keeps it."""
    pack, rest = split(name)
    return join(pack, rest if "/" in rest else f"{group}/{rest}")


def short(ref: str) -> str:
    """A persona's short name, safe as a file name and as an MCP reviewer name: `reviewers/skeptic` -> `skeptic`,
    `seo:reviewers/seo-editor` -> `seo.seo-editor` (a review's file and its points carry it)."""
    pack, rest = split(ref)
    name = rest.split("/", 1)[1] if "/" in rest else rest
    return f"{pack}.{name}" if pack else name


def to_path(rel: str) -> str:
    """The relative path that stores `rel` in a snapshot: `seo:x.md` -> `@seo/x.md`; a bare rel is unchanged."""
    pack, rest = split(rel)
    return f"@{pack}/{rest}" if pack else rel


def from_path(rel: str) -> str:
    """to_path, reversed."""
    if rel.startswith("@") and "/" in rel:
        pack, rest = rel[1:].split("/", 1)
        if not problem(pack):
            return f"{pack}:{rest}"
    return rel
