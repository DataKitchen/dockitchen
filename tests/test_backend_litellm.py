"""The litellm backend against a fake `litellm` module (Step 2.2b Task 4). Never a real call."""
import importlib.util
import sys
from types import SimpleNamespace as NS

import pytest

from dockitchen.backends import BackendError, get_backend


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


def test_exports_known_keys_before_call(monkeypatch):
    from dockitchen import keys
    seen = []
    monkeypatch.setattr(keys, "export_known", lambda: seen.append(1))
    _use(monkeypatch)
    get_backend("litellm").complete("s", "u", "m")
    assert seen == [1]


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


def test_export_known_fills_missing_only(monkeypatch):
    from dockitchen import keys
    monkeypatch.setenv("OPENAI_API_KEY", "keep")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(keys, "get", lambda n: {"GEMINI_API_KEY": "g", "OPENAI_API_KEY": "other"}.get(n))
    keys.export_known()
    import os
    assert os.environ["OPENAI_API_KEY"] == "keep" and os.environ["GEMINI_API_KEY"] == "g"
    monkeypatch.delenv("GEMINI_API_KEY")


def test_error_redacts_known_keys(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-123")
    _use(monkeypatch, raises=RuntimeError("bad auth sk-secret-123 rejected"))
    with pytest.raises(BackendError) as e:
        get_backend("litellm").complete("s", "u", "m")
    assert "sk-secret-123" not in str(e.value) and "sk-secret-123" not in e.value.stderr
    assert "***" in str(e.value)
