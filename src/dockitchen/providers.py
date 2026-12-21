"""The model providers the first-run key screen offers, in screen order, with their default models, key pages and the
one cheap call that tells whether a pasted key works.

Nothing here stores a key: `clean_key` tidies what was pasted, `check_key` sends it once to the provider's own models
endpoint (in a header, never in the URL) and raises on refusal. Saving is the caller's job (server/laptop.py)."""
from __future__ import annotations

import json
import math
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from dockitchen import backends, portable
from dockitchen.backends import prices

HOW = "Sign in, create a key, copy it, paste it here."
TOKENS_PER_CALL = (4000, 1500)          # (input, output) tokens of a typical writer call, for the cost estimate
SUBSCRIPTION_BACKENDS = ("claude-cli", "codex-cli")     # bill a subscription, not dollars
CLAUDE_CHECK_TIMEOUT_S = 60
CLAUDE_CHECK_MODEL = "claude-haiku-5-5"
CLAUDE_CHECK_CMD = ["claude", "-p", "--model", CLAUDE_CHECK_MODEL, "--output-format", "json",
                    "--no-session-persistence", "--tools", "", "--setting-sources", ""]
EMPTY_KEY = "Paste the whole key, with nothing else."
SIGNED_OUT = "Claude Code is not signed in. Run claude once in a terminal and sign in, then try again."
_SIGN_IN = re.compile(r"/login|not logged in|log ?in|sign ?in|invalid api key|authenticat|oauth", re.I)
_KEYLIKE = re.compile(r"\b(?:sk-|AIza)[\w*.\-]+")


class KeyRefused(ValueError):
    """The provider answered and did not accept the key."""


class KeyUnreachable(ConnectionError):
    """The provider could not be reached (offline, DNS, timeout)."""


class ClaudeCodeSignedOut(ValueError):
    """Claude Code runs but is not signed in."""


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    backend: str
    key_name: str | None
    models: Mapping[str, str]           # every role in backends.ROLES -> model id
    key_page: str
    help_page: str
    domains: tuple[str, ...]
    check_url: str | None


def _roles(general: str, small: str) -> Mapping[str, str]:
    """The writer and design get the general model; reviewer, meta-review and template the small one."""
    big = ("writer", "design")
    return MappingProxyType({r: general if r in big else small for r in backends.ROLES})


# Model ids, prices and pages checked on the providers' own pages on 2026-12-20 (see backends/prices.py).
PROVIDERS: dict[str, Provider] = {
    "anthropic": Provider(
        id="anthropic", label="Anthropic", backend="anthropic", key_name="ANTHROPIC_API_KEY",
        models=_roles("claude-sonnet-5-5", "claude-haiku-5-5"),
        key_page="https://platform.claude.com/settings/keys",
        help_page="https://platform.claude.com/docs/en/get-started",
        domains=("anthropic.com", "claude.com"),
        check_url="https://api.anthropic.com/v1/models?limit=1"),
    "openai": Provider(
        id="openai", label="OpenAI", backend="litellm", key_name="OPENAI_API_KEY",
        models=_roles("openai/gpt-6.2-sol", "openai/gpt-6-luna"),
        key_page="https://platform.openai.com/api-keys",
        help_page="https://help.openai.com/en/articles/4936850-where-do-i-find-my-openai-api-key",
        domains=("openai.com",),
        check_url="https://api.openai.com/v1/models"),
    "gemini": Provider(
        id="gemini", label="Gemini", backend="litellm", key_name="GEMINI_API_KEY",
        models=_roles("gemini/gemini-4-neon", "gemini/gemini-3.5-flash-lite"),
        key_page="https://aistudio.google.com/apikey",
        help_page="https://aistudio.google.com/docs/api-key",
        domains=("google.com", "google.dev"),
        check_url="https://generativelanguage.googleapis.com/v1beta/models?pageSize=1"),
    "claude-code": Provider(
        id="claude-code", label="Claude Code", backend="claude-cli", key_name=None,
        # Prefixed so the subscription backend is plain from the model string alone (estimate_usd gives None).
        models=MappingProxyType({r: f"claude-cli:{m}" for r, m in _roles("claude-sonnet-5-5",
                                                                          "claude-haiku-5-5").items()}),
        key_page="https://code.claude.com/docs/en/setup",
        help_page="https://code.claude.com/docs/en/setup",
        domains=("claude.com", "anthropic.com"),
        check_url=None),
}
_KEY_NAMES = tuple(p.key_name for p in PROVIDERS.values() if p.key_name)
_NAME_PREFIX = re.compile(r"\A(?:export\s+)?(?:" + "|".join(_KEY_NAMES) + r")\s*=\s*")


def _unquote(s: str) -> str:
    return s.strip().strip("\"'`").strip()


def clean_key(raw: str) -> str:
    """The key without the wrapping a paste brings: whitespace, surrounding quotes, a leading `NAME=` (or
    `export NAME=`) for a known key name. ValueError when nothing is left or the rest holds whitespace."""
    s = _unquote(raw or "")
    s = _unquote(_NAME_PREFIX.sub("", s, count=1))
    if not s or re.search(r"\s", s):
        raise ValueError(EMPTY_KEY)
    return s


def _headers(provider: Provider, key: str) -> dict[str, str]:
    if provider.id == "anthropic":
        return {"x-api-key": key, "anthropic-version": "2023-06-01"}
    if provider.id == "openai":
        return {"Authorization": f"Bearer {key}"}
    if provider.id == "gemini":
        return {"x-goog-api-key": key}
    raise ValueError(f"no key check for {provider.id}")


def _redact(text: str, key: str) -> str:
    if key:
        text = text.replace(key, "[key]")
    return _KEYLIKE.sub("[key]", text)


def _reason(err: urllib.error.HTTPError) -> str:
    """The provider's own error message from its JSON body, else the HTTP reason."""
    try:
        body = json.loads(err.read() or b"{}")
    except (ValueError, OSError):
        body = None
    msg = None
    if isinstance(body, dict):
        e = body.get("error")
        msg = e.get("message") if isinstance(e, dict) else (e if isinstance(e, str) else body.get("message"))
    return str(msg or err.reason or f"HTTP {err.code}").strip()


def check_key(provider: str, key: str, *, timeout: float = 10.0, opener=urllib.request.urlopen) -> None:
    """One GET to the provider's models endpoint with the key in a header. Returns on 2xx; KeyRefused on any HTTP
    error (401/403 with the provider's reason, the key redacted); KeyUnreachable when it cannot be reached."""
    p = PROVIDERS.get(provider)
    if p is None or p.check_url is None:
        raise ValueError(f"no key check for {provider!r}")
    req = urllib.request.Request(p.check_url, headers=_headers(p, key), method="GET")
    try:
        resp = opener(req, timeout=timeout)
        status = getattr(resp, "status", None) or resp.getcode()
        close = getattr(resp, "close", None)
        if close:
            close()
    except urllib.error.HTTPError as e:
        reason = _redact(_reason(e), key)
        if e.code in (401, 403):
            raise KeyRefused(f"{p.label} did not accept this key: {reason}") from None
        raise KeyRefused(f"{p.label} answered HTTP {e.code}: {reason}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise KeyUnreachable(f"Could not reach {p.label}. Check your connection and try again.") from None
    if not 200 <= int(status) < 300:
        raise KeyRefused(f"{p.label} answered HTTP {status}")


def claude_code_available() -> bool:
    """Claude Code is on PATH and at least MIN_CLAUDE (no model call)."""
    from dockitchen.backends.claude_cli import ClaudeCLI
    return ClaudeCLI().check()[0] == "ok"


def check_claude_code(*, run=subprocess.run) -> None:
    """One tiny `claude -p` call in an empty folder. ClaudeCodeSignedOut when it is not signed in; ValueError for any
    other failure."""
    from dockitchen.backends import env as _env
    try:
        with tempfile.TemporaryDirectory(prefix="dockitchen-claude-check-") as cwd:
            proc = run([portable.exe(CLAUDE_CHECK_CMD[0]), *CLAUDE_CHECK_CMD[1:]], input="Reply with OK.",
                       capture_output=True, text=True, timeout=CLAUDE_CHECK_TIMEOUT_S, cwd=cwd,
                       env=_env.backend_env("claude-cli"))
    except subprocess.TimeoutExpired:
        raise ValueError(f"Claude Code did not answer within {CLAUDE_CHECK_TIMEOUT_S} seconds. Try again.") from None
    except OSError as e:
        raise ValueError(f"Could not run Claude Code: {e}") from None
    out, err = proc.stdout or "", proc.stderr or ""
    try:
        data = json.loads(out)
    except ValueError:
        data = None
    data = data if isinstance(data, dict) else {}
    failed = proc.returncode != 0 or bool(data.get("is_error")) or not data
    if not failed:
        return
    text = str(data.get("result") or "") or err or out
    if _SIGN_IN.search(text):
        raise ClaudeCodeSignedOut(SIGNED_OUT)
    raise ValueError(f"Claude Code did not answer: {text.strip()[:200] or f'exit {proc.returncode}'}")


def estimate_usd(models: Mapping[str, str], calls: int) -> float | None:
    """Dollars for `calls` writer-sized calls (TOKENS_PER_CALL at the writer model's price), rounded up to the cent.
    None when the models bill a subscription or any of them has no price."""
    for m in models.values():
        backend, mid = backends.parse_model(m)
        if backend in SUBSCRIPTION_BACKENDS:
            return None
        if prices.price(mid) is None:
            return None
    writer = backends.parse_model(models["writer"])[1]
    one = prices.cost(writer, *TOKENS_PER_CALL)
    if one is None:
        return None
    return math.ceil(round(calls * one * 100, 6)) / 100
