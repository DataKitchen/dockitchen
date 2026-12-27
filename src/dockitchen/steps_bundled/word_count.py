"""Bundled step `word-count`: log the word count of the target's scope (a section or subsection for a heading, the
element itself otherwise) or of the whole document. The document is returned unchanged."""
from __future__ import annotations

from dockitchen import step_api
from dockitchen.engine.document import Document

MANIFEST = {
    "name": "word-count", "api_version": step_api.API_VERSION, "kind": "step",
    "description": "Log the word count of the target's scope, or of the whole document. The text is unchanged.",
    "command": ["{python}", "-m", "dockitchen.steps_bundled.word_count"],
    "files": ["word_count.py"], "timeout": 60, "reproducible": True, "_path": __file__,
}


def count(text: str, target: str | None) -> tuple[int, str]:
    doc = Document.parse(text)
    if target:
        e = doc.get(target)
        ids = doc.scope_ids("section" if e.level == 2 else "subsection", target) if e.kind == "heading" else [target]
    else:
        ids = doc.ids()
    return sum(len(doc.get(i).text.split()) for i in ids if i), target or "the document"


def step(text: str, ctx: step_api.StepContext) -> str:
    words, where = count(text, ctx.target)
    ctx.log(f"{words} words in {where}")
    return text


if __name__ == "__main__":
    step_api.run(step)
