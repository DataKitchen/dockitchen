"""Step 2.1, Task 3: audiences replace the package's pharma rule, and legacy_kinds replace doc_kind's seed rules."""
import pytest

# The DataKitchen workspace's block, as its dockitchen.workspace.yaml has it: the old doc_kind rules, moved.
AUDIENCES = {"pharma": {
    "seed": r"audience:\s*`?pharma|\bfor pharma\.datakitchen\.io|pharma\.datakitchen\.io only",
    "match": {"site": "pharma", "audience": "pharma"},
    "name_prefix": "pharma-",
    "reviewers": ["commercial-pharma-reviewer"]}}
LEGACY = {"flags": {"answer": r"/answers/|\banswer page\b"},
          "rows": [{"when": ["pharma", "answer"], "label": "Pharma answer", "target": "pharma-answer"},
                   {"when": ["pharma"], "label": "Pharma blog", "target": "pharma-blog"},
                   {"when": ["answer"], "label": "Answer", "target": "dk-answer"},
                   {"when": [], "label": "Blog", "target": "dk-blog"}]}

SEEDS = [("# A post about tests\n", "Blog", "dk-blog", []),
         ("# Post\naudience: `pharma`\n", "Pharma blog", "pharma-blog", ["pharma"]),
         ("# Q\nFor the /answers/ section.\n", "Answer", "dk-answer", []),
         ("# Q\nAn answer page for pharma.datakitchen.io only.\n", "Pharma answer", "pharma-answer", ["pharma"]),
         ("# Post\nAUDIENCE: Pharma\n", "Pharma blog", "pharma-blog", ["pharma"])]     # the regexes are re.I


@pytest.fixture
def dk_ws(tmp_workspace):
    return tmp_workspace(audiences=AUDIENCES, legacy_kinds=LEGACY)


def _seed(doc, text):
    from dockitchen.engine.config import doc_paths
    doc_paths(doc).seed.write_text(text)


def test_seed_rows(dk_ws, tmp_doc):
    from dockitchen import audiences, doc_kind
    assert not hasattr(doc_kind, "is_pharma")
    for seed, label, target, auds in SEEDS:
        assert (doc_kind.label(seed), doc_kind.publish_target(seed)) == (label, target), seed
        assert audiences.for_seed(seed) == auds, seed
        _seed(tmp_doc, seed)
        k = doc_kind.for_doc(tmp_doc)
        assert (k["label"], k["publish_target"], k["audiences"], k["from"]) == (label, target, auds, "seed"), seed
        assert "is_pharma" not in k
        assert k["is_answer"] == ("answer" in label.lower()), seed


def test_no_audiences_workspace(tmp_workspace, tmp_doc):
    from dockitchen import audiences, doc_kind
    from dockitchen.engine import cli
    from dockitchen.engine.improve import default_reviewers
    for setup in (lambda: None, tmp_workspace):        # outside any workspace, then a workspace without the keys
        setup()
        seed = SEEDS[3][0]
        assert audiences.for_seed(seed) == [] and audiences.flags_for_seed(seed) == set()
        assert audiences.legacy_row(seed) == {"label": "Document", "target": ""}
        assert (doc_kind.label(seed), doc_kind.publish_target(seed)) == ("Document", "")
        assert audiences.for_destination("pharma-blog") == []      # nothing to match: no destination is loaded
        assert audiences.for_kind({"site": "pharma"}) == []
        assert audiences.filter_panel(["a", "b"], []) == ["a", "b"]
        assert audiences.add_reviewers(["a"], ["pharma"]) == ["a"]
    _seed(tmp_doc, SEEDS[3][0])
    assert cli.review_panel(tmp_doc) == default_reviewers()


def test_kind_and_snapshot_audiences(dk_ws):
    from dockitchen import audiences
    from dockitchen.engine.templates_lib import Snapshot
    assert audiences.for_kind({"site": "pharma", "type": "blog"}) == ["pharma"]
    assert audiences.for_kind({"site": "main", "type": "answer"}) == []
    snap = Snapshot(template={"kind": {"site": "pharma"}}, source={}, destinations=[], files={})
    assert snap.audiences == ["pharma"] and not hasattr(Snapshot, "is_pharma")


def test_panel_filter_keeps_order(dk_ws, tmp_doc, monkeypatch):
    from dockitchen import audiences
    from dockitchen.engine import cli, improve
    panel = ["editor", "commercial-pharma-reviewer", "buyer"]
    assert audiences.filter_panel(panel, ["pharma"]) == panel
    assert audiences.filter_panel(panel, []) == ["editor", "buyer"]
    assert audiences.add_reviewers(["editor", "buyer"], ["pharma"]) == panel[:1] + panel[2:] + [panel[1]]
    assert audiences.add_reviewers(panel, ["pharma"]) == panel                     # never twice
    monkeypatch.setattr(improve, "default_reviewers", lambda: list(panel))
    _seed(tmp_doc, "# Post\n")
    assert cli.review_panel(tmp_doc) == ["editor", "buyer"]
    _seed(tmp_doc, "# Post\naudience: pharma\n")
    assert cli.review_panel(tmp_doc) == panel


def test_branch_destination(dk_ws, tmp_doc, monkeypatch):
    from dockitchen import audiences
    from dockitchen.engine import branches, templates_lib
    from dockitchen.engine.templates_lib import TemplateError, version_panels
    dests = {"pharma-blog": {"settings": {"site": "pharma"}}, "pharma-answer": {"settings": {"audience": "pharma"}},
             "pharma-gdoc": {"settings": {}}, "dk-blog": {"settings": {"site": "main"}}}

    def load(name):
        if name not in dests:
            raise TemplateError(f"no destination {name!r}")
        return dests[name]
    monkeypatch.setattr(templates_lib, "load_destination", load)
    assert [audiences.for_destination(n) for n in dests] == [["pharma"], ["pharma"], ["pharma"], []]
    assert not hasattr(branches, "PHARMA_REVIEWER") and not hasattr(branches, "is_pharma_destination")
    rev = "commercial-pharma-reviewer"
    v = branches.Version(name="a", label="A", body="x", panel=["editor"], destination="pharma-blog")
    assert branches._panel(tmp_doc, v) == ["editor", rev]
    v = branches.Version(name="b", label="B", body="x", panel=["editor"], destination="dk-blog")
    assert branches._panel(tmp_doc, v) == ["editor"]
    st = {"versions": [{"name": "a", "destination": "pharma-answer"}, {"name": "b", "destination": "dk-blog"},
                       {"name": "c", "destination": "nowhere"}, {"name": "d", "panel": [rev, "x"]}]}
    assert version_panels(st, ["editor"]) == [["editor", rev], ["editor"], ["editor"], [rev, "x"]]


def test_backfill_reads_audiences(dk_ws, tmp_doc, monkeypatch):
    """`check-shape` on a document with no template loads the starter template its seed looks like."""
    from dockitchen.engine import template_cli
    loaded = []
    monkeypatch.setattr(template_cli.tl, "load", lambda name: loaded.append(name) or {"shape": {"checks": ["c"]}})
    monkeypatch.setattr(template_cli.tl, "required_shape", lambda t, d=None: ["r"])
    for seed, _label, target, _auds in SEEDS:
        _seed(tmp_doc, seed)
        assert template_cli.shape_for_doc(tmp_doc) == (["r"], ["c"])
        assert loaded[-1] == target, seed
