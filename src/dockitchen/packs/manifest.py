"""`dockitchen.pack.yaml`: a pack's name, summary, licence, maintainer, tags, the DocKitchen it needs, and its contents.

    format: 1
    name: seo
    summary: An SEO reviewer and a search-friendly post template.
    licence: CC-BY-4.0
    maintainer: your-handle          # a git handle
    tags: [seo, marketing]
    requires: dockitchen >=0.7
    contents:
      reviewers: [seo-editor]
      templates: [seo-post]

The schema is pack.schema.json (published as docs/reference/schemas/pack.schema.json). `format` is 1; a newer format
is refused with what to do. `requires` may only name dockitchen: a pack can't require another pack.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

from . import names

FILE = "dockitchen.pack.yaml"
FORMAT = 1
SCHEMA = Path(__file__).with_name("pack.schema.json")
# {1,9}: int() refuses a number of more than 4300 digits (ValueError)
_REQUIRES = re.compile(r"\A\s*dockitchen\s*>=\s*(\d{1,9})\.(\d{1,9})(?:\.(\d{1,9}))?\s*\Z")


def schema() -> dict:
    return json.loads(SCHEMA.read_text(encoding="utf-8"))


def parse(text: str, installed: str | None = None) -> tuple[dict | None, list[str]]:
    """(the pack file's data, every problem). Data is None when it can't be read at all. `installed`: the running
    DocKitchen version to hold `requires` against (None: don't)."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        return None, [f"{FILE}: YAML does not parse: {str(e).splitlines()[0]}"]
    if not isinstance(data, dict):
        return None, [f"{FILE}: not a mapping"]
    fmt = data.get("format")
    if fmt is None:
        return data, [f"{FILE}: add format: {FORMAT}"]
    if isinstance(fmt, int) and not isinstance(fmt, bool) and fmt > FORMAT:
        return data, [f"{FILE}: format {fmt} is newer than this DocKitchen reads ({FORMAT}); upgrade DocKitchen"]
    from dockitchen.engine.templates_lib import check_schema
    out = [f"{FILE}: {e.removeprefix('template: ')}" for e in check_schema(data, schema())]
    name = data.get("name")
    if isinstance(name, str) and (why := names.problem(name)):
        out.append(f"{FILE}: {why}")
    req = data.get("requires")
    if isinstance(req, str):
        out += [f"{FILE}: {p}" for p in requires_problems(req, installed)]
    return data, out


def requires_problems(spec: str, installed: str | None = None) -> list[str]:
    """`requires: dockitchen >=X.Y[.Z]` only; held against `installed` when given."""
    m = _REQUIRES.match(spec)
    if not m:
        if not spec.strip().lower().startswith("dockitchen"):
            return [f"requires: {spec!r}: a pack can only require dockitchen (packs have no dependencies)"]
        return [f"requires: {spec!r}: write it as dockitchen >=X.Y"]
    if installed is None:
        return []
    want = tuple(int(x or 0) for x in m.groups())
    h = re.match(r"(\d+)\.(\d+)\.(\d+)", installed)
    have = tuple(int(x) for x in h.groups()) if h else None
    if have is not None and have < want:
        return [f"requires: the pack needs dockitchen >={'.'.join(map(str, want))}; this is {installed}"]
    return []


def read(root: str | Path, installed: str | None = None) -> dict:
    """The pack file of a pack folder, checked; PackError with every problem."""
    from . import PackError
    f = Path(root) / FILE
    if not f.is_file():
        raise PackError(f"{root}: no {FILE}")
    data, problems = parse(f.read_text(encoding="utf-8"), installed)
    if problems or data is None:
        raise PackError("; ".join(problems))
    return data
