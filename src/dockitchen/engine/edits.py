"""Batch edits (0.7): one `edit` step that changes several paragraphs or images, with no model call.

A batch edit step has `scope: paragraphs`, `target:` its targets joined by commas (`p3,p7,img:hero`), and a YAML body:

    edits:
    - {target: p3, scope: paragraph, base: <sha of p3 as edited>, text: "the new text"}
    - {target: img:hero, scope: image, base: <sha>, text: "![...](...)"}

Each entry is one ordinary single-target edit (the same `scope`, `base` and text rules as an `edit` step of that
target); the step's own `base:` is a hash of the entries' bases. `dockitchen add <doc> edit --scope paragraphs` takes
`edits: [{target, text}, ...]` and fills in each entry's scope and base from the parent's document. A single-target
edit step never has this form, so an old step replays and renders as it always did.
"""
from __future__ import annotations

import hashlib
import re
from typing import Callable

import yaml

from dockitchen.engine.memo import safe_load

SCOPE = "paragraphs"
MAX = 50
TARGET = re.compile(r"p\d+|img:[^,\s]+")
TARGETS = re.compile(rf"(?:{TARGET.pattern})(?:,(?:{TARGET.pattern}))*")
_SUB = re.compile(r"(img:.+)\.(caption|alt)")


def element_key(target: str) -> str:
    """The element an entry changes: `img:x.caption` and `img:x` are the same image."""
    m = _SUB.fullmatch(target)
    return m.group(1) if m else target


def scope_of(target: str) -> str:
    """An entry's scope, as the MCP `edit` picks it: a named image's (or its caption's) is image, else paragraph."""
    return "image" if target.startswith("img:") else "paragraph"


def entries(body: str) -> list[dict]:
    """The entries of a batch edit step's body (or of the `edits:` file `add` takes): [{target, scope?, base?, text}]."""
    data = safe_load(body or "") or {}
    raw = data.get("edits") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise ValueError("a batch edit needs `edits:`, a list of {target, text}")
    out = []
    for i, e in enumerate(raw):
        if not isinstance(e, dict) or not isinstance(e.get("target"), str) or not isinstance(e.get("text"), str):
            raise ValueError(f"edits[{i}]: needs a target and a text")
        out.append({k: str(e[k]) for k in ("target", "scope", "base", "text") if e.get(k) is not None})
    return out


class _Quoted(str):
    """A text value written in YAML's double-quoted style, where every character has an escape."""


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.add_representer(_Quoted, lambda d, v: d.represent_scalar("tag:yaml.org,2002:str", str(v), style='"'))


def dump(items: list[dict]) -> str:
    """The body of a batch edit step. Each text must come back exactly as given, as a single edit's body does: YAML's
    usual style folds some characters (NEL, U+0085, turns into a space), so a text it does not give back unchanged is
    written double-quoted, which escapes every character (0.7.1). A text that round-trips keeps the usual style."""
    keep = [{k: e[k] for k in ("target", "scope", "base", "text") if k in e} for e in items]
    out = yaml.safe_dump({"edits": keep}, sort_keys=False, allow_unicode=True, default_flow_style=False)
    if _texts(out) == [e["text"] for e in keep]:
        return out
    quoted = [{**e, "text": _Quoted(e["text"])} for e in keep]
    out = yaml.dump({"edits": quoted}, Dumper=_Dumper, sort_keys=False, allow_unicode=True, default_flow_style=False)
    if _texts(out) != [e["text"] for e in keep]:
        raise ValueError("a batch edit's text cannot be written so it reads back the same: send it as single edits")
    return out


def _texts(body: str) -> list[str] | None:
    try:
        return [e["text"] for e in entries(body)]
    except ValueError:
        return None


def batch_base(items: list[dict]) -> str:
    """The step's own `base:`: a hash of every entry's target and base."""
    return hashlib.sha256("\n".join(f"{e['target']}:{e['base']}" for e in items).encode()).hexdigest()


def pin(items: list[dict], parent, edit_base: Callable) -> list[dict]:
    """The entries checked against `parent` (the document the step goes after) and pinned: each with its scope, its
    base there, and its text's line ends as a single edit's. ValueError for no entries, too many, a target twice, a target of another kind, or one that is
    not in the document."""
    if not items:
        raise ValueError("a batch edit needs at least one entry")
    if len(items) > MAX:
        raise ValueError(f"a batch edit takes at most {MAX} entries, got {len(items)}: split it")
    seen: dict[str, str] = {}
    out = []
    for e in items:
        t = e["target"]
        if not TARGET.fullmatch(t):
            raise ValueError(f"{t} cannot be in a batch edit: only paragraphs (p3) and images (img:name) can")
        key = element_key(t)
        if key in seen:
            raise ValueError(f"{t} is named twice in the batch" + (f" (as {seen[key]})" if seen[key] != t else ""))
        seen[key] = t
        scope = scope_of(t)
        try:
            base = edit_base(parent, scope, t)
        except (KeyError, ValueError, AttributeError):
            raise ValueError(f"{t} is not in the document") from None
        out.append({"target": t, "scope": scope, "base": base, "text": _lines(e["text"])})
    return out


def _lines(text: str) -> str:
    """An entry's text with its line ends as a single edit's body has them: that body is read from a file in text
    mode, which turns CRLF and a lone CR into LF (0.7.1). A CR kept in the text would come back from the stored document
    as a line break of its own on Windows."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def label(targets: list[str]) -> str:
    """How a canvas box and the history name what a batch edited: "p3, p7, p9", or "5 paragraphs" past three."""
    return ", ".join(targets) if len(targets) <= 3 else f"{len(targets)} paragraphs"


def targets_of(target: str | None) -> list[str]:
    return [t for t in (target or "").split(",") if t]


def readable(body: str) -> str:
    """A batch's body for people: each target, then its new text."""
    try:
        items = entries(body)
    except ValueError:
        return body
    return "\n\n".join(f"**{e['target']}**\n\n{e['text'].strip()}" for e in items)
