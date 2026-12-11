"""Templates and destinations (Phase 1, dockitchen/docs/2026-12-02-writer-templates-plan.md)."""

import pytest
import yaml

from dockitchen.engine import templates_lib as tl
from dockitchen.engine.config import doc_paths
from dockitchen.engine.store import latest_run
from engine_helpers import DOC, FIRST

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)


def test_shape_problems():
    req = ["title-question", "section:answer", "section:key-takeaways", "section:faq"]
    probs = tl.shape_problems("# A title\n\n## Answer\n\nShort.\n\n## FAQ\n\n### Q\n\nA.\n", req,
                              ["answer-words", "faq-questions"])
    assert "the title must be the question, ending in '?'" in probs
    assert "missing section: ## Key takeaways" in probs
    assert any("40-60 words" in p for p in probs) and any("ending in '?'" in p for p in probs)
    ok = "# T\n\nIntro.\n\n## Key points\n\n- a\n\n## Body\n\nx\n\n## FAQ\n\n### What are the key points in this blog?\n\nA.\n\n### B?\n\nb\n\n### C?\n\nc\n"
    assert tl.shape_problems(ok, ["section:key-points", "section:faq"], ["faq-last", "faq-first-key-points", "faq-questions"]) == []


def test_no_template_no_shape_key(cli):
    assert cli("new", DOC)[0] == 0
    doc_paths(DOC).seed.write_text("Notes.\n")
    assert cli("add", DOC, "draft", "--body", "Draft it.")[0] == 0
    assert cli("run", DOC, "s001", responses_list=[FIRST])[0] == 0
    run = latest_run(DOC, "s001")
    assert "shape" not in yaml.safe_load((run / "inputs.yaml").read_text())
    assert "Follow the required shape" not in (run / "prompt.md").read_text()


def test_upgrade_with_only_a_new_marker_version_keeps_the_brief():
    """A template version bump that leaves a part's text alone must not make every draft stale (2026-12-04)."""
    from dockitchen.engine.template_cli import _unversioned
    a = "<!-- template:acme-answer@1 part:brief -->\n# Q?\n<!-- template:acme-answer@1 part:geo -->\nx\n"
    b = a.replace("@1 ", "@2 ")
    assert a != b and _unversioned(a) == _unversioned(b)
    assert _unversioned(a) != _unversioned(b.replace("x\n", "y\n"))
