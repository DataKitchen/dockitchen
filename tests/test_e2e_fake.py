"""The design's "How a session goes" example, end to end, on the fake backend."""
import json
import shutil

from dockitchen.engine.cli import main
from dockitchen.engine.config import doc_paths
from dockitchen.engine.steps import get_current, list_steps
from dockitchen.engine.store import latest_run
import pytest
from engine_helpers import PERSONAS

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)
DOC = "ten-minute-profiling"
REVIEWERS = ["skeptical-data-engineer", "data-leader-buyer", "writing-editor"]

DRAFT = ("<text># Profile a table in ten minutes\n\n## Intro\n\n"
         "Your partner's CSV arrived at 4pm, and it was broken.\n\n"
         "Point TestGen at the file and profile it.</text>\nChange report: first draft.")
REDRAFT = ("<text><!-- t -->\n# Profile a table in ten minutes\n\n<!-- h:intro -->\n## Intro\n\n"
           "<!-- p:p1 -->\nYour partner's Parquet file arrived at 4pm, and it was broken.\n\n"
           "<!-- p:p2 -->\nPoint TestGen at the file and profile it.</text>")
REVISE = "<text>The CSV arrived broken: the order_date column turned into text.</text>"
REVIEW = ["<text>1. Name the tool earlier.\n2. Too slow.</text>",
          "<text>1. Say what it costs.\n2. Who signs off?</text>",
          "<text>1. Cut \"at 4pm\".</text>"]
APPLY = "<text>The file arrived broken. TestGen caught it in ten minutes.</text>"
BRANCH = "<text>Here is the TestGen profile screen, red where the file broke.</text>"


def test_session(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("WRITER_DOCS", str(tmp_path))
    monkeypatch.setenv("WRITER_BACKEND", "fake")
    shutil.copytree(PERSONAS, tmp_path / "personas")
    responses = tmp_path / "responses.json"
    monkeypatch.setenv("WRITER_FAKE_RESPONSES", str(responses))
    p = doc_paths(DOC)

    def cli(*args, replies=(), expect=0):
        responses.write_text(json.dumps(list(replies)))
        capsys.readouterr()
        code = main(list(args))
        out = capsys.readouterr().out
        assert code == expect, out
        return out

    # New doc, with Chris's notes as the seed.
    cli("new", DOC)
    p.seed.write_text("Notes: a CSV from a partner arrives broken. Profile it with TestGen.\n")

    # "Draft it."
    cli("add", DOC, "draft", "--body", "Draft it.")
    cli("run", DOC, "s001", replies=[DRAFT])
    assert p.current_md.read_text() == (latest_run(DOC, "s001") / "document.md").read_text()

    # "Paragraph 1 is too slow; start with the CSV arriving broken."
    out = cli("add", DOC, "revise", "--scope", "paragraph", "--target", "p1",
              "--body", "Too slow. Start with the CSV arriving broken.")
    assert "s002-revise-p1.md" in out
    cli("run", DOC, "s002", replies=[REVISE])
    assert "+The CSV arrived broken" in cli("diff", DOC, "s002")

    # "Have all three reviewers look at the intro."
    out = cli("add", DOC, "review", "--scope", "section", "--target", "h:intro",
              "--reviewers", ",".join(REVIEWERS), "--slug", "review-intro")
    assert "s003-review-intro.md" in out
    cli("run", DOC, "s003", replies=REVIEW)

    # "Apply engineer 2 and buyer 1."
    out = cli("add", DOC, "apply-review", "--from-review", "s003", "--scope", "paragraph",
              "--target", "p1", "--slug", "apply-review",
              "--body", "- Too slow.\n- Say what it costs.")
    assert "s004-apply-review.md" in out
    cli("run", DOC, "s004", replies=[APPLY])

    # "Go back to s001 and try a version that opens with the TestGen screenshot."
    out = cli("add", DOC, "revise", "--after", "s001", "--scope", "paragraph", "--target", "p1",
              "--body", "Open with the TestGen screenshot.")
    assert "s005-revise-p1.md" in out
    assert get_current(DOC) == "s005"
    cli("run", DOC, "s005", replies=[BRANCH])
    graph = p.graph_md.read_text()
    assert "s001 --> s005" in graph and "s001 --> s002" in graph

    # "Change the seed: the example is a Parquet file. Replay."
    p.seed.write_text("Notes: a Parquet file from a partner arrives broken. Profile it with TestGen.\n")
    stale = cli("status", DOC)
    for sid in ("s001", "s002", "s003", "s004", "s005"):
        assert "[stale]" in next(l for l in stale.splitlines() if l.startswith(sid)), sid
    assert "7 model calls" in cli("replay", DOC, "seed", "--stale-only")
    plan = cli("replay", DOC, "seed")
    assert "7 model calls" in plan  # four writing calls plus three reviewer calls
    assert [l.split()[0] for l in plan.splitlines() if l.startswith("s0")] == [
        "s001", "s002", "s003", "s004", "s005"]
    assert all(latest_run(DOC, s).name == "001" for s in ("s001", "s002", "s003", "s004", "s005"))

    out = cli("replay", DOC, "seed", "--yes",
              replies=[REDRAFT, REVISE, *REVIEW, APPLY, BRANCH])
    assert "STOP" not in out
    for s in list_steps(DOC):
        assert latest_run(DOC, s.id).name == "002", s.id
        assert (p.build / s.id / "runs" / "002" / "document.md").exists()

    reviews = latest_run(DOC, "s003") / "reviews"
    assert sorted(f.name for f in reviews.iterdir()) == sorted(f"{n}.md" for n in REVIEWERS)

    status = cli("status", DOC)
    assert "[stale]" not in status
    assert "[current]" in next(l for l in status.splitlines() if l.startswith("s005"))

    graph = p.graph_md.read_text()
    assert "s001 --> s005" in graph and 's005["s005 revise p1"]:::current' in graph
    assert p.current_md.read_text() == (latest_run(DOC, "s005") / "document.md").read_text()
    assert "Parquet" not in p.current_md.read_text()  # s005 replaced p1
    assert "Parquet" in (latest_run(DOC, "s001") / "document.md").read_text()
