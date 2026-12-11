"""Audiences and legacy kinds: what the workspace file says a document is written for, and how a document made
before templates is labeled (docs/reference/workspace-file.md, `audiences` and `legacy_kinds`).

An audience is named in the workspace file with its rules:

    audiences:
      <name>:
        seed: '<regex>'           # a seed matching it is written for this audience
        match: {<field>: <value>} # a template kind or a destination's settings with any of these fields marks it
        name_prefix: <prefix>     # a destination named with this prefix is for it
        reviewers: [<reviewer>]   # reviewers who join the panel only for this audience

`legacy_kinds.flags` names more seed regexes, `legacy_kinds.rows` maps flags to a label and a publish target, and
`legacy_kinds.published` maps a publish record (site, kind) to a template (template_cli, backfill). Every
regex is compiled case-insensitive. With neither key (or outside a workspace) a document has no audience and its
legacy kind is {"label": "Document", "target": ""}.
"""
from __future__ import annotations

import re

from dockitchen.workspace import FILE, WorkspaceError, current

FALLBACK_ROW = {"label": "Document", "target": ""}


def _audiences() -> dict:
    s = current()
    out = dict(s.audiences) if s is not None else {}
    for name, rules in out.items():
        if not isinstance(rules, dict):
            raise WorkspaceError(f"{FILE}: audiences.{name} must be a mapping, got {rules!r}")
    return out


def _legacy() -> dict:
    s = current()
    return dict(s.legacy_kinds) if s is not None else {}


def _search(pattern, text: str, where: str) -> bool:
    if not pattern:
        return False
    try:
        return bool(re.search(str(pattern), text or "", re.I))
    except re.error as e:
        raise WorkspaceError(f"{FILE}: {where} is not a valid regex: {e}") from None


def for_seed(seed: str) -> list[str]:
    """The audiences whose `seed` regex matches the seed, in the workspace file's order."""
    return [name for name, rules in _audiences().items()
            if _search(rules.get("seed"), seed, f"audiences.{name}.seed")]


def _matches(match, fields: dict) -> bool:
    return isinstance(match, dict) and any(k in fields and fields[k] == v for k, v in match.items())


def for_kind(kind: dict) -> list[str]:
    """The audiences a template's `kind` marks: any field of an audience's `match` equal to the kind's."""
    kind = kind or {}
    return [name for name, rules in _audiences().items() if _matches(rules.get("match"), kind)]


def for_destination(name: str) -> list[str]:
    """The audiences of a destination: its settings match an audience's `match`, or its name starts with the
    audience's `name_prefix`. Raises TemplateError for a destination that can't be loaded."""
    auds = _audiences()
    if not auds:
        return []
    from dockitchen.engine.templates_lib import load_destination
    settings = load_destination(name).get("settings") or {}
    return [a for a, rules in auds.items()
            if _matches(rules.get("match"), settings)
            or (rules.get("name_prefix") and name.startswith(str(rules["name_prefix"])))]


def flags_for_seed(seed: str) -> set[str]:
    """The seed's audiences plus the `legacy_kinds.flags` whose regex matches it."""
    flags = _legacy().get("flags") or {}
    if not isinstance(flags, dict):
        raise WorkspaceError(f"{FILE}: legacy_kinds.flags must map a flag to a regex, got {flags!r}")
    return set(for_seed(seed)) | {f for f, rx in flags.items() if _search(rx, seed, f"legacy_kinds.flags.{f}")}


def legacy_kinds() -> dict:
    """The workspace's `legacy_kinds` map ({} outside a workspace)."""
    return _legacy()


def legacy_row(seed: str, extra_flags=()) -> dict:
    """{label, target}: the first `legacy_kinds.rows` row whose `when` flags all hold for the seed (plus
    `extra_flags`), else Document."""
    rows = _legacy().get("rows") or []
    if not isinstance(rows, list):
        raise WorkspaceError(f"{FILE}: legacy_kinds.rows must be a list, got {rows!r}")
    flags = flags_for_seed(seed) | set(extra_flags)
    for row in rows:
        if not isinstance(row, dict):
            raise WorkspaceError(f"{FILE}: a legacy_kinds row must be a mapping, got {row!r}")
        if set(row.get("when") or []) <= flags:
            return {"label": str(row.get("label") or FALLBACK_ROW["label"]), "target": str(row.get("target") or "")}
    return dict(FALLBACK_ROW)


def _audience_reviewers() -> dict[str, list[str]]:
    return {name: list(rules.get("reviewers") or []) for name, rules in _audiences().items()}


def filter_panel(reviewers: list[str], audiences: list[str]) -> list[str]:
    """`reviewers` in order, less those that belong only to audiences the document is not written for."""
    by = _audience_reviewers()
    keep = {r for a in audiences for r in by.get(a, [])}
    only = {r for rs in by.values() for r in rs} - keep
    return [r for r in reviewers if r not in only]


def add_reviewers(panel: list[str], audiences: list[str]) -> list[str]:
    """`panel` plus each audience's reviewers not already on it, in order."""
    out = list(panel)
    by = _audience_reviewers()
    for a in audiences:
        for r in by.get(a, []):
            if r not in out:
                out.append(r)
    return out
