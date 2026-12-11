"""A person's working copy of a document: `current.md`, `current.html`, `current.files.json` and `graph.md`.

They are generated from the recipe, the runs and the person's own current step (`steps.get_current`), so they are not
in git (0.0.6: `migrate`'s `untrack_generated` takes them out, and the workspace's `.gitignore` names them). Every
command that changes a document rewrites them (`cli._refresh`); a fresh clone has none, so every command on a document
first calls `ensure`, which writes the missing ones.

What every machine shows (the canvas, the Library card and its word count, the publish description, the template
proposal, the Google Doc export) never reads these files: it reads `main` (`heads.main_text`).
"""
from __future__ import annotations

import sys
from pathlib import Path

from dockitchen.engine.config import doc_paths

GENERATED = ("current.md", "current.html", "current.files.json", "graph.md")


def ensure(doc: str) -> Path:
    """Write whichever of the four files is missing, from this person's current step; return current.md's path.
    An existing current.md is never overwritten (a hand edit stays; `cli._refresh` warns about it)."""
    from dockitchen.engine import cli, heads, store
    from dockitchen.engine.steps import get_current
    p = doc_paths(doc)
    if not p.graph_md.exists():
        try:
            cli._write_graph(doc)
        except cli.BadInput as e:
            print(f"warning: graph.md not written: {e}", file=sys.stderr)
    if not p.current_md.exists():
        cli._write_current(doc)          # writes current.html and current.files.json too
    elif not ((p.root / "current.html").exists() and (p.root / "current.files.json").exists()):
        shown = heads.shown_step(doc, get_current(doc))
        run = store.latest_run(doc, shown) if shown != heads.SEED else None
        cli._write_page(doc, (run / "document.md").read_text() if run is not None else "", shown)
    return p.current_md
