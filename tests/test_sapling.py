"""Sapling AI-text reviewer (templates plan, "Next: Sapling AI-text reviewer"), against a local fake Sapling."""
import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from dockitchen.backends.fake import FakeBackend
from dockitchen.engine import sapling
from dockitchen.engine.document import Document
from dockitchen.engine.runner import run_step
from dockitchen.engine.steps import Step, new_step_path, save_step
from dockitchen.engine.store import commit_run, new_run
from engine_helpers import PERSONAS

pytestmark = pytest.mark.usefixtures("engine_env")   # neutral workspace + old-style ids (conftest)
KEY = "test-key-NEVER-IN-FILES"

P1 = ("In today's fast-paced landscape, organizations must leverage robust frameworks to ensure seamless data "
      "integrity across their entire ecosystem. It is crucial to note that governance unlocks insights.")
P2 = ("I spent last Tuesday chasing a null in a pharmacy feed because somebody renamed a column at 4:20pm. "
      "We fixed it with one test and a [Slack alert](https://slack.com), and nobody had to buy anything.")
SAMPLE = f"""<!-- t -->
# Why tests beat vibes

<!-- h:intro -->
## Introduction

<!-- p:p1 -->
{P1}

<!-- p:p2 -->
{P2}

<!-- p:p3 -->
```sql
select 1
```
"""


class Fake:
    """A Sapling stand-in: answers from `script` (status, body) in order; records what it was sent."""

    def __init__(self):
        self.script, self.got = [], []
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.got.append(body)
                status, out = fake.script.pop(0) if fake.script else (200, fake.answer(body["text"]))
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(out).encode())

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}/api/v1/aidetect"

    @staticmethod
    def answer(text, scores=(0.95, 0.80, 0.40, 0.30)):
        sents, pos = [], 0
        for i, s in enumerate(t for t in text.replace("\n\n", " ").split(". ") if t):
            start = text.find(s, pos)
            sents.append({"sentence": s, "score": scores[i % len(scores)], "start": start, "end": start + len(s)})
            pos = start + len(s)
        return {"score": 0.66, "ai_fraction": 0.5, "verdict": "mixed", "low_confidence": False,
                "low_confidence_reasons": [], "version": "1.3.9", "sentence_scores": sents,
                "tokens": ["x"], "token_probs": [0.1], "text": text}


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    monkeypatch.setenv("SAPLING_URL", f.url)
    monkeypatch.setenv("SAPLING_API_KEY", KEY)
    yield f
    f.srv.shutdown()


def add(doc, id, **kw):
    st = Step(id=id, body="", path=new_step_path(doc, id, kw["action"]), **kw)
    save_step(st)
    return st


@pytest.fixture
def doc(tmp_doc, tmp_path):
    shutil.copytree(PERSONAS, tmp_path / "personas")
    add(tmp_doc, "s001", after="seed", action="draft")
    run = new_run(tmp_doc, "s001")
    (run / "document.md").write_text(SAMPLE)
    commit_run(tmp_doc, "s001", run, {})
    return tmp_doc


def test_plain_text_keeps_paragraphs_only_and_maps_offsets():
    text, spans = sapling.plain_text(Document.parse(SAMPLE))
    assert "Why tests beat vibes" not in text and "Introduction" not in text and "select 1" not in text
    assert "Slack alert" in text and "https://" not in text
    assert [pid for *_, pid in spans] == ["p1", "p2"]
    a, b, _ = spans[1]
    assert text[a:b].startswith("I spent last Tuesday")


def test_review_round_with_sapling_and_a_model_reviewer(doc, fake, tmp_path):
    add(doc, "s002", after="s001", action="review", scope="document", reviewers=["writing-editor", "sapling"])
    be = FakeBackend(["<text>1. [low] \"x\" fine.</text>"])
    r = run_step(doc, "s002", be)
    assert r.stop is None and r.calls == 1 and len(be.calls) == 1        # Sapling is no model call
    md = (r.run_dir / "reviews" / "sapling.md").read_text()
    assert md.startswith("Sapling AI-text score: 0.66 overall") and "verdict mixed" in md
    points = [l for l in md.splitlines() if l[:2] in ("1.", "2.", "3.")]
    assert len(points) == 2                                               # 0.95 and 0.80; 0.40 and 0.30 are below
    assert points[0].startswith("1. [high] p1 ") and points[1].startswith("2. [medium] p1 ")
    rec = json.loads((r.run_dir / "reviews" / "sapling.json").read_text())
    assert "tokens" not in rec["response"] and "text" not in rec["response"]
    assert fake.got[0]["zero_retention"] is True and fake.got[0]["sent_scores"] is True
    for f in Path(tmp_path).rglob("*"):                                   # the key is never written anywhere
        if f.is_file():
            assert KEY not in f.read_text(errors="ignore"), f


def test_replay_of_unchanged_text_reuses_the_answer(doc, fake):
    add(doc, "s002", after="s001", action="review", scope="document", reviewers=["sapling"])
    r1 = run_step(doc, "s002", FakeBackend([]))
    r2 = run_step(doc, "s002", FakeBackend([]), fresh=True)
    assert r1.run_dir != r2.run_dir and len(fake.got) == 1
    assert (r1.run_dir / "reviews" / "sapling.md").read_text() == (r2.run_dir / "reviews" / "sapling.md").read_text()
    assert "reused the answer" in (r2.run_dir / "call.md").read_text()


def test_another_step_on_the_same_text_reuses_the_answer(doc, fake):
    """A loop scores each new version with a Sapling-only step, then the next round's panel review reads the same
    text: the answer is reused across steps of the document (request hash match), so no second call."""
    add(doc, "s002", after="s001", action="review", scope="document", reviewers=["sapling"])
    add(doc, "s003", after="s001", action="review", scope="document", reviewers=["sapling"])
    r1 = run_step(doc, "s002", FakeBackend([]))
    r2 = run_step(doc, "s003", FakeBackend([]))
    assert len(fake.got) == 1
    assert (r1.run_dir / "reviews" / "sapling.md").read_text() == (r2.run_dir / "reviews" / "sapling.md").read_text()
    assert "reused the answer from run s002/001" in (r2.run_dir / "call.md").read_text()


def test_threshold_and_max_points_from_the_reviewer_file(fake):
    text = "engine: sapling\nthreshold: 0.3\nmax_points: 1\nmin_chars: 10\n\n# x\n"
    md, rec, _ = sapling.review(Document.parse(SAMPLE), text, [])
    assert rec["params"]["threshold"] == 0.3 and md.count("\n1. ") == 1 and "\n2. " not in md


@pytest.mark.parametrize("status,reason", [(429, "HTTP 429"), (400, "HTTP 400")])
def test_client_errors_do_not_stop_the_round(doc, fake, status, reason):
    fake.script = [(status, {"msg": "no"})]
    add(doc, "s002", after="s001", action="review", scope="document", reviewers=["sapling"])
    r = run_step(doc, "s002", FakeBackend([]))
    assert r.stop is None and len(fake.got) == 1                         # no retry on a 4xx
    assert (r.run_dir / "reviews" / "sapling.md").read_text().startswith(f"Sapling not run: {reason}")


def test_a_5xx_is_retried_once(fake):
    fake.script = [(500, {}), (200, Fake.answer(P1 + "\n\n" + P2))]
    md, rec, _ = sapling.review(Document.parse(SAMPLE), "engine: sapling\n", [], sleep=lambda s: None)
    assert len(fake.got) == 2 and "response" in rec and md.startswith("Sapling AI-text score")


def test_no_key(monkeypatch, fake):
    monkeypatch.delenv("SAPLING_API_KEY")
    monkeypatch.setattr(sapling, "_env_file", lambda: Path("/nonexistent/.env"))
    md, rec, _ = sapling.review(Document.parse(SAMPLE), "engine: sapling\n", [])
    assert md.startswith("Sapling not run: no SAPLING_API_KEY") and not fake.got


def test_short_and_low_confidence_text(fake):
    short = Document.parse("<!-- p:p1 -->\nToo short.\n")
    md, _, _ = sapling.review(short, "engine: sapling\n", [])
    assert md.startswith("Sapling not run: text too short") and not fake.got
    ans = Fake.answer(P1)
    ans.update(low_confidence=True, low_confidence_reasons=["list-shaped text"])
    fake.script = [(200, ans)]
    md, _, _ = sapling.review(Document.parse(SAMPLE), "engine: sapling\n", [])
    assert "Low confidence (list-shaped text): no points." in md


def test_sapling_is_never_a_default_reviewer_and_costs_no_model_call(tmp_doc, tmp_path):
    shutil.copytree(PERSONAS, tmp_path / "personas")
    from dockitchen.engine.improve import default_reviewers
    from dockitchen.engine.replay import model_calls as _model_calls
    assert "sapling" not in default_reviewers()
    st = Step(id="s002", body="", path=tmp_path / "x.md", action="review", scope="document", after="s001",
              reviewers=["writing-editor", "sapling"])
    assert _model_calls(st) == 1


def test_points_parse_like_other_reviewers(fake):
    from dockitchen.engine.reviews import parse_points
    md, _, _ = sapling.review(Document.parse(SAMPLE), "engine: sapling\n", [])
    pts = parse_points(md, "sapling")
    assert [p.severity for p in pts] == ["high", "medium"] and pts[0].quote.startswith("In today")
