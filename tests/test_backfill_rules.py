"""Step 2.2a, Task 6: the template backfill reads its rules from the workspace (or org pack) `legacy_kinds`, and the
package names no template or audience of its own. Acme fixtures; DataKitchen's rows live in its workspace file."""
import json

import pytest

AUDIENCES = {"partner": {"seed": r"audience:\s*`?partner", "match": {"site": "partner"}, "name_prefix": "partner-"}}
LEGACY = {"flags": {"answer": r"/answers/|\banswer page\b"},
          "published": [{"when": {"site": "partner", "kind": "blog"}, "target": "partner-blog"},
                        {"when": {"site": "partner", "kind": "answer"}, "target": "partner-answer"},
                        {"when": {"kind": "blog"}, "target": "acme-blog"},
                        {"when": {"kind": "answer"}, "target": "acme-answer"}],
          "rows": [{"when": ["partner", "answer"], "label": "Partner answer", "target": "partner-answer"},
                   {"when": ["partner"], "label": "Partner blog", "target": "partner-blog"},
                   {"when": ["answer"], "label": "Answer", "target": "acme-answer"},
                   {"when": [], "label": "Blog", "target": "acme-blog"}]}


@pytest.fixture
def acme(tmp_workspace):
    return tmp_workspace(audiences=AUDIENCES, legacy_kinds=LEGACY,
                         publisher_kinds={"site_draft": "blog", "site_answer": "answer"})


def _setup(doc, seed="# Seed\n", published=None, current=None):
    from dockitchen.engine.config import doc_paths
    p = doc_paths(doc)
    p.seed.write_text(seed)
    if published is not None:
        (p.root / "published.json").write_text(json.dumps(published))
    if current is not None:
        p.current_md.write_text(current)


def _rec(path="/x/sites/main/src/content/a.md", at="2026-01-01T00:00"):
    return {"path": path, "at": at}


def test_published_rows(acme, tmp_doc):
    from dockitchen.engine.template_cli import _published_kind
    cases = [({"site_draft": _rec()}, "acme-blog"),
             ({"site_answer": _rec()}, "acme-answer"),
             ({"site_draft:partner": _rec()}, "partner-blog"),
             ({"site_answer": _rec("/x/sites/partner/src/a.md")}, "partner-answer"),      # the site from the path
             ({"site_draft": _rec(at="1"), "site_answer": _rec(at="2")}, "acme-answer")]   # newest record wins
    for recs, target in cases:
        _setup(tmp_doc, published=recs)
        assert _published_kind(tmp_doc)[0] == target, recs
    _setup(tmp_doc, published={"gdoc": _rec()})
    assert _published_kind(tmp_doc) is None


def test_propose_from_published_and_seed(acme, tmp_doc):
    from dockitchen.engine.template_cli import propose
    _setup(tmp_doc, seed="# P\naudience: partner\n", published={"site_draft": _rec()})
    assert propose(tmp_doc) == ("partner-blog", "published as site_draft, seed says partner")
    _setup(tmp_doc, published={"site_draft": _rec()})
    assert propose(tmp_doc) == ("acme-blog", "published as site_draft")


def test_propose_from_shape(acme, tmp_doc, monkeypatch):
    from dockitchen.engine import template_cli
    from dockitchen.engine.template_cli import propose
    _setup(tmp_doc, seed="# Post\n")
    assert propose(tmp_doc) == ("acme-blog", "no answer shape")
    _setup(tmp_doc, seed="# Is it?\n")
    assert propose(tmp_doc) == ("acme-answer", "title ends in ?")
    real = template_cli.heads.main_text
    monkeypatch.setattr(template_cli.heads, "main_text", lambda doc: "# Post\n\n## Answer\n\nYes.\n")
    _setup(tmp_doc, seed="# Post\n")
    assert propose(tmp_doc) == ("acme-answer", "## Answer in current.md")
    monkeypatch.setattr(template_cli.heads, "main_text", real)
    _setup(tmp_doc, seed="# Post\nSee the /answers/ section.\n")
    assert propose(tmp_doc) == ("acme-answer", "seed mentions an answer page")
    _setup(tmp_doc, seed="# Post\naudience: partner\n")
    assert propose(tmp_doc) == ("partner-blog", "no answer shape, seed says partner")
    _setup(tmp_doc, seed="# Why?\naudience: partner\n")
    assert propose(tmp_doc) == ("partner-answer", "title ends in ?, seed says partner")


def test_starter_template(acme, tmp_doc, monkeypatch):
    from dockitchen.engine import template_cli
    loaded = []
    monkeypatch.setattr(template_cli.tl, "load", lambda name: loaded.append(name) or {"shape": {"checks": ["c"]}})
    monkeypatch.setattr(template_cli.tl, "required_shape", lambda t, d=None: ["r"])
    for seed, target in [("# P\n", "acme-blog"), ("# Q\nan answer page\n", "acme-answer"),
                         ("# P\naudience: partner\n", "partner-blog")]:
        _setup(tmp_doc, seed=seed)
        assert template_cli.shape_for_doc(tmp_doc) == (["r"], ["c"])
        assert loaded[-1] == target


@pytest.mark.parametrize("keys", [{}, {"audiences": AUDIENCES}])
def test_no_rules_no_guess(tmp_workspace, tmp_doc, keys):
    from dockitchen.engine import template_cli
    from dockitchen.engine.cli import BadInput
    tmp_workspace(**keys)
    _setup(tmp_doc, seed="# Why?\naudience: partner\n", published={"site_draft": _rec(), "site_answer": _rec()})
    assert template_cli._published_kind(tmp_doc) is None
    assert template_cli.propose(tmp_doc) is None
    with pytest.raises(BadInput, match="legacy_kinds"):
        template_cli.shape_for_doc(tmp_doc)
