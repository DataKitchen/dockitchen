"""`dockitchen remove-image` (0.2.10): take an image (or a Missing image placeholder) out of the draft with an edit
step whose new text is empty, so it replays and shows in the history like any hand edit. No model call. The image's
file stays under images/ (other steps may refer to it). A text paragraph is refused."""
import json

import pytest

from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import Step, get_current, list_steps, new_step_path, save_step, set_current
from dockitchen.engine.store import commit_run, latest_document, new_run
from engine_helpers import DOC

pytestmark = pytest.mark.usefixtures("engine_env")

DRAFT = """<!-- t -->
# Acme sales

<!-- p:p2 -->
Sales rose in March.

<!-- p:p3 -->
![Old](images/out/old.png)

<!-- img:hero placeholder -->
![A hero](pending)

<!-- p:p4 -->
The end.
"""


@pytest.fixture
def drafted(cli):
    assert cli("new", DOC)[0] == 0
    save_step(Step(id="s001", after="seed", action="draft", path=new_step_path(DOC, "s001", "draft")))
    run = new_run(DOC, "s001")
    (run / "document.md").write_text(DRAFT)
    commit_run(DOC, "s001", run, {})
    set_current(DOC, "s001")
    out = doc_paths(DOC).root / "images" / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "old.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    return cli


def current_doc():
    return latest_document(DOC, get_current(DOC))


def test_remove_an_image(drafted):
    code, out = drafted("remove-image", DOC, "--target", "p3")
    assert code == 0, out
    assert get_current(DOC) == "s002"
    st = list_steps(DOC)[-1]
    assert st.action == "edit" and st.scope == "paragraph" and st.target == "p3" and st.body.strip() == ""
    d = current_doc()
    assert d.ids() == ["t", "p2", "img:hero", "p4"]
    assert "p:p3" not in d.render() and "old.png" not in d.render()
    assert (doc_paths(DOC).root / "images/out/old.png").is_file()      # the file stays
    assert any(ln.startswith("step s002: ") for ln in out.splitlines())


def test_remove_a_placeholder(drafted):
    code, out = drafted("remove-image", DOC, "--target", "img:hero")
    assert code == 0, out
    st = list_steps(DOC)[-1]
    assert st.scope == "image" and st.target == "img:hero"
    d = current_doc()
    assert d.ids() == ["t", "p2", "p3", "p4"] and "pending" not in d.render()
    code, out = drafted("status", DOC)
    assert "open placeholders: (none)" in out


def test_remove_replays(drafted):
    assert drafted("remove-image", DOC, "--target", "p3")[0] == 0
    code, out = drafted("replay", DOC, "s002", "--yes")
    assert code == 0, out
    assert current_doc().ids() == ["t", "p2", "img:hero", "p4"]


def test_remove_refuses_text(drafted):
    code, out = drafted("remove-image", DOC, "--target", "p2")
    assert code == 2 and "p2 is not an image" in out
    assert [s.id for s in list_steps(DOC)] == ["s001"]


def test_remove_refuses_missing_and_stale(drafted):
    code, out = drafted("remove-image", DOC, "--target", "p9")
    assert code == 2 and "target p9 is not in the current draft" in out
    code, out = drafted("remove-image", DOC, "--target", "p3", "--after", "s000")
    assert code == 2 and "the draft changed: s000 is not the current version (s001)" in out
    assert [s.id for s in list_steps(DOC)] == ["s001"]
    code, out = drafted("remove-image", DOC, "--target", "p3", "--after", "s001")
    assert code == 0, out


def test_remove_image_json(tmp_path):
    import json_cases
    f = json_cases.build(tmp_path)
    argv = json_cases.CASES["remove-image"](f)
    code, out, err = json_cases.run_json(argv, f.env, f.root)
    assert code == 0, out + err
    obj = json.loads(out)
    assert obj["removed"] == "p1" and obj["step"] not in ("s001", "seed")
