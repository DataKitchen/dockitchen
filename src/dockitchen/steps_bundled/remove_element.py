"""Bundled step `remove-element`: remove the target element (a paragraph, heading or image) from the document."""
from __future__ import annotations

from dockitchen import step_api
from dockitchen.engine.document import Document

MANIFEST = {
    "name": "remove-element", "api_version": step_api.API_VERSION, "kind": "step",
    "description": "Remove the target element (a paragraph, heading or image) from the document.",
    "command": ["{python}", "-m", "dockitchen.steps_bundled.remove_element"],
    "files": ["remove_element.py"], "timeout": 60, "reproducible": True, "_path": __file__,
}


def step(text: str, ctx: step_api.StepContext) -> str:
    if not ctx.target:
        raise step_api.Refused("remove-element needs a target")
    doc = Document.parse(text)
    el = doc.get(ctx.target)                    # KeyError names the id when it is gone
    doc.elements = [e for e in doc.elements if e.id != ctx.target]
    ctx.log(f"removed {ctx.target}: {el.text[:80]}")
    return doc.render()


if __name__ == "__main__":
    step_api.run(step)
