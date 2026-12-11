
import pytest

from dockitchen.engine.document import Document
from dockitchen.engine.guard import run_guard
from dockitchen.engine.locks import Locks
from dockitchen.engine.runner import run_step
from dockitchen.engine.replay import model_calls
from dockitchen.engine.steps import Step, new_step_path, save_step, validate
from dockitchen.engine.store import commit_run, latest_run, new_run
from engine_helpers import PERSONAS

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)

BASE = """<!-- t -->
# Venture-funded open source comes with an expiration date

<!-- h:intro -->
## Intro

<!-- p:p1 -->
Boomi paid $64.5 million for Elementary. It was a fair price.

<!-- p:p2 -->
The project continues, they say. Nothing changes today.

<!-- p:p3 -->
Read the "continues, they say" claim again.
"""


def ok_check(text):
    return True, ""


def check_em(text):
    fails = [f"  L{i}: em dash" for i, ln in enumerate(text.split("\n"), 1) if "—" in ln]
    fails += [f"  L{i}: banned phrase" for i, ln in enumerate(text.split("\n"), 1) if "delve" in ln]
    return not fails, ("\nFAIL (%d)\n" % len(fails) + "\n".join(fails) + "\n\nNOTES\n  - x\n") if fails else ""


def D(text=BASE):
    return Document.parse(text)


LOCKS = Locks("Venture-funded open source comes with an expiration date",
              ["$64.5 million"], True, None)


def test_guard_passes_identical_document():
    r = run_guard(D(), D(), LOCKS, [], ok_check)
    assert r.ok and r.failures == []


def test_guard_fails_missing_must_keep_and_names_it():
    cand = D(BASE.replace("$64.5 million", "a lot"))
    r = run_guard(cand, D(), LOCKS, [], ok_check)
    assert not r.ok
    assert any("$64.5 million" in f for f in r.failures)


def test_guard_fails_new_number():
    cand = D(BASE.replace("It was a fair price.", "It was a 37% premium."))
    r = run_guard(cand, D(), LOCKS, ['"It was a fair price."'], ok_check)
    assert not r.ok and any("37%" in f for f in r.failures)


def test_guard_fails_word_range():
    lk = Locks(None, [], False, (900, 1300))
    r = run_guard(D(), D(), lk, [], ok_check)
    assert not r.ok and any("words" in f for f in r.failures)


def test_guard_fails_thesis_missing():
    cand = D(BASE.replace("# Venture-funded open source comes with an expiration date", "# Something else"))
    r = run_guard(cand, D(), LOCKS, [], ok_check)
    assert not r.ok and any("thesis" in f for f in r.failures)


def test_guard_fails_only_new_check_violations():
    inc = D(BASE.replace("Nothing changes today.", "Nothing — changes today."))
    same = run_guard(inc, inc, None, [], check_em)
    assert same.ok
    cand = D(BASE.replace("Nothing changes today.", "Nothing — changes today.").replace(
        "It was a fair price.", "Let us delve."))
    r = run_guard(cand, inc, None, ['"It was a fair price."'], check_em)
    assert not r.ok and any("banned phrase" in f for f in r.failures)
    assert not any("em dash" in f for f in r.failures)


def test_untouched_unchanged_allows_edits_to_quoted_paragraph_only():
    cand = D(BASE.replace("Read the \"continues, they say\" claim again.",
                          "Read the \"continues, they say\" claim twice."))
    r = run_guard(cand, D(), None, ['"continues, they say" is hedged'], ok_check)
    assert r.ok, r.failures


def test_untouched_unchanged_fails_on_unflagged_paragraph_edit():
    cand = D(BASE.replace("Nothing changes today.", "Everything changes today."))
    r = run_guard(cand, D(), None, ['"It was a fair price"'], ok_check)
    assert not r.ok and any("p2" in f for f in r.failures)


def test_unfound_quoted_phrase_is_named():
    # ruling (final review): an unfound anchor exempts nothing and is a note, not a failure,
    # unless the candidate is otherwise unchanged. The unflagged p2 edit still fails.
    cand = D(BASE.replace("Nothing changes today.", "Everything changes today."))
    r = run_guard(cand, D(), None, ['"a phrase the model paraphrased"'], ok_check)
    assert not r.ok
    assert any("a phrase the model paraphrased" in n for n in r.notes)
    assert not any("a phrase the model paraphrased" in f for f in r.failures)
    assert any("p2" in f for f in r.failures)


def test_no_locks_still_runs_check_and_untouched_with_note():
    cand = D(BASE.replace("Nothing changes today.", "Nothing — changes today."))
    r = run_guard(cand, D(), None, [], check_em)
    assert not r.ok
    assert any("no locks.yaml" in n for n in r.notes)


# -- runner -------------------------------------------------------------------

def _seed_run(doc, sid, text, after="seed", action="draft"):
    st = Step(id=sid, after=after, action=action, path=new_step_path(doc, sid, action))
    save_step(st)
    run = new_run(doc, sid)
    (run / "document.md").write_text(text)
    commit_run(doc, sid, run, {})


@pytest.fixture
def gdoc(tmp_doc, tmp_path):
    import shutil
    shutil.copytree(PERSONAS,
                    tmp_path / "personas")
    _seed_run(tmp_doc, "s001", BASE)
    _seed_run(tmp_doc, "s002", BASE.replace("Nothing changes today.", "Everything changes today."),
              after="s001", action="revise")
    return tmp_doc


def _guard_step(doc, **kw):
    st = Step(id="s003", after="s002", action="guard", against="s001",
              path=new_step_path(doc, "s003", "guard"), **kw)
    save_step(st)
    return st


def test_guard_step_stops_with_guardrail_and_writes_guard_yaml(gdoc):
    _guard_step(gdoc)
    res = run_step(gdoc, "s003", backend=None)
    assert res.stop and res.stop.reason == "guardrail" and "p2" in res.stop.detail
    assert res.calls == 0
    assert (res.run_dir / "guard.yaml").is_file()
    assert latest_run(gdoc, "s003") is None


def test_guard_step_passes_and_copies_parent(gdoc):
    _seed_run(gdoc, "s004", BASE, after="s001", action="revise")
    st = Step(id="s005", after="s004", action="guard", against="s001",
              path=new_step_path(gdoc, "s005", "guard"))
    save_step(st)
    res = run_step(gdoc, "s005", backend=None)
    assert res.stop is None
    import yaml
    g = yaml.safe_load((res.run_dir / "guard.yaml").read_text())
    assert g["ok"] is True
    assert (res.run_dir / "document.md").read_text() == D().render()
    from dockitchen.engine.runner import step_inputs
    inp = step_inputs(gdoc, "s005")
    assert inp["locks"] == "none" and inp["against"] != "none"


def test_guard_validate_requires_against():
    st = Step(id="s003", after="s002", action="guard")
    assert any("against" in e for e in validate(st))
    assert not validate(Step(id="s003", after="s002", action="guard", against="s001"))
    assert any("rubric" in e for e in validate(Step(id="s1", after="s0", action="score")))
    assert not validate(Step(id="s1", after="s0", action="score", extra={"rubric": "blog-post"}))
    assert any("against" in e for e in validate(Step(id="s1", after="s0", action="judge",
                                                     extra={"rubric": "x"})))


def test_against_roundtrips(gdoc):
    from dockitchen.engine.steps import load_step
    st = _guard_step(gdoc)
    assert load_step(st.path).against == "s001"


def test_guard_makes_zero_model_calls():
    assert model_calls(Step(id="s1", after="s0", action="guard", against="s0")) == 0


# -- fix round 1 ---------------------------------------------------------------

def test_change_x_to_y_anchors_on_first_quote_only():
    cand = D(BASE.replace("Nothing changes today.", "Everything changes today."))
    pts = ['1. change "Nothing changes today." to "Everything changes today."']
    assert run_guard(cand, D(), None, pts, ok_check).ok


def test_numbered_points_each_anchor_on_their_first_quote():
    cand = D(BASE.replace("Nothing changes today.", "Everything changes today.")
             .replace("It was a fair price.", "It was cheap."))
    pts = ['1. change "Nothing changes today." to "Everything changes today."\n'
           '2. change "It was a fair price." to "It was cheap."']
    assert run_guard(cand, D(), None, pts, ok_check).ok


def test_anchor_matches_curly_quotes_and_case():
    cand = D(BASE.replace("Nothing changes today.", "Everything changes today."))
    pts = ["1. fix “nothing  CHANGES today.”"]
    assert run_guard(cand, D(), None, pts, ok_check).ok
    inc = D(BASE.replace("It was", "It’s"))
    assert run_guard(inc, inc, None, ['1. see "it\'s a fair price."'], ok_check).ok is True


def test_unchanged_candidate_with_unfound_anchor_fails_naming_it():
    r = run_guard(D(), D(), None, ['1. fix "not in the text"'], ok_check)
    assert not r.ok and any("not in the text" in f for f in r.failures)


def test_check_without_script_is_noted_and_skipped():
    r = run_guard(D(), D(), None, [], lambda t: (True, "no check script"))
    assert r.ok and r.rules["check"] == "skipped"
    assert any("check.py did not run" in n for n in r.notes)


def test_check_that_raises_is_noted_and_skipped():
    def boom(t):
        raise OSError("no python3")
    r = run_guard(D(), D(), None, [], boom)
    assert r.rules["check"] == "skipped" and any("no python3" in n for n in r.notes)


def test_check_failing_without_fail_lines_is_skipped():
    r = run_guard(D(), D(), None, [], lambda t: (False, "garbage"))
    assert r.rules["check"] == "skipped"


# -- final review: anchors match what readers see -------------------------------

LINKED = """<!-- t -->
# Venture-funded open source comes with an expiration date

<!-- h:intro -->
## Intro

<!-- p:p1 -->
**Bold claims first.** Boomi bought [Elementary Data](https://elementary-data.com) last week, and the community noticed.

<!-- p:p2 -->
The project continues, they say. Nothing changes today, and the founders' promise holds.

<!-- p:p3 -->
Read the claim again.
"""


def L(text=LINKED):
    return Document.parse(text)


def test_anchor_spans_a_markdown_link():
    cand = L(LINKED.replace("last week", "on Monday"))
    pts = ['1. [high] "Boomi bought Elementary Data last week" needs a date.']
    r = run_guard(cand, L(), None, pts, ok_check)
    assert r.ok, r.failures
    assert not any("not found" in n for n in r.notes)


def test_anchor_over_a_bold_lead_in():
    cand = L(LINKED.replace("**Bold claims first.** ", "**Claims first.** "))
    pts = ['1. [medium] "Bold claims first. Boomi bought" is a weak opener.']
    assert run_guard(cand, L(), None, pts, ok_check).ok


def test_ellipsis_quote_matches_every_fragment():
    cand = L(LINKED.replace("Nothing changes today", "Little changes today"))
    for q in ('"The project continues ... the founders\' promise holds"',
              '"The project continues… promise holds"'):
        r = run_guard(cand, L(), None, [f"1. [high] {q} is hedged."], ok_check)
        assert r.ok, (q, r.failures)
    # a fragment that is not in the paragraph means no match: p2 is untouched, so it fails
    r = run_guard(cand, L(), None, ['1. "The project continues ... never stops"'], ok_check)
    assert not r.ok and any("p2" in f for f in r.failures)


def test_curly_quoted_quote_with_curly_apostrophe():
    cand = L(LINKED.replace("Nothing changes today", "Little changes today"))
    pts = ["1. [high] “the founders’ promise holds” is vague."]
    assert run_guard(cand, L(), None, pts, ok_check).ok


def test_unfound_anchor_with_another_real_edit_passes_with_a_note():
    cand = L(LINKED.replace("last week", "on Monday"))
    pts = ['1. [high] "Boomi bought Elementary Data last week" needs a date.\n'
           '2. [medium] "a sentence the reviewer paraphrased" is vague.']
    r = run_guard(cand, L(), None, pts, ok_check)
    assert r.ok, r.failures
    assert any("a sentence the reviewer paraphrased" in n for n in r.notes)


def test_unfound_anchor_and_otherwise_unchanged_candidate_fails():
    r = run_guard(L(), L(), None, ['1. [high] "a sentence the reviewer paraphrased" x'], ok_check)
    assert not r.ok
    assert any("a sentence the reviewer paraphrased" in f and "otherwise unchanged" in f
               for f in r.failures)


def test_untouched_paragraph_differing_only_in_quotes_dashes_space_passes():
    cand = L(LINKED.replace("the founders' promise", "the founders’ promise")
             .replace("Read the claim again.", "Read the  claim again."))
    cand = Document.parse(cand.render().replace("last week", "last week — quietly"))
    inc = L(LINKED.replace("last week", "last week - quietly"))
    r = run_guard(cand, inc, None, [], ok_check)
    assert r.ok, r.failures


def test_untouched_paragraph_with_a_changed_link_still_fails():
    cand = L(LINKED.replace("https://elementary-data.com", "https://example.com"))
    r = run_guard(cand, L(), None, ['1. "Read the claim again." is flat.'], ok_check)
    assert not r.ok and any("p1" in f for f in r.failures)


def test_review_and_guard_anchor_on_the_same_quotes():
    from dockitchen.engine.guard import _anchors
    from dockitchen.engine.reviews import parse_points
    review = ("1. [high] “Boomi bought Elementary Data” never says when.\n"
              "2) **[medium]** \"The project continues ... promise holds\" hedges.\n"
              "**3.** [low] Needs an example, no quote.\n"
              "4. [high] \"first\" beats \"second\".\n")
    quotes = [p.quote for p in parse_points(review, "x") if p.quote]
    assert quotes == ["Boomi bought Elementary Data", "The project continues ... promise holds",
                      "first"]
    # every quote a point makes is an anchor; each point's first one is Point.quote
    assert _anchors([review]) == quotes + ["second"]
    bullets = '- [high] "one" x\n* [low] "two" y\n'
    assert _anchors([bullets]) == [p.quote for p in parse_points(bullets, "x")] == ["one", "two"]


def test_verified_fact_number_is_allowed_but_not_required():
    inc = Document.parse("<!-- t -->\n# T\n\n<!-- p:p1 -->\nHashiCorp went public.\n")
    cand = Document.parse("<!-- t -->\n# T\n\n<!-- p:p1 -->\nHashiCorp went public on December 9, 2021.\n")
    ok_check = lambda text: (True, "")
    no_fact = Locks(no_new_numbers=True)
    assert not run_guard(cand, inc, no_fact, ['1. [high] "HashiCorp went public" is vague.'], ok_check).ok
    with_fact = Locks(no_new_numbers=True, facts=["December 9, 2021"])
    assert run_guard(cand, inc, with_fact, ['1. [high] "HashiCorp went public" is vague.'], ok_check).ok
    # a fact is permission, not a requirement: the unchanged incumbent passes too
    assert "December 9, 2021" not in inc.render()


MULTI = ("<!-- t -->\n# T\n\n<!-- p:p1 -->\nThe timer was set on day one.\n\n"
         "<!-- p:p2 -->\nThe clock can run short.\n\n<!-- p:p3 -->\nLeave this alone.\n")


def test_every_quote_in_a_point_exempts_its_paragraph():
    point = ['1. [high] "The timer was set on day one" and "The clock can run short." overclaim.']
    cand = L(MULTI.replace("on day one.", "when the money arrived.")
                  .replace("can run short.", "can run shorter than you think."))
    assert run_guard(cand, L(MULTI), None, point, ok_check).ok
    drift = L(MULTI.replace("Leave this alone.", "Changed anyway."))
    assert not run_guard(drift, L(MULTI), None, point, ok_check).ok


def test_bracketed_link_quote_matches_the_linked_paragraph():
    inc = L("<!-- t -->\n# T\n\n<!-- p:p1 -->\nIt is a commodity: "
            "[open algorithms](https://acme.io/blog/x/), applied to SQL.\n")
    cand = L("<!-- t -->\n# T\n\n<!-- p:p1 -->\nIt runs open algorithms on SQL output.\n")
    point = ['1. [high] "It is a commodity: [open algorithms], applied to SQL." overreaches.']
    assert run_guard(cand, inc, None, point, ok_check).ok
