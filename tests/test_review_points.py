"""review-points: which points the meta-reviewer picked, read from its `[label n, ...]` attributions."""
from dockitchen import review_points as rp

PICKS = [
    '1. [business 1, editor 1, technical 1] "[fact needed: the image]": an open placeholder sits in the body. Cut it.',
    '2. [technical 2] "A renamed service fails the check.": this promises more than the page supports.',
    '3. [editor 2, technical 3, business 6] "To pass variables, use `--env-file`.": cut both sentences.',
]


def test_attributions():
    assert rp.attributions(PICKS[0]) == {("business", 1), ("editor", 1), ("technical", 1)}
    assert rp.attributions(PICKS[1]) == {("technical", 2)}
    assert rp.attributions("1. Cut the intro.") == set()


def test_picked_by_label_and_number():
    labels = {"business-reader": "business", "technical-reader": "technical", "editor": "editor"}
    def picked(reviewer, n, text="x"):
        return rp.is_picked(reviewer, n, text, PICKS, labels[reviewer])
    assert picked("business-reader", 1) and picked("business-reader", 6)
    assert picked("technical-reader", 1) and picked("technical-reader", 2) and picked("technical-reader", 3)
    assert picked("editor", 1) and picked("editor", 2)
    assert not picked("business-reader", 2) and not picked("technical-reader", 4) and not picked("editor", 3)


def test_unattributed_line_needs_the_exact_text():
    assert rp.is_picked("editor", 1, "Cut the intro.", ["1. Cut the intro."])
    assert not rp.is_picked("editor", 1, "Cut the intro and more.", ["1. Cut the intro."])
