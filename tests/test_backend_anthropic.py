"""The anthropic backend against a fake `anthropic` module (Step 2.2b Task 3). Never a real call."""
import sys
from types import SimpleNamespace as NS

import pytest

from dockitchen import backends
from dockitchen.backends import BackendError, anthropic_api, get_backend, prices


class _Stream:
    def __init__(self, msg):
        self.msg = msg

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.msg


def _fake(msg=None, raises=None):
    calls = []
    msg = msg or NS(stop_reason="end_turn", model="claude-sonnet-5-5", content=[NS(type="text", text="hello")],
                    usage=NS(input_tokens=1000, output_tokens=500, cache_creation_input_tokens=200,
                             cache_read_input_tokens=3000))

    def stream(**kw):
        calls.append(kw)
        if raises:
            raise raises
        return _Stream(msg)

    class Anthropic:
        def __init__(self, api_key=None):
            calls.append({"api_key": api_key})
            self.beta = NS(messages=NS(stream=stream))

    return NS(Anthropic=Anthropic), calls


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")


def _use(monkeypatch, **kw):
    mod, calls = _fake(**kw)
    monkeypatch.setitem(sys.modules, "anthropic", mod)
    return calls


def test_request_shape(monkeypatch):
    calls = _use(monkeypatch)
    c = get_backend("anthropic").complete("SYS", "USER", "claude-sonnet-5-5")
    assert calls[0] == {"api_key": "sk-test"}
    kw = calls[1]
    assert kw["max_tokens"] == 64000 and kw["model"] == "claude-sonnet-5-5"
    assert kw["system"] == [{"type": "text", "text": "SYS", "cache_control": {"type": "ephemeral"}}]
    assert kw["messages"] == [{"role": "user", "content": [{"type": "text", "text": "USER"}]}]
    assert kw["betas"] == ["server-side-fallback-2026-07-01"] and kw["fallbacks"] == "default"
    assert not {"thinking", "temperature", "top_p", "budget_tokens"} & set(kw)
    assert c.text == "hello" and c.model == "claude-sonnet-5-5"
    assert c.input_tokens == 4200 and c.output_tokens == 500


def test_cost_sonnet(monkeypatch):
    _use(monkeypatch)
    c = get_backend("anthropic").complete("s", "u", "claude-sonnet-5-5")
    # 1000*2 + 200*1.25*2 + 3000*0.10 + 500*10 = 2000+500+300+5000 per MTok
    assert c.cost_usd == pytest.approx(7800 / 1_000_000)


def test_unknown_model_cost_none(monkeypatch):
    msg = NS(stop_reason="end_turn", model="mystery-1", content=[NS(type="text", text="x")],
             usage=NS(input_tokens=5, output_tokens=6, cache_creation_input_tokens=None, cache_read_input_tokens=None))
    _use(monkeypatch, msg=msg)
    c = get_backend("anthropic").complete("s", "u", "mystery-1")
    assert c.cost_usd is None and c.input_tokens == 5 and c.output_tokens == 6 and c.model == "mystery-1"
    assert prices.price("mystery-1") is None
    assert get_backend("anthropic").price("claude-opus-5-5") == (4.0, 20.0, 0.20)


def test_images_from_read_dirs(monkeypatch, tmp_path):
    (tmp_path / "b.png").write_bytes(b"PNG")
    (tmp_path / "a.jpg").write_bytes(b"JPG")
    (tmp_path / "notes.txt").write_text("skip")
    calls = _use(monkeypatch)
    get_backend("anthropic").complete("s", "u", "claude-sonnet-5-5", read_dirs=[str(tmp_path)])
    content = calls[1]["messages"][0]["content"]
    assert [b["type"] for b in content] == ["image", "image", "text"]
    assert content[0]["source"] == {"type": "base64", "media_type": "image/jpeg", "data": "SlBH"}
    assert content[1]["source"]["media_type"] == "image/png"


def test_media_type_map_is_explicit(monkeypatch, tmp_path):
    """T3-2: mimetypes does not know .webp on every Python; the backend uses its own map."""
    import mimetypes
    for name in ("a.webp", "b.GIF", "c.jpeg", "d.PNG"):
        (tmp_path / name).write_bytes(b"x")
    monkeypatch.setattr(mimetypes, "guess_type", lambda *a, **k: (None, None))
    calls = _use(monkeypatch)
    get_backend("anthropic").complete("s", "u", "claude-sonnet-5-5", read_dirs=[str(tmp_path)])
    types = [b["source"]["media_type"] for b in calls[1]["messages"][0]["content"] if b["type"] == "image"]
    assert types == ["image/webp", "image/gif", "image/jpeg", "image/png"]


def test_an_unreadable_image_is_a_backend_error(monkeypatch, tmp_path):
    """T3-1: an image that cannot be read (here: a folder that is gone) stops the step, never a traceback."""
    _use(monkeypatch)
    with pytest.raises(BackendError, match="FileNotFoundError"):
        get_backend("anthropic").complete("s", "u", "claude-sonnet-5-5", read_dirs=[str(tmp_path / "gone")])


def test_refusal_and_max_tokens(monkeypatch):
    refusal = NS(stop_reason="refusal", stop_details=NS(category="cyber"), content=[], usage=NS())
    _use(monkeypatch, msg=refusal)
    with pytest.raises(BackendError, match="model declined: cyber"):
        get_backend("anthropic").complete("s", "u", "m")
    _use(monkeypatch, msg=NS(stop_reason="max_tokens", content=[], usage=NS()))
    with pytest.raises(BackendError, match="output hit max_tokens"):
        get_backend("anthropic").complete("s", "u", "m")


def test_sdk_error_names_class(monkeypatch):
    class RateLimitError(Exception):
        pass
    _use(monkeypatch, raises=RateLimitError("slow down"))
    with pytest.raises(BackendError, match="RateLimitError"):
        get_backend("anthropic").complete("s", "u", "m")


def test_missing_key_names_connect(monkeypatch):
    _use(monkeypatch)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    with pytest.raises(BackendError, match="dockitchen connect model"):
        get_backend("anthropic").complete("s", "u", "m")


def test_check(monkeypatch):
    b = get_backend("anthropic")
    monkeypatch.setitem(sys.modules, "anthropic", None)  # import fails; find_spec on a None entry raises
    monkeypatch.setattr(anthropic_api.importlib.util, "find_spec", lambda n: None)
    assert b.check() == ("skipped", "install dockitchen[anthropic]")
    monkeypatch.setattr(anthropic_api.importlib.util, "find_spec", lambda n: object())
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert b.check() == ("skipped", "no ANTHROPIC_API_KEY (dockitchen connect model anthropic)")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert b.check()[0] == "ok"


def test_missing_module_complete(monkeypatch):
    monkeypatch.setitem(sys.modules, "anthropic", None)
    with pytest.raises(BackendError, match=r"dockitchen\[anthropic\]"):
        get_backend("anthropic").complete("s", "u", "m")


def test_routed_by_prefix():
    b, model = backends.backend_for("anthropic:claude-sonnet-5-5")
    assert b.name == "anthropic" and model == "claude-sonnet-5-5"


# --- server jobs: no uncounted API calls ---

def test_server_job_refuses_an_unpriced_model_before_any_request(monkeypatch):
    calls = _use(monkeypatch)
    monkeypatch.setenv("DOCKITCHEN_SERVER_JOB", "1")
    with pytest.raises(BackendError) as e:
        get_backend("anthropic").complete("S", "U", "claude-new-9")
    assert "claude-new-9" in str(e.value) and "prices.py" in str(e.value) and "uncounted" in str(e.value)
    assert calls == []                                  # not even a client was made


def test_server_job_priced_model_goes_through(monkeypatch):
    calls = _use(monkeypatch)
    monkeypatch.setenv("DOCKITCHEN_SERVER_JOB", "1")
    c = get_backend("anthropic").complete("S", "U", "claude-sonnet-5-5")
    assert c.text == "hello" and calls


def test_outside_a_server_job_an_unpriced_model_is_unchanged(monkeypatch):
    calls = _use(monkeypatch)
    monkeypatch.delenv("DOCKITCHEN_SERVER_JOB", raising=False)
    c = get_backend("anthropic").complete("S", "U", "claude-new-9")
    assert c.text == "hello" and calls


def test_fallback_to_an_unpriced_reply_model_is_charged_at_the_requested_price(monkeypatch):
    msg = NS(stop_reason="end_turn", model="claude-mystery-1", content=[NS(type="text", text="x")],
             usage=NS(input_tokens=1000, output_tokens=500, cache_creation_input_tokens=200,
                      cache_read_input_tokens=3000))
    _use(monkeypatch, msg=msg)
    c = get_backend("anthropic").complete("s", "u", "claude-sonnet-5-5")
    assert c.model == "claude-mystery-1"
    assert c.cost_usd == pytest.approx(7800 / 1_000_000)        # sonnet's price, as test_cost_sonnet
