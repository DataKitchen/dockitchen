"""The litellm backend against a fake `litellm` module (Step 2.2b Task 4). Never a real call."""
import importlib.util
import sys
from types import SimpleNamespace as NS

import pytest

from dockitchen.backends import BackendError, get_backend
from fakecli import make_cli


def _use(monkeypatch, cost=0.0123, raises=None, cost_raises=False):
    calls = []

    def completion(**kw):
        calls.append(kw)
        if raises:
            raise raises
        return NS(choices=[NS(message=NS(content="hello"))], model="openai/gpt-5",
                  usage=NS(prompt_tokens=120, completion_tokens=45))

    def completion_cost(resp):
        if cost_raises:
            raise ValueError("model not mapped")
        return cost

    monkeypatch.setitem(sys.modules, "litellm", NS(completion=completion, completion_cost=completion_cost))
    return calls


def test_request_shape_and_mapping(monkeypatch):
    calls = _use(monkeypatch)
    c = get_backend("litellm").complete("SYS", "USER", "openai/gpt-5")
    assert calls == [{"model": "openai/gpt-5", "max_tokens": 16000,
                      "messages": [{"role": "system", "content": "SYS"}, {"role": "user", "content": "USER"}]}]
    assert (c.text, c.input_tokens, c.output_tokens, c.cost_usd) == ("hello", 120, 45, 0.0123)
    assert c.model == "openai/gpt-5"


def test_prefix_stripped_through_backend_for(monkeypatch):
    from dockitchen.backends import backend_for
    calls = _use(monkeypatch)
    b, model_id = backend_for("litellm:openai/gpt-5")
    b.complete("s", "u", model_id)
    assert calls[0]["model"] == "openai/gpt-5"


def test_cost_failure_is_none(monkeypatch):
    _use(monkeypatch, cost_raises=True)
    assert get_backend("litellm").complete("s", "u", "m").cost_usd is None


def test_call_failure_is_backend_error(monkeypatch):
    _use(monkeypatch, raises=RuntimeError("boom"))
    with pytest.raises(BackendError, match="boom"):
        get_backend("litellm").complete("s", "u", "m")


def test_read_dirs_refused(monkeypatch):
    calls = _use(monkeypatch)
    with pytest.raises(BackendError, match="litellm backend can't read files; use claude-cli or anthropic"):
        get_backend("litellm").complete("s", "u", "m", read_dirs=["/x"])
    assert calls == []


def test_check_skipped_without_package(monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: None)
    assert get_backend("litellm").check() == ("skipped", "install dockitchen[litellm]")


def test_check_ok_with_package(monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: object())
    assert get_backend("litellm").check()[0] == "ok"


def test_missing_package_message(monkeypatch):
    monkeypatch.setitem(sys.modules, "litellm", None)
    with pytest.raises(BackendError, match=r"dockitchen\[litellm\]"):
        get_backend("litellm").complete("s", "u", "m")


def test_error_redacts_known_keys(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-123")
    _use(monkeypatch, raises=RuntimeError("bad auth sk-secret-123 rejected"))
    with pytest.raises(BackendError) as e:
        get_backend("litellm").complete("s", "u", "m")
    assert "sk-secret-123" not in str(e.value) and "sk-secret-123" not in e.value.stderr
    assert "***" in str(e.value)


CANARY = "sk-canary-from-keychain-4242"


@pytest.fixture
def keychain(monkeypatch):
    """A fake keyring holding CANARY under OPENAI_API_KEY; the environment holds no model key."""
    import types
    store = {("dockitchen", "OPENAI_API_KEY"): CANARY}
    mod = types.ModuleType("keyring")
    mod.get_password = lambda service, name: store.get((service, name))
    monkeypatch.setitem(sys.modules, "keyring", mod)
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "OLLAMA_API_BASE"):
        monkeypatch.delenv(k, raising=False)
    return store


def _env_dump_script(bindir, name, out):
    return make_cli(bindir, name, f"import os, sys\nopen({str(out)!r}, 'a').write(repr(dict(os.environ)))\nsys.exit(1)\n")


def test_keychain_key_is_passed_per_call_never_put_in_the_environment(monkeypatch, keychain, tmp_path):
    """I4: a keychain key goes to litellm as api_key= for that call only. os.environ never holds it, so no child the
    engine starts later (codex exec, claude -p, a legacy venv step, a plugin step) can see it."""
    import os
    import subprocess
    calls = _use(monkeypatch)
    get_backend("litellm").complete("s", "u", "openai/gpt-5")
    assert calls[0]["api_key"] == CANARY
    get_backend("litellm").complete("s", "u", "gemini/gemini-3")
    assert "api_key" not in calls[1]                      # no GEMINI key anywhere: litellm's own lookup decides
    assert CANARY not in repr(dict(os.environ))
    bindir, dump = tmp_path / "bin", tmp_path / "env.txt"
    bindir.mkdir()
    codex = _env_dump_script(bindir, "codex", dump)
    _env_dump_script(bindir, "claude", dump)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    for backend in ("codex-cli", "claude-cli"):
        with pytest.raises(BackendError):
            get_backend(backend).complete("s", "u", "m")
    subprocess.run([str(codex)], check=False)   # any other child of this process
    seen = dump.read_text()
    assert seen.count("'PATH'") == 3 and CANARY not in seen


def test_error_redacts_a_keychain_key(monkeypatch, keychain):
    _use(monkeypatch, raises=RuntimeError(f"bad auth {CANARY} rejected"))
    with pytest.raises(BackendError) as e:
        get_backend("litellm").complete("s", "u", "openai/gpt-5")
    assert CANARY not in str(e.value) and CANARY not in e.value.stderr


@pytest.mark.parametrize("model, var, kwarg", [
    ("openai/gpt-5", "OPENAI_API_KEY", "api_key"),
    ("gemini/gemini-3", "GEMINI_API_KEY", "api_key"),
    ("openrouter/x/y", "OPENROUTER_API_KEY", "api_key"),
    ("anthropic/claude-sonnet-5-5", "ANTHROPIC_API_KEY", "api_key"),
    ("ollama/llama3", "OLLAMA_API_BASE", "api_base"),
])
def test_key_for_each_provider(monkeypatch, keychain, model, var, kwarg):
    keychain.clear()
    keychain[("dockitchen", var)] = "v-" + var
    calls = _use(monkeypatch)
    get_backend("litellm").complete("s", "u", model)
    assert calls[0][kwarg] == "v-" + var


def test_a_model_with_no_provider_prefix_gets_no_guessed_key(monkeypatch, keychain):
    """Re-review 3: `gpt-5` names no provider, so no keychain key is guessed for it; litellm uses its own lookup."""
    calls = _use(monkeypatch)
    get_backend("litellm").complete("s", "u", "gpt-5")
    get_backend("litellm").complete("s", "u", "mystery/model")
    assert "api_key" not in calls[0] and "api_key" not in calls[1] and CANARY not in repr(calls)


# --- fix round 4: server jobs never make uncounted litellm calls ---

def test_server_job_refuses_an_unpriced_model_before_any_request(monkeypatch):
    calls = _use(monkeypatch)
    monkeypatch.setenv("DOCKITCHEN_SERVER_JOB", "1")
    with pytest.raises(BackendError) as e:
        get_backend("litellm").complete("S", "U", "openai/gpt-new")
    assert "openai/gpt-new" in str(e.value) and "prices.py" in str(e.value) and "uncounted" in str(e.value)
    assert calls == []


def _reply(monkeypatch, model, cost=None):
    calls = []

    def completion(**kw):
        calls.append(kw)
        return NS(choices=[NS(message=NS(content="hi"))], model=model,
                  usage=NS(prompt_tokens=1000, completion_tokens=500))

    monkeypatch.setitem(sys.modules, "litellm", NS(completion=completion, completion_cost=lambda resp: cost))
    return calls


def test_server_job_priced_model_goes_through_and_is_charged_from_prices(monkeypatch):
    calls = _reply(monkeypatch, "anthropic/claude-sonnet-5-5", cost=None)      # litellm reports no cost
    monkeypatch.setenv("DOCKITCHEN_SERVER_JOB", "1")
    c = get_backend("litellm").complete("S", "U", "anthropic/claude-sonnet-5-5")
    assert calls and c.text == "hi"
    assert c.cost_usd == pytest.approx((1000 * 2.0 + 500 * 10.0) / 1_000_000)


def test_fallback_to_an_unpriced_reply_model_is_charged_at_the_requested_price(monkeypatch):
    _reply(monkeypatch, "anthropic/claude-mystery-1", cost=None)
    c = get_backend("litellm").complete("S", "U", "anthropic/claude-sonnet-5-5")
    assert c.model == "anthropic/claude-mystery-1"
    assert c.cost_usd == pytest.approx((1000 * 2.0 + 500 * 10.0) / 1_000_000)
