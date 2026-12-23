"""The paragraph diff (0.6.1, engine/paradiff.py): pair by id, then by text; changed, added, deleted, moved; tables, code
blocks and images as whole blocks."""
from dockitchen.engine.document import Document
from dockitchen.engine.paradiff import changes, diff

OLD = """<!-- t -->
# Title

<!-- p:p1 -->
One fish.

<!-- p:p2 -->
Two fish.

<!-- p:p3 -->
Red fish.

<!-- p:p4 -->
| a | b |
| - | - |
| 1 | 2 |

<!-- p:p5 -->
![A cat](images/out/cat.png)
"""


def d(text: str) -> Document:
    return Document.parse(text)


def kinds(entries):
    return [(e["para"], e["kind"]) for e in entries]


def test_same_document_has_no_changes():
    assert changes(d(OLD), d(OLD)) == []
    assert all(e["kind"] == "same" for e in diff(d(OLD), d(OLD)))


def test_changed_added_deleted():
    new = OLD.replace("Two fish.", "Two blue fish.").replace("<!-- p:p3 -->\nRed fish.\n\n", "") \
        + "\n<!-- p:p6 -->\nNew one.\n"
    out = changes(d(OLD), d(new))
    assert kinds(out) == [("p2", "changed"), ("p3", "deleted"), ("p6", "added")]
    ch = out[0]
    assert ch["old"] == "Two fish." and ch["new"] == "Two blue fish." and ch["block"] == "text"
    gone = out[1]
    assert gone["old"] == "Red fish." and gone["new"] is None and gone["after"] == "p2"


def test_deleted_first_paragraph_anchors_on_title_and_two_in_a_row_chain():
    new = OLD.replace("<!-- p:p1 -->\nOne fish.\n\n<!-- p:p2 -->\nTwo fish.\n\n", "")
    out = changes(d(OLD), d(new))
    assert kinds(out) == [("p1", "deleted"), ("p2", "deleted")]
    assert out[0]["after"] == "t" and out[1]["after"] == "old:p1"


def test_pairs_by_text_when_the_marker_is_gone():
    new = OLD.replace("<!-- p:p2 -->\nTwo fish.", "<!-- p:p9 -->\nTwo fish.")
    assert changes(d(OLD), d(new)) == []
    new = OLD.replace("<!-- p:p2 -->\nTwo fish.", "<!-- p:p9 -->\nTwo small fish.")
    out = changes(d(OLD), d(new))
    assert kinds(out) == [("p9", "changed")] and out[0]["old_id"] == "p2"


def test_moved():
    new = OLD.replace("<!-- p:p1 -->\nOne fish.\n\n", "").replace("<!-- p:p3 -->\nRed fish.\n",
                                                                  "<!-- p:p3 -->\nRed fish.\n\n<!-- p:p1 -->\nOne fish.\n")
    out = changes(d(OLD), d(new))
    assert kinds(out) == [("p1", "moved")]
    assert out[0]["after"] == "t"


def test_table_and_image_are_whole_blocks():
    new = OLD.replace("| 1 | 2 |", "| 1 | 3 |").replace("images/out/cat.png", "images/out/dog.png")
    out = changes(d(OLD), d(new))
    assert kinds(out) == [("p4", "changed"), ("p5", "changed")]
    assert out[0]["block"] == "table" and "| 1 | 2 |" in out[0]["old"]
    assert out[1]["block"] == "image" and out[1]["old"] == "![A cat](images/out/cat.png)"


def test_code_block():
    old = "<!-- t -->\n# T\n\n<!-- p:p1 -->\n```\nx = 1\n```\n"
    out = changes(d(old), d(old.replace("x = 1", "x = 2")))
    assert out[0]["block"] == "code"


def test_first_draft_from_nothing_is_all_added():
    out = changes(Document.parse(""), d(OLD))
    assert {e["kind"] for e in out} == {"added"}
