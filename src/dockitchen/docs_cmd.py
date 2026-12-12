"""`dockitchen docs [--json]`: the workspace's documents, one line each (Step 2.4, Design call 14).

    <name>  <template>  main <step>  current <step>[  published <targets>][  claimed by <who>]

`main` is the shared version's step, `current` this person's; `published` the targets the document's published.json
names (a version's publish, `<target>@<version>`, counts as its target). Read-only: nothing is written, not even a
missing current.md. With --json: `documents: [{name, template, main, current, published, claimed_by}]`.
"""
from __future__ import annotations

import argparse

from dockitchen import jsonout


def _template(doc: str) -> str | None:
    from dockitchen.engine import templates_lib as tl
    try:
        snap = tl.read_snapshot(doc)
    except Exception:  # noqa: BLE001 - a broken snapshot must not stop a list
        return None
    return snap.name if snap is not None and snap.name else None


def _published(doc: str) -> list[str]:
    from dockitchen.engine.cli import _published_json
    return sorted({str(k).split("@", 1)[0] for k in _published_json(doc)})


def documents() -> list[dict]:
    """One row per document in the documents folder, by name."""
    from dockitchen.engine import heads
    from dockitchen.engine.steps import get_current
    from dockitchen.engine.template_cli import _docs
    return [{"name": doc, "template": _template(doc), "main": heads.main(doc), "current": get_current(doc),
             "published": _published(doc), "claimed_by": None} for doc in _docs()]


def line(row: dict) -> str:
    out = f"{row['name']}  {row['template'] or '(no template)'}  main {row['main']}  current {row['current']}"
    if row["published"]:
        out += f"  published {', '.join(row['published'])}"
    if row["claimed_by"]:
        out += f"  claimed by {row['claimed_by']}"
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dockitchen docs", description="List the workspace's documents.")
    ap.parse_args(argv)
    rows = documents()
    for row in rows:
        print(line(row))
    if not rows:
        print("no documents yet: dockitchen new <doc> --template <name>")
    jsonout.put(documents=rows)
    return 0
