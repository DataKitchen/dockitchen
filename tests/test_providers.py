"""The first-run key screen's providers: links, default models and prices, key cleaning, key checks. No test calls a
provider: the opener and `run` are fakes."""
from __future__ import annotations

import io
import json
import socket
import subprocess
import time
import urllib.error
from urllib.parse import urlsplit

import pytest

from dockitchen import backends, providers
from dockitchen.backends import prices
from dockitchen.providers import (
    HOW, PROVIDERS, TOKENS_PER_CALL, ClaudeCodeSignedOut, KeyRefused, KeyUnreachable, check_claude_code, check_key,
    clean_key, estimate_usd,
)

FAKE = "sk-ant-test-0000000000000000"
FAKES = {"anthropic": FAKE, "openai": "sk-proj-test-0000000000000000", "gemini": "AIzaTest00000000000000000"}


def test_screen_order_and_backends():
    assert list(PROVIDERS) == ["anthropic", "openai", "gemini", "claude-code"]
    assert [p.backend for p in PROVIDERS.values()] == ["anthropic", "litellm", "litellm", "claude-cli"]
    assert [p.key_name for p in PROVIDERS.values()] == ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", None]
    assert PROVIDERS["claude-code"].check_url is None
    assert HOW == "Sign in, create a key, copy it, paste it here."


def test_links_are_https_on_the_providers_own_domain():
    for p in PROVIDERS.values():
        for url in (p.key_page, p.help_page):
            u = urlsplit(url)
            assert u.scheme == "https" and any(u.hostname == d or u.hostname.endswith("." + d) for d in p.domains)
        if p.check_url:
            assert urlsplit(p.check_url).scheme == "https"


def test_every_default_model_is_priced():
    for p in PROVIDERS.values():
        if p.backend in ("anthropic", "litellm"):
            assert all(prices.price(backends.parse_model(m)[1]) for m in p.models.values())


def test_every_role_has_a_model():
    assert all(set(p.models) == set(backends.ROLES) for p in PROVIDERS.values())


def test_anthropic_and_claude_code_defaults():
    a = PROVIDERS["anthropic"].models
    assert a["writer"] == a["design"] == "claude-sonnet-5-5"
    assert a["reviewer"] == a["meta-review"] == a["template"] == "claude-haiku-5-5"
    c = PROVIDERS["claude-code"].models
    assert {r: backends.parse_model(m) for r, m in c.items()} == {r: ("claude-cli", m) for r, m in a.items()}


def test_litellm_models_carry_their_provider_prefix():
    assert all(m.startswith("openai/") for m in PROVIDERS["openai"].models.values())
    assert all(m.startswith("gemini/") for m in PROVIDERS["gemini"].models.values())


def test_clean_key_strips_wrapping():       # Review Focus 2
    assert clean_key('  "sk-ant-abc"\n') == "sk-ant-abc" and clean_key("ANTHROPIC_API_KEY=sk-ant-abc") == "sk-ant-abc"
    assert clean_key("export OPENAI_API_KEY='sk-abc'\r\n") == "sk-abc"
    assert clean_key("GEMINI_API_KEY = \"AIzaabc\"") == "AIzaabc"
    assert clean_key("'sk-ant-abc'") == "sk-ant-abc"
    with pytest.raises(ValueError, match="Paste the whole key, with nothing else."):
        clean_key("sk ant")
    for empty in ("", "  \n", '""', "ANTHROPIC_API_KEY="):
        with pytest.raises(ValueError, match="Paste the whole key"):
            clean_key(empty)


def test_clean_key_keeps_an_unknown_name_prefix():
    with pytest.raises(ValueError):
        clean_key("MY KEY=sk-abc")
    assert clean_key("OTHER=sk-abc") == "OTHER=sk-abc"


class Opener:
    """A fake urlopen: records the Request, then answers or raises."""

    def __init__(self, answer=None, exc=None):
        self.answer, self.exc, self.seen = answer, exc, []

    def __call__(self, req, timeout=None):
        self.seen.append((req, timeout))
        if self.exc is not None:
            raise self.exc
        return self.answer or Resp(200)


class Resp(io.BytesIO):
    def __init__(self, status, body=b"{}"):
        super().__init__(body)
        self.status = status

    def getcode(self):
        return self.status


def http_error(url, code, body):
    return urllib.error.HTTPError(url, code, "Unauthorized", {}, io.BytesIO(json.dumps(body).encode()))


def test_check_key_passes_on_2xx():
    op = Opener()
    check_key("anthropic", FAKE, opener=op)
    req, timeout = op.seen[0]
    assert req.get_method() == "GET" and timeout == 10.0
    assert req.full_url == "https://api.anthropic.com/v1/models?limit=1"
    assert req.get_header("X-api-key") == FAKE and req.get_header("Anthropic-version") == "2023-06-01"


def test_check_key_refused_names_provider_reason_without_key():
    url = PROVIDERS["anthropic"].check_url
    op = Opener(exc=http_error(url, 401, {"type": "error", "error": {"type": "authentication_error",
                                                                      "message": "invalid x-api-key"}}))
    with pytest.raises(KeyRefused) as e:
        check_key("anthropic", FAKE, opener=op)
    assert str(e.value) == "Anthropic did not accept this key: invalid x-api-key"


def test_check_key_refusal_redacts_the_key():
    key = "sk-proj-abcdefghijklmnopqrstuvwxyz0123"
    msg = f"Incorrect API key provided: {key}. You can find your API key at the keys page."
    op = Opener(exc=http_error(PROVIDERS["openai"].check_url, 401, {"error": {"message": msg}}))
    with pytest.raises(KeyRefused) as e:
        check_key("openai", key, opener=op)
    assert key not in str(e.value) and "abcdefghij" not in str(e.value)
    assert str(e.value).startswith("OpenAI did not accept this key: Incorrect API key provided:")
    partial = "Incorrect API key provided: sk-proj-****0123."
    op = Opener(exc=http_error(PROVIDERS["openai"].check_url, 401, {"error": {"message": partial}}))
    with pytest.raises(KeyRefused) as e:
        check_key("openai", key, opener=op)
    assert "0123" not in str(e.value)


def test_check_key_403_without_json_uses_the_reason():
    err = urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b"<html>no</html>"))
    with pytest.raises(KeyRefused, match="^Gemini did not accept this key: Forbidden$"):
        check_key("gemini", "AIzafake", opener=Opener(exc=err))


@pytest.mark.parametrize("code", [429, 500, 503, 529])
def test_check_key_busy_provider_is_retryable_not_refused(code):
    err = http_error("u", code, {"error": {"message": "overloaded"}})
    with pytest.raises(KeyUnreachable) as e:
        check_key("openai", "sk-fake", opener=Opener(exc=err))
    assert str(e.value) == "OpenAI is busy right now. Try again in a minute."
    assert not isinstance(e.value, KeyRefused)


def test_check_key_other_http_error_names_the_status():
    err = http_error("u", 404, {"error": {"message": "not found"}})
    with pytest.raises(KeyRefused) as e:
        check_key("openai", "sk-fake", opener=Opener(exc=err))
    assert str(e.value) == "OpenAI answered HTTP 404: not found"


def test_check_key_has_one_deadline_for_the_whole_check():      # Review Focus 3
    def slow(req, timeout=None):
        time.sleep(3)
        return Resp(200)
    start = time.monotonic()
    with pytest.raises(KeyUnreachable, match="^Could not reach Gemini. Check your connection and try again.$"):
        check_key("gemini", FAKES["gemini"], timeout=0.2, opener=slow)
    assert time.monotonic() - start < 1.5


@pytest.mark.parametrize("pid,key,other", [("openai", FAKE, "Anthropic"), ("anthropic", FAKES["openai"], "OpenAI"),
                                           ("anthropic", FAKES["gemini"], "Gemini"), ("gemini", "sk-abc", "OpenAI")])
def test_wrong_provider_key_is_named_before_any_call(pid, key, other):     # Review Focus 2
    op = Opener()
    with pytest.raises(KeyRefused) as e:
        check_key(pid, key, opener=op)
    assert str(e.value).startswith(f"This looks like a{'n' if other[0] in 'AEIOU' else ''} {other} key.")
    assert key not in str(e.value) and op.seen == []
    assert providers.key_owner(key) == {"Anthropic": "anthropic", "OpenAI": "openai", "Gemini": "gemini"}[other]
    assert providers.key_owner("plain-key-123") is None


def test_curly_quotes_and_odd_characters():
    assert clean_key("\u201csk-ant-abc\u201d") == "sk-ant-abc"
    assert clean_key("\u2018sk-ant-abc\u2019\u00a0") == "sk-ant-abc"
    for bad in ("sk-ant-\u00e9abc", "sk-ant-abc\u200b", "sk\u2011ant-abc"):
        with pytest.raises(ValueError) as e:
            clean_key(bad)
        assert bad not in str(e.value) and "character" in str(e.value)


@pytest.mark.parametrize("key", ["sk-ant-abc\n", "sk-ant-\u201cabc", "sk-ant-abc\r\nX-Evil: 1"])
def test_check_key_unclean_key_is_refused_plainly_without_quoting_it(key):
    op = Opener()
    with pytest.raises(KeyRefused) as e:
        check_key("anthropic", key, opener=op)
    assert key.strip() not in str(e.value) and e.value.__cause__ is None and e.value.__context__ is None
    assert op.seen == []


def test_check_key_opener_value_error_becomes_plain_refusal():
    op = Opener(exc=UnicodeEncodeError("latin-1", "sk-ant-secret", 0, 1, "ordinal not in range"))
    with pytest.raises(KeyRefused) as e:
        check_key("anthropic", FAKE, opener=op)
    assert "secret" not in str(e.value) and e.value.__cause__ is None and e.value.__suppress_context__


@pytest.mark.parametrize("exc", [socket.timeout("timed out"), TimeoutError(),
                                 urllib.error.URLError("nodename nor servname provided"),
                                 ConnectionResetError()])
def test_check_key_unreachable_times_out_plainly(exc):     # Review Focus 3
    op = Opener(exc=exc)
    with pytest.raises(KeyUnreachable) as e:
        check_key("openai", "sk-fake", opener=op)
    assert str(e.value) == "Could not reach OpenAI. Check your connection and try again."
    assert op.seen[0][1] == 10.0


@pytest.mark.parametrize("pid,header", [("anthropic", "X-api-key"), ("openai", "Authorization"),
                                        ("gemini", "X-goog-api-key")])
def test_check_key_sends_key_in_header_not_url(pid, header):
    op = Opener()
    key = FAKES[pid]
    check_key(pid, key, opener=op)
    req = op.seen[0][0]
    assert key not in req.full_url and req.full_url == PROVIDERS[pid].check_url
    assert req.get_header(header) == (f"Bearer {key}" if pid == "openai" else key)


def test_check_key_refuses_claude_code_and_unknown():
    with pytest.raises(ValueError):
        check_key("claude-code", "x", opener=Opener())
    with pytest.raises(ValueError):
        check_key("nope", "x", opener=Opener())


def fake_run(stdout="", returncode=0, record=None, exc=None):
    def run(cmd, **kw):
        if record is not None:
            record.append((cmd, kw))
        if exc is not None:
            raise exc
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr="")
    return run


def test_check_claude_code_ok_and_command():
    seen = []
    check_claude_code(run=fake_run(json.dumps({"is_error": False, "result": "OK"}), record=seen))
    cmd, kw = seen[0]
    assert cmd[1:] == ["-p", "--model", "claude-haiku-5-5", "--output-format", "json", "--no-session-persistence",
                       "--tools", "", "--setting-sources", ""]
    assert kw["input"] == "Reply with OK." and kw["timeout"] == 60 and kw["cwd"]


def test_claude_code_signed_out_message():
    out = json.dumps({"type": "result", "is_error": True, "result": "Invalid API key · Please run /login"})
    for rc in (0, 1):
        with pytest.raises(ClaudeCodeSignedOut) as e:
            check_claude_code(run=fake_run(out, returncode=rc))
        assert str(e.value) == ("Claude Code is not signed in. Run claude once in a terminal and sign in, then try "
                                "again.")


def test_claude_code_unrelated_login_mention_is_not_signed_out():
    out = json.dumps({"is_error": True, "result": "Could not sign in to the proxy: connection refused"})
    with pytest.raises(ValueError) as e:
        check_claude_code(run=fake_run(out))
    assert not isinstance(e.value, ClaudeCodeSignedOut)


def test_claude_code_other_failures_are_plain_value_errors():
    with pytest.raises(ValueError) as e:
        check_claude_code(run=fake_run(exc=subprocess.TimeoutExpired("claude", 60)))
    assert not isinstance(e.value, ClaudeCodeSignedOut)
    with pytest.raises(ValueError):
        check_claude_code(run=fake_run(exc=FileNotFoundError("claude")))
    with pytest.raises(ValueError):
        check_claude_code(run=fake_run(json.dumps({"is_error": True, "result": "Overloaded"})))


def test_claude_code_available(monkeypatch):
    from dockitchen.backends import claude_cli
    monkeypatch.setattr(claude_cli.ClaudeCLI, "check", lambda self: ("ok", "2.1.3"))
    assert providers.claude_code_available()
    monkeypatch.setattr(claude_cli.ClaudeCLI, "check", lambda self: ("failed", "claude 2.0.1 is older than 2.1.0"))
    assert not providers.claude_code_available()
    monkeypatch.setattr(claude_cli.ClaudeCLI, "check", lambda self: ("skipped", "not on PATH"))
    assert not providers.claude_code_available()


def test_estimate_usd_rounds_up_and_none_for_subscription():
    assert TOKENS_PER_CALL == (4000, 1500)
    # Sonnet 5.5: 4000 * $2 + 1500 * $10 per million = $0.023 a call
    assert estimate_usd(PROVIDERS["anthropic"].models, 1) == 0.03
    assert estimate_usd(PROVIDERS["anthropic"].models, 10) == 0.23
    assert estimate_usd(PROVIDERS["anthropic"].models, 100) == 2.30
    assert estimate_usd(PROVIDERS["anthropic"].models, 0) == 0.0
    assert estimate_usd(PROVIDERS["claude-code"].models, 10) is None
    assert estimate_usd({**PROVIDERS["anthropic"].models, "writer": "claude-new-9"}, 10) is None
    for pid in ("openai", "gemini"):
        assert estimate_usd(PROVIDERS[pid].models, 10) > 0
