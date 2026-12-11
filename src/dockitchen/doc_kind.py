"""What kind of document a Writer seed describes (Chris, 2026-12-01). One place for the rule, used by the review
panel (pharma reviewer), the canvas Publish oval (suggested target) and the DocKitchen Library (card label)."""
from __future__ import annotations

import re

_PHARMA = re.compile(r"audience:\s*`?pharma|\bfor pharma\.datakitchen\.io|pharma\.datakitchen\.io only", re.I)
_ANSWER = re.compile(r"/answers/|\banswer page\b", re.I)


def is_pharma(seed: str) -> bool:
    return bool(_PHARMA.search(seed or ""))


def is_answer(seed: str) -> bool:
    return bool(_ANSWER.search(seed or ""))


def label(seed: str) -> str:
    """Library card label: Blog, Pharma blog, Answer or Pharma answer."""
    return ("Pharma " if is_pharma(seed) else "") + ("answer" if is_answer(seed) else "blog") if is_pharma(seed) else ("Answer" if is_answer(seed) else "Blog")


def publish_target(seed: str) -> str:
    """The Publish oval's suggested target."""
    return ("pharma-" if is_pharma(seed) else "dk-") + ("answer" if is_answer(seed) else "blog")


def for_doc(doc: str) -> dict:
    """What kind of document <doc> is (Phase 1): from its template snapshot (recipe/template/) when it has one,
    else the seed regex above. No code path runs the regex on a document that has a snapshot: `_ANSWER` matches any
    /answers/ link, which a DataKitchen link map contains.

    Returns {template, label, version, is_pharma, is_answer, publish_target, destinations, from}."""
    from dockitchen.engine.config import doc_paths
    from dockitchen.engine.templates_lib import read_snapshot
    snap = read_snapshot(doc)
    if snap is not None:
        dests = snap.destinations
        site = snap.is_pharma
        return {"template": snap.name, "label": snap.label, "version": snap.version, "is_pharma": site,
                "is_answer": snap.kind.get("type") == "answer",
                "publish_target": dests[0]["name"] if dests else "",
                "destinations": [{"name": d["name"], "label": d["label"], "runs": d["runs"]} for d in dests],
                "legacy": snap.legacy, "from": "template"}
    seed_p = doc_paths(doc).seed
    seed = seed_p.read_text() if seed_p.exists() else ""
    return {"template": "", "label": label(seed), "version": 0, "is_pharma": is_pharma(seed),
            "is_answer": is_answer(seed), "publish_target": publish_target(seed), "destinations": [],
            "legacy": False, "from": "seed"}
