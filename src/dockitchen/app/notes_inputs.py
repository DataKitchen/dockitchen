"""Which of a template's inputs hold a document's title and its notes (Step 2.6, plan B17).

The New document page (`/new`) and a document's Notes view show two fields, a working title and the notes. Both map
them onto the template's inputs the same way, through `title_and_notes_keys`:

- the title is the template's first input;
- the notes are the input keyed `brief` when there is one, else the first other input of type `text`.

A template with no input for the notes gives `None`; the caller refuses it with a plain message.
"""
from __future__ import annotations


def title_and_notes_keys(template: dict) -> tuple[str | None, str | None]:
    """The input keys for the title and the notes in a loaded template (`templates_lib.load`)."""
    inputs = [i for i in (template.get("inputs") or []) if isinstance(i, dict) and i.get("key")]
    if not inputs:
        return None, None
    title = inputs[0]["key"]
    rest = inputs[1:]
    for i in rest:
        if i["key"] == "brief":
            return title, "brief"
    for i in rest:
        if i.get("type", "line") == "text":
            return title, i["key"]
    return title, None
