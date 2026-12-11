from pathlib import Path

import pytest

import dockitchen.engine
from dockitchen.engine.reviews import actionable, parse_points
from engine_helpers import PERSONAS

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)
FILES = [PERSONAS / "reviewers" / n for n in
         ("skeptical-data-engineer.md", "data-leader-buyer.md", "writing-editor.md")]
FILES.append(Path(dockitchen.engine.__file__).parent / "templates/review.md")


def test_parse_tagged_points():
    pts = parse_points('1. [high] "foo bar" is wrong.\n\n2. [low] "baz" is fine.', "editor")
    assert [p.severity for p in pts] == ["high", "low"]
    assert pts[0].quote == "foo bar" and pts[0].reviewer == "editor"
    assert [p.number for p in pts] == [1, 2]
    assert pts[0].text == '"foo bar" is wrong.'


def test_untagged_point_is_medium():
    pts = parse_points('1. "foo" is vague.', "x")
    assert pts[0].severity == "medium" and pts[0].text == '"foo" is vague.'


def test_case_insensitive_and_spacing():
    pts = parse_points('1. [HIGH]"a" b\n2. [ Low ] "c" d', "x")
    assert [p.severity for p in pts] == ["high", "low"]


def test_no_changes_needed_is_empty():
    assert parse_points("No changes needed.", "x") == []
    assert parse_points("  no changes needed  ", "x") == []
    assert parse_points("Looks fine, nothing numbered.", "x") == []


def test_curly_quotes_extracted():
    pts = parse_points("1. [medium] “foo” and \"bar\" drag.", "x")
    assert pts[0].quote == "foo"


def test_no_quote_is_none():
    assert parse_points("1. [low] Needs an example.", "x")[0].quote is None


def test_multiline_point():
    pts = parse_points('1. [high] "a" is\nlong.\n2. [low] "b" x', "x")
    assert pts[0].text == '"a" is\nlong.' and len(pts) == 2


def test_actionable_drops_low():
    pts = parse_points('1. [high] "a" x\n2. [low] "b" y\n3. [medium] "c" z', "x")
    assert [p.number for p in actionable(pts)] == [1, 3]
    assert [p.number for p in actionable(pts, levels=("low",))] == [2]


# -- final review: tolerant point shapes ---------------------------------------

def test_bulleted_review_parses():
    pts = parse_points('- [high] "a" is slow.\n* [low] "b" is fine.\n- "c" untagged.', "x")
    assert [(p.number, p.severity, p.quote) for p in pts] == [
        (1, "high", "a"), (2, "low", "b"), (3, "medium", "c")]
    assert pts[0].text == '"a" is slow.'


def test_bold_severity_tag_is_read():
    pts = parse_points('1. **[high]** "x" is wrong.\n2. *[low]* "y" ok.\n3. [**medium**] "z"', "r")
    assert [p.severity for p in pts] == ["high", "low", "medium"]
    assert pts[0].quote == "x" and pts[0].text == '"x" is wrong.'


def test_paren_and_bold_numbers():
    pts = parse_points('1) [high] "a" x\n**2.** [low] "b" y\n__3.__ "c" z', "r")
    assert [(p.number, p.severity, p.quote) for p in pts] == [
        (1, "high", "a"), (2, "low", "b"), (3, "medium", "c")]


def test_numbered_points_win_over_inner_bullets():
    pts = parse_points('1. [high] "a" has two problems:\n   - too long\n   - vague\n'
                       '2. [low] "b" fine', "r")
    assert [p.number for p in pts] == [1, 2] and "too long" in pts[0].text


def test_prose_review_is_not_no_changes():
    from dockitchen.engine.reviews import no_changes
    text = "This reads well overall, though the middle drags."
    assert parse_points(text, "x") == [] and not no_changes(text)
    assert no_changes("No changes needed.\n") and no_changes("**No changes needed.**")
