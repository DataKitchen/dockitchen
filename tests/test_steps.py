import re

from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import (Step, delete_step, get_current, list_steps, load_step,
                          new_step_path, next_step_id, save_step, set_current, validate)


def step(**kw):
    base = dict(id="s001", after="seed", action="draft", scope="document", target="")
    base.update(kw)
    return Step(**base)


def make_steps(doc, ids):
    prev = "seed"
    for i in ids:
        save_step(step(id=i, after=prev, path=new_step_path(doc, i, "draft")))
        prev = i


def test_step_round_trip(tmp_doc):
    s = Step(id="s002", after="s001", action="revise", scope="paragraph", target="p1",
             persona="writers/datakitchen-writing-editor", model="claude-sonnet-5-5",
             body="Too slow. Start with the CSV arriving broken.\n",
             path=new_step_path(tmp_doc, "s002", "revise-p1"))
    save_step(s)
    assert load_step(s.path) == s


def test_round_trip_all_fields(tmp_doc):
    s = Step(id="s003", after="s002", action="review", scope="document", reviewers=["a", "b"],
             from_review="s002", run="x.py", reproducible=False, position="top",
             publisher="blog", backend="cli", base="s001", body="hi\n",
             path=new_step_path(tmp_doc, "s003", "review"))
    save_step(s)
    assert load_step(s.path) == s


def test_defaults_omitted_from_file(tmp_doc):
    s = step(path=new_step_path(tmp_doc, "s001", "draft"))
    save_step(s)
    text = s.path.read_text()
    assert "reproducible" not in text and "persona" not in text and "reviewers" not in text
    assert text.index("id:") < text.index("after:") < text.index("action:")


def test_new_step_path(tmp_doc):
    assert new_step_path(tmp_doc, "s003", "review-intro") == \
        doc_paths(tmp_doc).steps_dir / "s003-review-intro.md"


def test_next_id_empty(tmp_doc, monkeypatch):
    monkeypatch.setenv("DOCKITCHEN_USER", "Gil")
    assert re.fullmatch(r"s\d{12}-gil", next_step_id(tmp_doc))     # Step 2.1: s<yymmddHHMMSS>-<user>


def test_next_id_never_reuses_after_prune(tmp_doc):
    make_steps(tmp_doc, ["s001", "s002", "s003"])
    delete_step(tmp_doc, "s003")
    assert next_step_id(tmp_doc) not in {"s001", "s002", "s003"}
    assert [s.id for s in list_steps(tmp_doc)] == ["s001", "s002"]


def test_state_file_keys_preserved(tmp_doc):
    doc_paths(tmp_doc).state_file.write_text("default_model: m\n")
    make_steps(tmp_doc, ["s001"])
    set_current(tmp_doc, "s001")
    text = doc_paths(tmp_doc).state_file.read_text()
    assert text == "default_model: m\n"            # Task 8: `current` lives in heads.yaml (engine/heads.py)
    assert (doc_paths(tmp_doc).root / "heads.yaml").read_text() == "main: s001\n"
    assert "last_step_id" not in text            # Step 2.1: no longer written


def test_get_current_defaults(tmp_doc):
    assert get_current(tmp_doc) == "seed"
    make_steps(tmp_doc, ["s001", "s002"])
    assert get_current(tmp_doc) == "s002"
    set_current(tmp_doc, "s001")
    assert get_current(tmp_doc) == "s001"


def test_validate_ok():
    assert validate(step()) == []


def test_validate_rejects_unknown_action_and_scope():
    assert "action 'polish' is not one of" in validate(step(action="polish"))[0]
    assert "scope 'page' is not one of" in validate(step(scope="page"))[0]


def test_validate_review_needs_reviewers():
    assert validate(step(action="review", reviewers=[]))


def test_validate_required_fields():
    assert validate(step(scope="paragraph", target=""))
    assert validate(step(action="apply-review"))
    assert validate(step(action="python"))
    assert validate(step(action="publish"))
    assert validate(step(action="edit"))
    assert validate(step(action="edit", base="s001")) == []


def test_extra_keys_round_trip(tmp_doc):
    import datetime
    s = step(action="publish", publisher="blog_draft", target=None,
             path=new_step_path(tmp_doc, "s001", "publish"),
             extra={"slug": "my-post", "tags": ["a", "b"], "date": datetime.date(2026, 10, 20)})
    save_step(s)
    back = load_step(s.path)
    assert back == s
    assert back.extra["date"] == datetime.date(2026, 10, 20)
    assert list(back.extra) == ["slug", "tags", "date"]


def test_validate_target_forms():
    ok = [("title", "t"), ("heading", "h:intro"), ("section", "h:intro"),
          ("subsection", "h:intro.setup"), ("paragraph", "p3"), ("paragraph", "img:hero.caption"),
          ("paragraph", "img:hero.alt"), ("image", "img:hero")]
    for scope, target in ok:
        assert validate(step(action="revise", scope=scope, target=target)) == [], (scope, target)
    bad = [("section", "intro"), ("heading", "intro"), ("subsection", "p1"), ("title", "h:t"),
           ("paragraph", "3"), ("paragraph", "h:intro"), ("image", "hero")]
    for scope, target in bad:
        errs = validate(step(action="revise", scope=scope, target=target))
        assert errs and "needs a target of the form" in errs[0], (scope, target)
    assert "h:<slug>" in validate(step(action="draft", scope="section", target="intro"))[0]


def test_validate_position_forms():
    for pos in ("start", "end", "after:h:intro"):
        assert validate(step(scope="section", target="h:faq", position=pos)) == []
    for pos in ("top", "after:intro", "after:p1"):
        errs = validate(step(scope="section", target="h:faq", position=pos))
        assert errs and "start, end or after:h:" in errs[0]
