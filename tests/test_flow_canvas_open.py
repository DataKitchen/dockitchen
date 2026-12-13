"""What the flow canvas opens on (Chris, 2026-12-12, writer-app plan 2.5 "Look"): the current version's text when the
document has a draft, an explicit step link first, the diagram for a brief-only document; no Template button in the
header; "What happened" closed until its toggle opens it.

The page is one HTML file: the markup checks read it as text. The opening choice runs the page's own functions in
Node (skipped where Node is not installed)."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = (Path(__file__).resolve().parents[1] / "src" / "dockitchen" / "flow_canvas.html").read_text()


def _fn(name: str) -> str:
    """The source of the page's top-level `function name(...) { ... }` (two-space indent, closing `  }`)."""
    m = re.search(rf"^  function {name}\(.*?^  }}$", PAGE, re.M | re.S)
    assert m, name
    return m.group(0)


def _const(name: str) -> str:
    """The page's top-level one-line `const name = ...;` (a trailing // comment is left out)."""
    m = re.search(rf"^  const {name} = (.+?);(?:\s*//.*)?$", PAGE, re.M)
    assert m, name
    return f"const {name} = {m.group(1)};"


S1, S2, S3 = "s261201120000-chris", "s261202120000-chris", "s261203120000-chris"
DRAFTS = [
    {"id": "brief", "kind": "file", "title": "Brief"},
    {"id": f"{S1}-model", "kind": "model"},
    {"id": f"{S1}-out", "kind": "doc"},
    {"id": f"{S2}-model", "kind": "model"},
    {"id": f"{S2}-out", "kind": "doc", "latest": True},
    {"id": f"{S3}-out", "kind": "doc", "pending": True},
]
BRIEF_ONLY = [{"id": "brief", "kind": "file", "title": "Brief"}, {"id": f"{S1}-model", "kind": "model", "pending": True},
              {"id": f"{S1}-out", "kind": "doc", "pending": True}]


def opens_on(nodes, search="", hash_="", data=None):
    """The node id startView() opens (None: the diagram), run in Node with the page's own functions. `data`: a whole
    page data object (flow_canvas.build); else one made of `nodes`."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    js = "\n".join([
        f"const location = {{ search: {json.dumps(search)}, hash: {json.dumps(hash_)} }};",
        f"const D = {json.dumps(data if data is not None else {'nodes': nodes})};",
        _const("STEP_RE"), _const("stepOf"), _const("STEP_LIKE"),
        "let opened = null, focused = false;",
        "const document = { getElementById: (i) => ({ focus: () => { if (i === 'ititle') focused = true; } }) };",
        "const open = (n, quiet) => { opened = n.id; if (!quiet) document.getElementById('ititle').focus(); };",
        _fn("linkedStep"), _fn("stepNode"), _fn("currentText"), _fn("picksBox"), _fn("startView"),
        "startView(); console.log(JSON.stringify(focused ? 'FOCUSED ' + opened : opened));",
    ])
    out = subprocess.run([node, "-e", js], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def test_opens_on_the_current_versions_text_when_a_draft_exists():
    assert opens_on(DRAFTS) == f"{S2}-out"                    # the latest draft, not the earlier one or the pending one
    no_mark = [dict(n, latest=False) for n in DRAFTS]
    assert opens_on(no_mark) == f"{S2}-out"                   # no mark: the last draft that ran


def test_an_explicit_step_link_wins():
    assert opens_on(DRAFTS, search=f"?step={S1}") == f"{S1}-out"
    assert opens_on(DRAFTS, hash_=f"#step={S1}") == f"{S1}-out"
    assert opens_on(DRAFTS, hash_=f"#{S1}") == f"{S1}-out"
    assert opens_on(BRIEF_ONLY, search=f"?step={S1}") == f"{S1}-model"    # a step with no draft yet: its first box
    assert opens_on(DRAFTS, hash_="#not-a-step") == f"{S2}-out"           # not a step id: the default
    assert opens_on(DRAFTS, search="?step=s261231120000-nobody") == f"{S2}-out"   # no such step: the default


def test_a_brief_only_document_opens_on_the_diagram():
    assert opens_on(BRIEF_ONLY) is None


def test_the_first_load_opens_it_and_a_reload_does_not():
    load = re.search(r"fetch\('data\.json'\)\.then.*?\n  }\)", PAGE, re.S).group(0)
    assert "startView();" in load and load.index("startView()") < load.index("welcome()")
    assert "startView" not in _fn("reloadData")             # a live refresh keeps whatever the reader has open


def test_no_template_button():
    assert 'id="tplbtn"' not in PAGE and 'id="tplup"' not in PAGE
    assert "tplBadge" not in PAGE and ".tplbtn" not in PAGE
    assert "function tplLine(" in PAGE and "tplLine(n, c)" in PAGE    # the template stays reachable from the Brief box
    assert "The <b>Template</b> button" not in PAGE


def test_what_happened_starts_closed():
    story = re.search(r'<aside class="story" id="story"[^>]*>', PAGE).group(0)
    assert " hidden" in story
    btn = re.search(r'<button[^>]*id="storybtn"[^>]*>', PAGE).group(0)
    assert 'aria-pressed="false"' in btn
    assert "setStory(" not in _fn("storyPanel") and "localStorage" not in _fn("setStory")   # no remembered "open"
    assert "setStory(document.getElementById('story').hidden)" in PAGE                     # the toggle opens it


# -- "Waiting for your picks": the text panel opens where the picks wait (status and text panel agree) -------------

REVIEW = ["<text>1. Name the tool earlier.\n2. Too slow.</text>", "<text>1. Say what it costs.</text>"]


@pytest.fixture
def waiting(engine_env, cli):
    """A real fake-backend document: a draft (s001), then a two-reviewer review (s002) waiting for picks."""
    from dockitchen.engine.config import doc_paths
    assert cli("new", "picky")[0] == 0
    doc_paths("picky").seed.write_text("Notes: a CSV arrives broken.\n")
    assert cli("add", "picky", "draft", "--body", "Draft it.")[0] == 0
    assert cli("run", "picky", "s001", "--no-review", "--no-meta",
               responses_list=["<text># A title\n\n## Intro\n\nOne.</text>"])[0] == 0
    assert cli("add", "picky", "review", "--reviewers", "skeptical-data-engineer,data-leader-buyer")[0] == 0
    code, out = cli("run", "picky", "s002", "--no-meta", responses_list=REVIEW)
    assert code == 0, out
    return "picky"


def test_waiting_for_picks_opens_the_first_review_box(waiting):
    from dockitchen import flow_canvas
    d = flow_canvas.build(waiting)
    assert d["status"] == "Waiting for your picks"
    box = next(n for n in d["nodes"] if n["id"] == d["picks"])
    assert box["kind"] == "review" and box["id"].startswith("s002-") and box["tabs"][0]["edit"] == "pick"
    assert opens_on(None, data=d) == d["picks"]
    assert opens_on(None, data=d, search="?step=s001") == "s001-out"        # an explicit step link still wins


def test_waiting_for_picks_opens_the_meta_reviewers_switches(waiting):
    from dockitchen import flow_canvas
    from dockitchen.engine.config import doc_paths
    meta = doc_paths(waiting).root / "meta"
    meta.mkdir(exist_ok=True)
    (meta / "s002.md").write_text("## Apply\n\n1. [Engineer 1] Name the tool earlier.\n")
    (meta / "s002.apply.txt").write_text("1. [Engineer 1] Name the tool earlier.\n")
    d = flow_canvas.build(waiting)
    box = next(n for n in d["nodes"] if n["id"] == d["picks"])
    assert box["id"] == "s002-pick" and any(t.get("switches") for t in box["tabs"])
    assert opens_on(None, data=d) == "s002-pick"


def test_up_to_date_has_no_picks_box():
    d = {"nodes": DRAFTS, "status": "Up to date", "picks": f"{S1}-model"}     # a stale field is not read
    assert opens_on(None, data=d) == f"{S2}-out"


def test_opening_on_load_does_not_move_focus():
    """startView() and a live refresh open the panel quietly: no focus ring on the title. A click or the keyboard
    still focuses it (open(n) without `quiet`)."""
    assert opens_on(DRAFTS) == f"{S2}-out"                 # the harness reports "FOCUSED <id>" when the title got focus
    body = _fn("open")
    assert "if (!quiet) document.getElementById('ititle').focus(" in body
    assert "open(n, true)" in _fn("startView") and "open(n, true)" in _fn("reloadData")
    assert "#ititle:focus:not(:focus-visible) { outline: none; }" in PAGE
    assert "if (!moved) open(n); });" in PAGE                 # a card click focuses the title as before
