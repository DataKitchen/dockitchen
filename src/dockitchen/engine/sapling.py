"""Sapling AI-text reviewer: a reviewer with no model call (templates plan, "Next: Sapling AI-text reviewer").

A reviewer file whose first line is `engine: sapling` runs here instead of `claude -p`. It sends the draft's
paragraphs as plain text to Sapling's AI detector and writes `reviews/sapling.md` in the numbered-point format the
other reviewers use (one point per sentence at or above the threshold, highest first), plus `reviews/sapling.json`
with the request hash and Sapling's answer (without the text, tokens or token probabilities).

- Replay: a run whose request hash (sent text, params, endpoint) matches an earlier run of any step in the same
  document reuses that run's stored answer and makes no call.
- Key: SAPLING_API_KEY from the environment or the repo's .env. Never written to any file or log.
- Privacy: every call sends zero_retention, so Sapling keeps no copy.
- Failures (no key, network, 4xx/5xx, 429) never stop the round: one retry for timeouts and 5xx, then the review
  says "Sapling not run: <reason>" and the other reviewers' points go ahead.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from pathlib import Path
from typing import Callable, Optional

from .document import Document
from .store import sha

ENDPOINT = "https://api.sapling.ai/api/v1/aidetect"
DEFAULTS = {"threshold": 0.75, "high": 0.9, "max_points": 8, "min_chars": 300}
_KEEP = ("score", "ai_fraction", "verdict", "low_confidence", "low_confidence_reasons", "version", "language")


def params_from(text: str) -> dict:
    """`key: value` lines at the top of the reviewer file (until the first blank line), over DEFAULTS."""
    out = dict(DEFAULTS)
    for line in text.splitlines():
        if not line.strip():
            break
        k, _, v = line.partition(":")
        k, v = k.strip(), v.strip()
        if k in ("threshold", "high"):
            out[k] = float(v)
        elif k in ("max_points", "min_chars"):
            out[k] = int(v)
    return out


def _env_file() -> Path:
    """The workspace's .env (SAPLING_API_KEY=...)."""
    from dockitchen.workspace import settings
    return settings().root / ".env"


def api_key() -> Optional[str]:
    k = os.environ.get("SAPLING_API_KEY")
    if k:
        return k.strip()
    env = _env_file()
    if env.is_file():
        for line in env.read_text().splitlines():
            if line.startswith("SAPLING_API_KEY="):
                return line.split("=", 1)[1].strip().strip("'\"") or None
    return None


_CODE = re.compile(r"```.*?```", re.S)
_IMG = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_TAG = re.compile(r"<[^>]+>")
_MARK = re.compile(r"(\*\*|__|\*|_|`)")


def _plain(md: str) -> str:
    md = _IMG.sub("", _CODE.sub("", md))
    lines = []
    for line in md.splitlines():
        s = line.strip()
        if not s or s.startswith("|"):                       # tables read as lists and trip low_confidence
            continue
        s = re.sub(r"^([-*+]|\d+[.)])\s+", "", s)            # list markers
        s = re.sub(r"^>\s*", "", s)
        lines.append(s)
    text = " ".join(lines)
    text = _MARK.sub("", _TAG.sub("", _LINK.sub(r"\1", text)))
    return re.sub(r"\s+", " ", text).strip()


def plain_text(doc: Document) -> tuple[str, list[tuple[int, int, str]]]:
    """The paragraphs as plain text (titles, headings, images and code left out), blank-line separated, and the
    (start, end, paragraph id) span of each, so a sentence's offset names its paragraph."""
    parts, spans, pos = [], [], 0
    for e in doc.elements:
        if e.kind != "paragraph":
            continue
        t = _plain(e.text)
        if not t:
            continue
        if parts:
            pos += 2
        spans.append((pos, pos + len(t), e.id))
        parts.append(t)
        pos += len(t)
    return "\n\n".join(parts), spans


def request_hash(text: str, params: dict) -> str:
    return sha(json.dumps({"endpoint": ENDPOINT, "text": text, "params": params}, sort_keys=True))


def _post(text: str, key: str, url: str, timeout: float = 60) -> dict:
    body = json.dumps({"key": key, "text": text, "sent_scores": True, "zero_retention": True}).encode()
    headers = {"Content-Type": "application/json"}
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)  # noqa: S310
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (call() allows http(s) only)
        return json.load(r)


def call(text: str, key: str, url: Optional[str] = None, sleep: Callable[[float], None] = time.sleep) -> dict:
    """Sapling's answer, slimmed. One retry for a timeout or a 5xx. Raises RuntimeError with a short reason (never
    the key) when it cannot get one."""
    url = url or os.environ.get("SAPLING_URL") or ENDPOINT
    if urlsplit(url).scheme not in ("http", "https"):         # never a file: or other scheme urlopen would follow
        raise RuntimeError("the Sapling address is not an http or https address")
    last = ""
    for attempt in (1, 2):
        try:
            r = _post(text, key, url)
            out = {k: r[k] for k in _KEEP if k in r}
            out["sentence_scores"] = [{k: s.get(k) for k in ("sentence", "score", "start", "end")}
                                      for s in r.get("sentence_scores") or []]
            return out
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}" + (" (rate limit or the key's allowance used up)" if e.code == 429 else "")
            if e.code < 500:
                break
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = f"network: {getattr(e, 'reason', e)}"
        except ValueError:
            last = "Sapling's answer was not JSON"
            break
        if attempt == 1:
            sleep(2)
    raise RuntimeError(last or "unknown error")


def _pid(spans, start) -> str:
    for a, b, pid in spans:
        if a <= (start or 0) < b + 1:
            return pid
    return ""


def render(resp: dict, spans, params: dict) -> str:
    """reviews/sapling.md: a score line, then numbered points (or "No points")."""
    head = (f"Sapling AI-text score: {resp.get('score', 0):.2f} overall (1 = reads as AI), "
            f"{resp.get('ai_fraction', 0):.0%} of the text in sentences scoring 0.5 or more, "
            f"verdict {resp.get('verdict', '?')}.")
    if resp.get("low_confidence"):
        why = ", ".join(resp.get("low_confidence_reasons") or []) or "short or list-shaped text"
        return f"{head}\nLow confidence ({why}): no points.\n"
    hits = sorted((s for s in resp.get("sentence_scores") or [] if (s.get("score") or 0) >= params["threshold"]),
                  key=lambda s: -s["score"])[:params["max_points"]]
    if not hits:
        return f"{head}\nNo points: no sentence scores {params['threshold']:.2f} or more.\n"
    lines = [head, "", "Sentences that read most like AI. Sapling's sentence scores are noisy: rewrite one only if "
             "it also sounds generic to you (filler, stock phrases, empty claims); leave plain, specific "
             "sentences alone.", ""]
    for i, s in enumerate(hits, 1):
        sev = "high" if s["score"] >= params["high"] else "medium"
        pid = _pid(spans, s.get("start"))
        where = f"{pid} " if pid else ""
        lines.append(f'{i}. [{sev}] {where}"{s["sentence"].strip()}" scores {s["score"]:.2f} as AI; '
                     f"rewrite in the writer's own voice if it reads as generic.")
    return "\n".join(lines) + "\n"


def review(doc: Document, persona_text: str, prior: list[Path], key: Optional[str] = None,
           url: Optional[str] = None, sleep: Callable[[float], None] = time.sleep) -> tuple[str, dict, str]:
    """(review markdown, sapling.json record, a log line). `prior` are earlier runs' reviews/sapling.json files (any step of the document)."""
    params = params_from(persona_text)
    text, spans = plain_text(doc)
    h = request_hash(text, params)
    rec = {"request_hash": h, "params": params, "chars": len(text), "endpoint": ENDPOINT}
    if len(text) < params["min_chars"]:
        rec["skipped"] = f"text too short ({len(text)} characters, under {params['min_chars']})"
        return f"Sapling not run: {rec['skipped']}.\n", rec, f"sapling: skipped, {rec['skipped']}"
    for p in prior:
        try:
            old = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if old.get("request_hash") == h and "response" in old:
            rec["response"], rec["reused_from"] = old["response"], f"{p.parents[3].name}/{p.parent.parent.name}"
            return render(old["response"], spans, params), rec, f"sapling: reused the answer from run {rec['reused_from']} (no call)"
    key = key if key is not None else api_key()
    if not key:
        rec["error"] = "no SAPLING_API_KEY in the environment or .env"
        return f"Sapling not run: {rec['error']}.\n", rec, f"sapling: NOT RUN, {rec['error']}"
    try:
        rec["response"] = call(text, key, url, sleep)
    except RuntimeError as e:
        rec["error"] = str(e)
        return f"Sapling not run: {e}.\n", rec, f"sapling: NOT RUN, {e}"
    return (render(rec["response"], spans, params), rec,
            f"sapling: 1 call, {len(text)} characters, score {rec['response'].get('score', 0):.2f}")


def score_of(run_dir: Path) -> Optional[float]:
    """The overall score a review run's Sapling reviewer got, for the canvas; None when it did not run."""
    try:
        return float(json.loads((Path(run_dir) / "reviews" / "sapling.json").read_text())["response"]["score"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
