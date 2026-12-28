"""Bundled step `hero-placeholder` (0.5.2): put an `img:hero` placeholder directly under the title, where the templates
put the hero, so Make image can then replace it. A document that already has `img:hero` is left as it is."""
from __future__ import annotations

from dockitchen import step_api
from dockitchen.engine.document import Document, Element, ImageRef

MANIFEST = {
    "name": "hero-placeholder", "api_version": step_api.API_VERSION, "kind": "step",
    "description": "Put an img:hero placeholder under the title (where the templates put the hero).",
    "command": ["{python}", "-m", "dockitchen.steps_bundled.hero_placeholder"],
    "files": ["hero_placeholder.py"], "timeout": 60, "reproducible": True, "_path": __file__,
}
HERO = "img:hero"


def step(text: str, ctx: step_api.StepContext) -> str:
    doc = Document.parse(text)
    if HERO in doc.ids():
        ctx.log(f"{HERO} is already in the document")
        return text
    at = next((i + 1 for i, e in enumerate(doc.elements) if e.kind == "title"), 0)
    alt = " ".join((ctx.note or "").split())[:200] or "Hero image"
    doc.elements.insert(at, Element(HERO, "image", None, "", ImageRef("pending", alt, "", True)))
    ctx.log(f"put an {HERO} placeholder {'under the title' if at else 'at the top'}")
    return doc.render()


if __name__ == "__main__":
    step_api.run(step)
