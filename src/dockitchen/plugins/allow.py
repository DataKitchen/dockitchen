"""Which installed plugins a server runs (0.7 P2): the server config's `plugins: allow: [...]`.

On a server, installing a package is not enough: an entry point runs only when its name is on the allowlist, and one
that is not is never imported (`dockitchen plugins` lists it as blocked, with the reason). On a laptop every installed
plugin runs, as any pip package does. Built-ins always run; a workspace's or org pack's own `plugins:` code follows
`code_approval` (trust.py), as other workspace code does.

An entry is a plugin name, optionally followed by a version range on its package's version: `ghost`, or
`ghost>=0.2,<1`. A range is clauses joined by commas, each an operator (`>=`, `<=`, `==`, `!=`, `>`, `<`; none means
`==`) and a release number (`1`, `0.2`, `1.4.0`); a package version is compared on its release numbers only (`0.3rc1`
counts as `0.3`).

The server puts its allowlist in its own environment and every worker's as `DOCKITCHEN_PLUGINS_ALLOW` (a JSON list of
entries; `[]` blocks every installed plugin). That variable is what turns the allowlist on: when it is unset (a laptop,
the CLI in a shell), nothing is blocked. `dockitchen plugins --config <server config>` shows what that server would run.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from typing import Any

ENV = "DOCKITCHEN_PLUGINS_ALLOW"
_ENTRY = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(.*?)\s*$")
_CLAUSE = re.compile(r"^\s*(>=|<=|==|!=|>|<)?\s*(\d+(?:\.\d+)*)\s*$")
_OPS = {">=": "__ge__", "<=": "__le__", "==": "__eq__", "!=": "__ne__", ">": "__gt__", "<": "__lt__"}
HOW = "add it to plugins: allow: in the server config and restart"


def parse_entry(entry: Any) -> tuple[str, str]:
    """(name, range) of one allowlist entry; range is "" when the entry names no version. ValueError says what is
    wrong."""
    if not isinstance(entry, str) or not entry.strip():
        raise ValueError(f"plugins.allow entry {entry!r} must be a plugin name, such as ghost or \"ghost>=0.2,<1\"")
    m = _ENTRY.match(entry)
    if not m:
        raise ValueError(f"plugins.allow entry {entry!r} must start with a plugin name, such as ghost")
    name, spec = m.group(1), m.group(2)
    if spec and not all(_CLAUSE.match(c) for c in spec.split(",")):
        raise ValueError(f"plugins.allow entry {entry!r}: {spec!r} is not a version range such as \">=0.2,<1\"")
    return name, spec


def from_config(raw: Any) -> tuple[str, ...] | None:
    """The server config's `plugins:` checked when the config loads: None when absent, else the allowlist entries as
    written (each checked, no name twice). `plugins: {allow: []}` and `plugins: {}` allow nothing installed."""
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ValueError("plugins: must be a mapping with one key, allow: a list of plugin names")
    unknown = set(raw) - {"allow"}
    if unknown:
        raise ValueError(f"plugins: unknown keys {sorted(unknown, key=str)}; the only key is allow")
    allow = raw.get("allow")
    if allow is None:
        allow = []
    if isinstance(allow, str) or not isinstance(allow, (list, tuple)):
        raise ValueError("plugins.allow must be a list of plugin names, such as [ghost, \"wordpress>=1,<2\"]")
    seen: set[str] = set()
    for entry in allow:
        name, _ = parse_entry(entry)
        if name in seen:
            raise ValueError(f"plugins.allow names {name} twice; give it once (with a range if you want one)")
        seen.add(name)
    return tuple(str(e).strip() for e in allow)


def env_value(entries: tuple[str, ...] | None) -> str | None:
    """What the server sets `DOCKITCHEN_PLUGINS_ALLOW` to: a JSON list, or None (unset: no allowlist)."""
    return None if entries is None else json.dumps(list(entries))


def active(environ: Mapping[str, str] = os.environ) -> dict[str, str] | None:
    """The allowlist in force, {name: range}, or None when there is none (the variable is unset). A value that is not
    a JSON list of good entries allows nothing: the server wrote it, so a broken one fails closed."""
    raw = environ.get(ENV)
    if raw is None:
        return None
    try:
        entries = json.loads(raw)
        if not isinstance(entries, list):
            return {}
        return dict(parse_entry(e) for e in entries)
    except (ValueError, TypeError):
        return {}


def _release(version: str) -> tuple[int, ...] | None:
    m = re.match(r"^\s*v?(\d+(?:\.\d+)*)", str(version or ""))
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def _cmp(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    n = max(len(a), len(b))
    a, b = a + (0,) * (n - len(a)), b + (0,) * (n - len(b))
    return (a > b) - (a < b)


def version_accepts(spec: str, version: str) -> bool:
    """Does the range `spec` (parse_entry says it is well formed) include package version `version`? An empty range
    accepts any version; a version with no release number is accepted by none."""
    if not spec:
        return True
    have = _release(version)
    if have is None:
        return False
    for clause in spec.split(","):
        op, want = _CLAUSE.match(clause).groups()
        if not getattr(_cmp(have, tuple(int(x) for x in want.split("."))), _OPS[op or "=="])(0):
            return False
    return True


def refusal(name: str, version: str | None, environ: Mapping[str, str] = os.environ) -> str | None:
    """Why an installed plugin `name` (its package at `version`) may not run here, or None when it may. Asked before
    the entry point is imported (with its entry-point name) and again after (with the NAME its module declares)."""
    allowed = active(environ)
    if allowed is None:
        return None
    if name not in allowed:
        return f"installed but not allowed on this server (plugins.allow does not name {name}); {HOW}"
    spec = allowed[name]
    if not version_accepts(spec, version or ""):
        return (f"version {version or 'unknown'} is outside plugins.allow's range for {name} ({spec}); install a "
                f"version in the range, or change the range in the server config and restart")
    return None


def why(source: str, environ: Mapping[str, str] = os.environ) -> str:
    """Why a plugin that won may run, for `dockitchen plugins`: its source decides."""
    head = source.split(":", 1)[0]
    if head == "bundled":
        return "built in"
    if head == "entry-point":
        allowed = active(environ)
        if allowed is None:
            return "installed; no server allowlist here, so every installed plugin runs"
        return "named in plugins.allow"
    if head in ("workspace", "pack", "publishers"):
        whose = "org pack code" if head == "pack" else "workspace code"
        if environ.get("DOCKITCHEN_TRUST") == "all":
            return f"{whose}; runs without approval, as code_approval: off says"
        return f"{whose}; runs once a person approves it, as code_approval: ask says"
    return ""
