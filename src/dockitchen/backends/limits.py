"""Usage-limit detection (Step 2.6 M0, Task 9): a model backend that has hit its plan or rate limit says so in its own
words. `detect` reads those words; a hit becomes a `UsageLimitError`, which no layer turns into a generic failure: the
command exits 75 and a job ends `paused`, so the server can wait for `resets_at` instead of retrying.

Wordings, per backend (each has a fixture under tests/fixtures/usage_limits/; a real message seen later is a new fixture):
  claude-cli   `5-hour limit reached ∙ resets 3pm` (also `... resets Dec 20, 3pm`), and the older
               `Claude AI usage limit reached|<unix seconds>`
  codex-cli    `You've hit your usage limit. ... try again at Dec 20th, 2026 3:12 PM.`
  anthropic    HTTP 429, a `retry-after` header (seconds); litellm the same; both pass `http_error_text(e)` JSON, judged
  litellm      by status 429 / class RateLimitError, never by message text
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from . import BackendError

USAGE_LIMIT_EXIT = 75       # sysexits EX_TEMPFAIL: the same call may succeed later


class UsageLimitError(BackendError):
    exit_code = USAGE_LIMIT_EXIT        # jsonout.py and cli.main read this without importing the backends

    def __init__(self, message: str, backend: str, resets_at: datetime | None = None, stderr: str = ""):
        super().__init__(message, stderr=stderr)
        self.backend = backend
        self.resets_at = resets_at

    def as_object(self) -> dict:
        """The CLI's error object for exit 75."""
        return {"error": str(self), "usage_limit": {"backend": self.backend,
                                                    "resets_at": self.resets_at.isoformat() if self.resets_at else None},
                "code": USAGE_LIMIT_EXIT}


_CLAUDE_HIT = re.compile(r"\b(?:\d+-hour|weekly|session|usage) limit reached|usage limit reached", re.I)
_CLAUDE_EPOCH = re.compile(r"usage limit reached\s*\|\s*(\d{9,11})\b", re.I)
_CLAUDE_RESETS = re.compile(r"resets?\s+(?:(?P<mon>[A-Z][a-z]{2})[a-z]*\.?\s+(?P<day>\d{1,2}),?\s+)?"
                            r"(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>[ap]m)", re.I)
_CODEX_HIT = re.compile(r"hit your usage limit|^\s*ERROR:.*usage limit", re.I | re.M)   # not echoed prompt text
_CODEX_AT = re.compile(r"try again at\s+(?P<mon>[A-Z][a-z]{2})[a-z]*\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+"
                       r"(?:(?P<year>\d{4}),?\s+)?(?P<h>\d{1,2}):(?P<m>\d{2})\s*(?P<ap>[AP]M)", re.I)
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"], 1)}


def _hour(h: str, ap: str) -> int:
    return int(h) % 12 + (12 if ap.lower() == "pm" else 0)


def _clock(m: re.Match, now: datetime) -> datetime | None:
    """The time a `resets ...` / `try again at ...` clause names, in `now`'s zone: with no date, today at that hour
    (tomorrow when that has passed); with a date but no year, this year (next when that has passed)."""
    g = m.groupdict()
    try:
        return _clock_at(g, now)
    except (ValueError, KeyError, OverflowError):      # Feb 29, a word that is no month: no reset time, still a limit
        return None


def _clock_at(g: dict, now: datetime) -> datetime:
    hour, minute = _hour(g["h"], g["ap"]), int(g.get("m") or 0)
    if not g.get("mon"):
        t = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return t if t > now else t + timedelta(days=1)
    month, day = _MONTHS[g["mon"][:3].lower()], int(g["day"])
    year = int(g.get("year") or now.year)
    t = now.replace(year=year, month=month, day=day, hour=hour, minute=minute, second=0, microsecond=0)
    if not g.get("year") and t <= now:
        t = t.replace(year=year + 1)
    return t


def _claude(text: str, now: datetime) -> tuple[bool, datetime | None]:
    m = _CLAUDE_EPOCH.search(text)
    if m:
        return True, datetime.fromtimestamp(int(m.group(1)), tz=now.tzinfo)
    if not _CLAUDE_HIT.search(text):
        return False, None
    r = _CLAUDE_RESETS.search(text)
    return True, _clock(r, now) if r else None


def _codex(text: str, now: datetime) -> tuple[bool, datetime | None]:
    if not _CODEX_HIT.search(text):
        return False, None
    r = _CODEX_AT.search(text)
    return True, _clock(r, now) if r else None


def http_error_text(e: Exception) -> str:
    """An SDK error as the JSON `detect` reads for the HTTP backends: {"status", "type", "headers", "body"}; the
    status and the exception's class name are what is judged, never the message text (it may quote request content)."""
    resp = getattr(e, "response", None)
    headers = dict(getattr(resp, "headers", None) or {})
    body = getattr(e, "body", None)
    return json.dumps({"status": getattr(e, "status_code", None), "type": type(e).__name__, "headers": headers,
                       "body": body if isinstance(body, dict) else {}}, default=str)


def _http(text: str, now: datetime) -> tuple[bool, datetime | None]:
    """An API's rate limit, from `http_error_text`'s JSON: status 429, or the exception class RateLimitError, or the
    body's error type rate_limit_error. Free text is never matched."""
    try:
        obj = json.loads(text)
    except ValueError:
        return False, None
    if not isinstance(obj, dict):
        return False, None
    headers = {str(k).lower(): v for k, v in (obj.get("headers") or {}).items()}
    body = obj.get("body")
    err = body.get("error") if isinstance(body, dict) else None
    limited = (obj.get("status") == 429 or obj.get("type") == "RateLimitError"
               or (isinstance(err, dict) and err.get("type") == "rate_limit_error"))
    if not limited:
        return False, None
    try:
        return True, now + timedelta(seconds=int(float(headers["retry-after"])))
    except (KeyError, ValueError, TypeError):
        return True, None


_DETECTORS = {"claude-cli": _claude, "claude_cli": _claude, "codex-cli": _codex, "anthropic": _http,
              "litellm": _http}


def detect(backend: str, text: str, now: datetime) -> UsageLimitError | None:
    """A UsageLimitError when `text` (what the backend printed or raised) says its limit is reached, else None.
    `now` is aware, in the zone a clock time like `3pm` is read in."""
    fn = _DETECTORS.get(backend)
    if fn is None or not text:
        return None
    try:
        hit, resets_at = fn(text, now)
    except Exception:  # noqa: BLE001 - detection never fails a call: an unreadable message is not a limit
        return None
    if not hit:
        return None
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "usage limit reached")
    return UsageLimitError(f"{backend} usage limit reached: {first[:200]}", backend, resets_at, stderr=text)
