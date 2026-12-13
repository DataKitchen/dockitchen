"""`dockitchen docs [--json]`: the workspace's documents, one line each (Step 2.4, Design call 14).

    <name>  <template>  main <step>  current <step>[  published <targets>][  claimed by <who>]

`main` is the shared version's step, `current` this person's; `published` the targets the document's published.json
names (a version's publish, `<target>@<version>`, counts as its target); `claimed by` who holds an unexpired claim
(`dockitchen claim`). Read-only: nothing is written, not even a
missing current.md. A document whose files cannot be read is still listed, with what could be read, and a warning
(its row's `error` says why). With --json: `documents: [{name, template, main, current, published, claimed_by
[, error]}]`.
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
    recs = _published_json(doc)
    return sorted({str(k).split("@", 1)[0] for k in recs}) if isinstance(recs, dict) else []


def _row(doc: str) -> dict:
    """The document's row; a file that cannot be read leaves its field null and says why in `error` (and a warning)."""
    from dockitchen.engine import heads
    from dockitchen.engine.steps import get_current
    from dockitchen import claims
    row = {"name": doc, "template": _template(doc), "main": None, "current": None, "published": _published(doc),
           "claimed_by": claims.holder(doc)}
    for key, read in (("main", heads.main), ("current", get_current)):
        try:
            row[key] = read(doc)
        except Exception as e:  # noqa: BLE001 - one broken document must not hide the others
            if "error" not in row:
                row["error"] = f"{key}: {type(e).__name__}: {' '.join(str(e).split())}"
                jsonout.warn(f"{doc}: cannot read its {row['error']}")
    return row


def documents() -> list[dict]:
    """One row per document in the documents folder, by name."""
    from dockitchen.engine.template_cli import _docs
    return [_row(doc) for doc in _docs()]


def line(row: dict) -> str:
    out = (f"{row['name']}  {row['template'] or '(no template)'}  main {row['main'] or '?'}  "
           f"current {row['current'] or '?'}")
    if row["published"]:
        out += f"  published {', '.join(row['published'])}"
    if row["claimed_by"]:
        out += f"  claimed by {row['claimed_by']}"
    if row.get("error"):
        out += "  (unreadable: see the warning)"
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
