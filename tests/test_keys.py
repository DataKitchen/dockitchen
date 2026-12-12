"""keys.get / keys.set with a fake `keyring` module (Step 2.2b Task 5). Never the real keychain."""
import sys
import types

import pytest

from dockitchen import keys


@pytest.fixture
def fake_keyring(monkeypatch):
    store = {}
    mod = types.ModuleType("keyring")
    mod.get_password = lambda service, name: store.get((service, name))
    mod.set_password = lambda service, name, value: store.__setitem__((service, name), value)
    monkeypatch.setitem(sys.modules, "keyring", mod)
    return store


def test_env_beats_keychain(fake_keyring, monkeypatch):
    fake_keyring[("dockitchen", "OPENAI_API_KEY")] = "from-keychain"
    monkeypatch.setenv("OPENAI_API_KEY", "from-env")
    assert keys.get("OPENAI_API_KEY") == "from-env"
    monkeypatch.delenv("OPENAI_API_KEY")
    assert keys.get("OPENAI_API_KEY") == "from-keychain"


def test_empty_env_falls_to_keychain(fake_keyring, monkeypatch):
    fake_keyring[("dockitchen", "GEMINI_API_KEY")] = "kc"
    monkeypatch.setenv("GEMINI_API_KEY", "")
    assert keys.get("GEMINI_API_KEY") == "kc"


def test_missing_everywhere_is_none(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert keys.get("OPENAI_API_KEY") is None            # keyring not importable (conftest)


def test_keyring_error_is_swallowed(monkeypatch):
    mod = types.ModuleType("keyring")

    def boom(service, name):
        raise RuntimeError("locked")
    mod.get_password = boom
    monkeypatch.setitem(sys.modules, "keyring", mod)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert keys.get("OPENAI_API_KEY") is None


def test_set_without_keyring_raises():
    with pytest.raises(keys.KeyStoreMissing) as e:
        keys.set("ANTHROPIC_API_KEY", "x")
    assert str(e.value) == "install dockitchen[keyring] or set ANTHROPIC_API_KEY in your environment"


def test_set_stores_under_service(fake_keyring):
    keys.set("ANTHROPIC_API_KEY", "sk-1")
    assert fake_keyring == {("dockitchen", "ANTHROPIC_API_KEY"): "sk-1"}


def test_export_known_uses_keychain(fake_keyring, monkeypatch):
    fake_keyring[("dockitchen", "OPENROUTER_API_KEY")] = "or-key"
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    keys.export_known()
    import os
    assert os.environ["OPENROUTER_API_KEY"] == "or-key"
    monkeypatch.delenv("OPENROUTER_API_KEY")


def test_export_known_never_exports_anthropic_key(fake_keyring, monkeypatch):
    fake_keyring[("dockitchen", "ANTHROPIC_API_KEY")] = "sk-ant"
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    keys.export_known()
    import os
    assert "ANTHROPIC_API_KEY" not in os.environ
    assert keys.get("ANTHROPIC_API_KEY") == "sk-ant"
