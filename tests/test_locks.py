import yaml

from dockitchen.engine.config import doc_paths
from dockitchen.engine.document import Document
from dockitchen.engine.locks import Locks, load_locks, numbers_in, quoted_phrases, seed_locks

DOC = """<!-- t -->
# Venture-funded open source comes with an expiration date

<!-- h:intro -->
## Intro

<!-- p:p1 -->
Boomi paid $64.5 million on October 19, 2026 ([source](https://example.com/post)). The CEO said "the product continues and your service runs" in 2,021 words or less.
"""


def test_seed_locks_collects_urls_numbers_quotes_and_title():
    lk = seed_locks(Document.parse(DOC))
    assert lk.thesis == "Venture-funded open source comes with an expiration date"
    assert "https://example.com/post" in lk.must_keep
    assert "$64.5 million" in lk.must_keep
    assert "October 19, 2026" in lk.must_keep
    assert "the product continues and your service runs" in lk.must_keep
    assert lk.no_new_numbers is True and lk.words is None
    assert not any("example.com" in m and m != "https://example.com/post" for m in lk.must_keep)


def test_numbers_in_normalises_money_and_dates():
    got = numbers_in("Paid $64.5 million on October 19, 2026, with 2,021 users and 37% growth.")
    assert {"$64.5 million", "October 19, 2026", "2,021", "37%"} <= got
    assert "2026" not in got


def test_quoted_phrases_straight_and_curly():
    assert quoted_phrases('He said "one two" and “three four five”.') == [
        "one two", "three four five"]


def test_load_locks_reads_yaml_and_missing_is_none(tmp_doc):
    assert load_locks(tmp_doc) is None
    (doc_paths(tmp_doc).recipe / "locks.yaml").write_text(yaml.safe_dump(
        {"thesis": "T", "must_keep": ["a"], "no_new_numbers": True, "words": [900, 1300]}))
    assert load_locks(tmp_doc) == Locks("T", ["a"], True, (900, 1300))
