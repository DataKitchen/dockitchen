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
import threading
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
ODD_CHARACTER = ("The key has a character a key cannot have. Copy it again straight from the provider's page and "
                 "paste it here.")
SIGNED_OUT = "Claude Code is not signed in. Run claude once in a terminal and sign in, then try again."
# What Claude Code prints when it is not signed in (or its sign-in expired). Kept narrow, so an unrelated failure that
# merely mentions logging in is not reported as signed out.
_SIGN_IN = re.compile(r"please run /login|not logged in|invalid api key|oauth token (?:has )?expired"
                      r"|authentication_error", re.I)
# The shape of each provider's keys, most specific first: an sk-ant- key is Anthropic's, any other sk- key OpenAI's.
_SHAPES = (("anthropic", re.compile(r"\Ask-ant-")), ("openai", re.compile(r"\Ask-")), ("gemini", re.compile(r"\AAIza")))
_QUOTES = "\"'`\u201c\u201d\u2018\u2019\u00ab\u00bb\u2032\u2033"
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
    return s.strip().strip(_QUOTES).strip()


def _printable(s: str) -> bool:
    return all("!" <= c <= "~" for c in s)


def clean_key(raw: str) -> str:
    """The key without the wrapping a paste brings: whitespace, surrounding quotes, a leading `NAME=` (or
    `export NAME=`) for a known key name; straight or curly quotes. ValueError when nothing is left, the rest holds
    whitespace, or a character outside printable ASCII (no provider's key has one)."""
    s = _unquote(raw or "")
    s = _unquote(_NAME_PREFIX.sub("", s, count=1))
    if not s or re.search(r"\s", s):
        raise ValueError(EMPTY_KEY)
    if not _printable(s):
        raise ValueError(ODD_CHARACTER)
    return s


def key_owner(key: str) -> str | None:
    """The provider whose key shape this key has, or None when the shape says nothing."""
    return next((pid for pid, shape in _SHAPES if shape.match(key)), None)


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


def _call(opener, req, timeout: float, out: list) -> None:
    """The request, run in a worker thread so the whole check (DNS, connect, read) has one deadline. Puts
    ("ok", status), ("http", code, reason text) or ("error", exception) in `out`."""
    try:
        resp = opener(req, timeout=timeout)
        try:
            out.append(("ok", getattr(resp, "status", None) or resp.getcode()))
        finally:
            close = getattr(resp, "close", None)
            if close:
                close()
    except urllib.error.HTTPError as e:
        out.append(("http", e.code, _reason(e)))
    except BaseException as e:      # noqa: BLE001 - reported to the caller as plain words, never re-raised
        out.append(("error", e))


def check_key(provider: str, key: str, *, timeout: float = 10.0, opener=urllib.request.urlopen) -> None:
    """One GET to the provider's models endpoint with the key in a header, all of it within `timeout` seconds.
    Returns on 2xx. KeyRefused for a key the provider refuses (401/403, its reason with the key redacted), for another
    provider's key shape or a key no header can carry (both before any call); KeyUnreachable when the provider cannot
    be reached in time or is busy (429, 5xx). No message quotes the key and no exception chains one that holds it."""
    p = PROVIDERS.get(provider)
    if p is None or p.check_url is None:
        raise ValueError(f"no key check for {provider!r}")
    if not key or not _printable(key):
        raise KeyRefused(EMPTY_KEY if not key or re.search(r"\s", key) else ODD_CHARACTER)
    owner = key_owner(key)
    if owner is not None and owner != provider:
        other = PROVIDERS[owner].label
        raise KeyRefused(f"This looks like a{'n' if other[0] in 'AEIOU' else ''} {other} key. Pick {other}, or paste "
                         f"your {p.label} key.")
    unreachable = f"Could not reach {p.label}. Check your connection and try again."
    try:
        # S310: check_url is a fixed https address
        req = urllib.request.Request(p.check_url, headers=_headers(p, key), method="GET")  # noqa: S310
    except ValueError:
        raise KeyRefused(ODD_CHARACTER) from None
    out: list = []
    worker = threading.Thread(target=_call, args=(opener, req, timeout, out), daemon=True,
                              name=f"key-check-{provider}")
    worker.start()
    worker.join(timeout)
    if worker.is_alive() or not out:
        raise KeyUnreachable(unreachable)
    kind, *rest = out[0]
    if kind == "error":
        if isinstance(rest[0], (ValueError, UnicodeError)):     # a header the key made invalid; never quote it
            raise KeyRefused(ODD_CHARACTER) from None
        raise KeyUnreachable(unreachable) from None
    code = int(rest[0])
    if kind == "ok" and 200 <= code < 300:
        return
    if code == 429 or code >= 500:
        raise KeyUnreachable(f"{p.label} is busy right now. Try again in a minute.")
    reason = _redact(rest[1], key) if kind == "http" else f"HTTP {code}"
    if code in (401, 403):
        raise KeyRefused(f"{p.label} did not accept this key: {reason}")
    raise KeyRefused(f"{p.label} answered HTTP {code}: {reason}")


def claude_code_available() -> bool:
    """Claude Code is on PATH and at least MIN_CLAUDE (no model call)."""
    from dockitchen.backends.claude_cli import ClaudeCLI
    return ClaudeCLI().check()[0] == "ok"


def check_claude_code(*, run=subprocess.run, env: Mapping[str, str] | None = None) -> None:
    """One tiny `claude -p` call in an empty folder. ClaudeCodeSignedOut when it is not signed in; ValueError for any
    other failure. `env`: the call's environment (default: the claude-cli backend's, from this process)."""
    from dockitchen.backends import env as _env
    try:
        with tempfile.TemporaryDirectory(prefix="dockitchen-claude-check-") as cwd:
            proc = run([portable.exe(CLAUDE_CHECK_CMD[0]), *CLAUDE_CHECK_CMD[1:]], input="Reply with OK.",
                       capture_output=True, text=True, timeout=CLAUDE_CHECK_TIMEOUT_S, cwd=cwd,
                       env=dict(env) if env is not None else _env.backend_env("claude-cli"))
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


# The roles each kind of first-draft call runs on (templates_lib.call_count's keys): the draft, the template's own
# steps and the apply step write; each reviewer reviews; the meta-review picks.
CALL_ROLES = {"draft": "writer", "steps": "writer", "apply": "writer", "reviewers": "reviewer", "meta": "meta-review"}


def estimate_calls_usd(models: Mapping[str, str], calls: Mapping[str, int]) -> float | None:
    """Dollars for a first draft's calls (`templates_lib.call_count(t)`: {draft, steps, reviewers, meta, apply, ...}),
    each priced at its own role's model (CALL_ROLES; TOKENS_PER_CALL each), summed, then rounded up to the cent.
    A role missing from `models` uses the writer's. None when the models bill a subscription or any has no price."""
    for m in models.values():
        backend, mid = backends.parse_model(m)
        if backend in SUBSCRIPTION_BACKENDS or prices.price(mid) is None:
            return None
    total = 0.0
    for kind, role in CALL_ROLES.items():
        n = int(calls.get(kind) or 0)
        if not n:
            continue
        one = prices.cost(backends.parse_model(models.get(role) or models["writer"])[1], *TOKENS_PER_CALL)
        if one is None:
            return None
        total += n * one
    return math.ceil(round(total * 100, 6)) / 100
