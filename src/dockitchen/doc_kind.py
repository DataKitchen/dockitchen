"""What kind of document a Writer seed describes (2026-12-01). One place for the rule, used by the review panel
(audience reviewers), the canvas Publish oval (suggested target) and the DocKitchen Library (card label).

The rules are the workspace's: `audiences` say who a seed is written for, `legacy_kinds` label a document made before
templates (dockitchen.audiences)."""
from __future__ import annotations

from dockitchen import audiences


def is_answer(seed: str) -> bool:
    return "answer" in audiences.flags_for_seed(seed)


def label(seed: str) -> str:
    """Library card label: the first `legacy_kinds` row the seed matches, else Document."""
    return audiences.legacy_row(seed)["label"]


def publish_target(seed: str) -> str:
    """The Publish oval's suggested target: the first `legacy_kinds` row's target, else none."""
    return audiences.legacy_row(seed)["target"]


def for_doc(doc: str) -> dict:
    """What kind of document <doc> is (Phase 1): from its template snapshot (recipe/template/) when it has one,
    else the workspace's seed rules. No code path runs the seed rules on a document that has a snapshot: a flag
    regex for links (an answer page's) can match any link map.

    Returns {template, label, version, audiences, is_answer, publish_target, destinations, from}."""
    from dockitchen.engine.config import doc_paths
    from dockitchen.engine.templates_lib import read_snapshot
    snap = read_snapshot(doc)
    if snap is not None:
        dests = snap.destinations
        return {"template": snap.name, "label": snap.label, "version": snap.version, "audiences": snap.audiences,
                "is_answer": snap.kind.get("type") == "answer",
                "publish_target": dests[0]["name"] if dests else "",
                "destinations": [{"name": d["name"], "label": d["label"], "runs": d["runs"]} for d in dests],
                "legacy": snap.legacy, "from": "template"}
    seed_p = doc_paths(doc).seed
    seed = seed_p.read_text() if seed_p.exists() else ""
    row = audiences.legacy_row(seed)
    return {"template": "", "label": row["label"], "version": 0, "audiences": audiences.for_seed(seed),
            "is_answer": is_answer(seed), "publish_target": row["target"], "destinations": [],
            "legacy": False, "from": "seed"}
