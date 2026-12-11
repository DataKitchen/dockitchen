"""Templates without a workspace: the shape checks, and a version bump that leaves a part's text alone."""
from dockitchen.engine import templates_lib as tl


def test_shape_problems():
    req = ["title-question", "section:answer", "section:key-takeaways", "section:faq"]
    probs = tl.shape_problems("# A title\n\n## Answer\n\nShort.\n\n## FAQ\n\n### Q\n\nA.\n", req,
                              ["answer-words", "faq-questions"])
    assert "the title must be the question, ending in '?'" in probs
    assert "missing section: ## Key takeaways" in probs
    assert any("40-60 words" in p for p in probs) and any("ending in '?'" in p for p in probs)
    ok = "# T\n\nIntro.\n\n## Key points\n\n- a\n\n## Body\n\nx\n\n## FAQ\n\n### What are the key points in this blog?\n\nA.\n\n### B?\n\nb\n\n### C?\n\nc\n"
    assert tl.shape_problems(ok, ["section:key-points", "section:faq"], ["faq-last", "faq-first-key-points", "faq-questions"]) == []


def test_upgrade_with_only_a_new_marker_version_keeps_the_brief():
    """A template version bump that leaves a part's text alone must not make every draft stale (2026-12-04)."""
    from dockitchen.engine.template_cli import _unversioned
    a = "<!-- template:dk-answer@1 part:brief -->\n# Q?\n<!-- template:dk-answer@1 part:geo -->\nx\n"
    b = a.replace("@1 ", "@2 ")
    assert a != b and _unversioned(a) == _unversioned(b)
    assert _unversioned(a) != _unversioned(b.replace("x\n", "y\n"))
