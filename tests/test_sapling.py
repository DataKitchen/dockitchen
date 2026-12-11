"""Sapling AI-text reviewer (templates plan, "Next: Sapling AI-text reviewer"), against a local fake Sapling."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from dockitchen.engine import sapling
from dockitchen.engine.document import Document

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


def test_plain_text_keeps_paragraphs_only_and_maps_offsets():
    text, spans = sapling.plain_text(Document.parse(SAMPLE))
    assert "Why tests beat vibes" not in text and "Introduction" not in text and "select 1" not in text
    assert "Slack alert" in text and "https://" not in text
    assert [pid for *_, pid in spans] == ["p1", "p2"]
    a, b, _ = spans[1]
    assert text[a:b].startswith("I spent last Tuesday")


def test_threshold_and_max_points_from_the_reviewer_file(fake):
    text = "engine: sapling\nthreshold: 0.3\nmax_points: 1\nmin_chars: 10\n\n# x\n"
    md, rec, _ = sapling.review(Document.parse(SAMPLE), text, [])
    assert rec["params"]["threshold"] == 0.3 and md.count("\n1. ") == 1 and "\n2. " not in md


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


def test_points_parse_like_other_reviewers(fake):
    from dockitchen.engine.reviews import parse_points
    md, _, _ = sapling.review(Document.parse(SAMPLE), "engine: sapling\n", [])
    pts = parse_points(md, "sapling")
    assert [p.severity for p in pts] == ["high", "medium"] and pts[0].quote.startswith("In today")
