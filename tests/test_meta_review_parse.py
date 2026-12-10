from dockitchen.meta_review import parse_picks


def test_keeps_continuation_lines_and_sub_bullets():
    block = """
1. [buyer 3] Rewrite the Answer.
   Keep it within 40 to 60 words.

2. [editor 1] Fix the referent:
   - replace "it" with "process observability"
   - keep the claim absolute
3. [engineer 2] One line only.
"""
    assert parse_picks(block) == [
        "1. [buyer 3] Rewrite the Answer. Keep it within 40 to 60 words.",
        '2. [editor 1] Fix the referent: replace "it" with "process observability"; keep the claim absolute',
        "3. [engineer 2] One line only.",
    ]


def test_nested_numbered_line_stays_inside_its_point():
    block = "1. [buyer 1] Do two things:\n   1. first\n   2. second\n2. [editor 4] Next."
    assert parse_picks(block) == ["1. [buyer 1] Do two things: 1. first 2. second", "2. [editor 4] Next."]


def test_empty():
    assert parse_picks("") == []
