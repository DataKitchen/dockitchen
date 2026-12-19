"""Paragraph ids across a Rebuild: they survive only when the model keeps the markers (Step 2.6, Spike A)."""
from dockitchen.engine.document import Document

USED = {f"p{i}" for i in range(1, 6)}
TEXTS = ["First paragraph.", "Second paragraph.", "Third paragraph, rewritten.", "Fourth paragraph.", "Fifth paragraph."]


def _draft(marked: set[int]) -> str:
    blocks = []
    for n, text in enumerate(TEXTS, start=1):
        blocks.append((f"<!-- p:p{n} -->\n" if n in marked else "") + text)
    return "\n\n".join(blocks) + "\n"


def _pairs(doc: Document) -> list[tuple[str, str]]:
    return [(e.id, e.text) for e in doc.elements]


def test_ids_kept_when_markers_kept():
    doc = Document.parse(_draft({1, 2, 3, 4, 5}))
    new = doc.assign_ids(set(USED))
    assert new == {}
    assert _pairs(doc) == [(f"p{n}", t) for n, t in enumerate(TEXTS, start=1)]


def test_ids_reassigned_when_markers_dropped():
    doc = Document.parse(_draft(set()))
    new = doc.assign_ids(set(USED))
    assert doc.ids() == ["p6", "p7", "p8", "p9", "p10"]
    assert new == {f"p{n}": "paragraph" for n in range(6, 11)}
    assert [e.text for e in doc.elements] == TEXTS


def test_partial_markers_only_unmarked_get_new_ids():
    doc = Document.parse(_draft({1, 2}))
    doc.assign_ids(set(USED))
    assert doc.ids() == ["p1", "p2", "p6", "p7", "p8"]
    assert [e.text for e in doc.elements] == TEXTS
