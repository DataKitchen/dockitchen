"""The `litellm` backend: any provider litellm supports, an optional extra (`pip install dockitchen[litellm]`)."""
from __future__ import annotations

import importlib.util
import os
import time
from datetime import datetime

from dockitchen import keys

from . import BackendError, Completion, contract_completion, limits, prices

MAX_TOKENS = 16000
NO_PKG = "install dockitchen[litellm]"


# litellm's provider prefix -> the variable that holds its key. A model with no prefix (or an unknown one) gets no key
# from DocKitchen: litellm then uses its own lookup (its environment and config), so no keychain key is ever sent to a
# provider DocKitchen only guessed.
PROVIDER_KEYS = {"openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY", "openrouter": "OPENROUTER_API_KEY",
                 "anthropic": "ANTHROPIC_API_KEY"}


def _key_args(model: str) -> dict[str, str]:
    """`api_key=` (or `api_base=` for ollama) for this call, from keys.get: the environment, then the keychain. Passed
    per call and never written to os.environ, so no child process inherits a keychain key. {} when there is none
    (litellm then looks the key up itself), and always {} for a model with no provider prefix."""
    provider = model.split("/", 1)[0] if "/" in model else None
    if provider == "ollama":
        base = keys.get("OLLAMA_API_BASE")
        return {"api_base": base} if base else {}
    name = PROVIDER_KEYS.get(provider)
    value = keys.get(name) if name else None
    return {"api_key": value} if value else {}


def _redact(text: str, extra: tuple[str, ...] = ()) -> str:
    """Hide the value of any known key in the environment and of the key passed to this call."""
    for value in (*(os.environ.get(name) for name in keys.KNOWN), *extra):
        if value:
            text = text.replace(value, "***")
    return text


class LiteLLMBackend:
    name = "litellm"

    def check(self) -> tuple[str, str]:
        if importlib.util.find_spec("litellm") is None:
            return "skipped", NO_PKG
        return "ok", "litellm installed"

    def complete(self, system: str, user: str, model: str,
                 read_dirs: list[str] | None = None) -> Completion:
        canned = contract_completion(model)
        if canned is not None:
            return canned
        if read_dirs:
            raise BackendError("litellm backend can't read files; use claude-cli or anthropic "
                               "for reviewers that see images")
        try:
            import litellm
        except ImportError:
            raise BackendError(f"the litellm backend needs the package: {NO_PKG} "
                               "(or pick another backend: dockitchen connect model)") from None
        prices.refuse_unpriced(model)       # litellm bills dollars (it can route to anthropic/...)
        auth = _key_args(model)
        start = time.monotonic()
        try:
            resp = litellm.completion(
                model=model, max_tokens=MAX_TOKENS,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}], **auth)
            text = resp.choices[0].message.content or ""
        except Exception as e:  # litellm raises provider-specific classes
            msg = _redact(str(e), tuple(auth.values()))
            found = limits.detect(self.name, limits.http_error_text(e), datetime.now().astimezone())
            if found:
                raise found from None
            raise BackendError(f"{type(e).__name__}: {msg}", stderr=msg) from None
        usage = getattr(resp, "usage", None)
        used = getattr(resp, "model", None) or model
        tokens_in = getattr(usage, "prompt_tokens", None) or 0
        tokens_out = getattr(usage, "completion_tokens", None) or 0
        try:
            cost = litellm.completion_cost(resp)
            cost = float(cost) if cost is not None else None
        except Exception:
            cost = None
        if cost is None:        # litellm cannot price it: prices.py, so the call still counts toward the API budget
            cost = prices.charge(used, model, tokens_in, tokens_out)
        return Completion(text=text, model=used, input_tokens=tokens_in, output_tokens=tokens_out,
                          duration_s=time.monotonic() - start, command=[], cost_usd=cost)
