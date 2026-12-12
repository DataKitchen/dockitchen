"""The `litellm` backend: any provider litellm supports, an optional extra (`pip install dockitchen[litellm]`)."""
from __future__ import annotations

import importlib.util
import os
import time

from dockitchen import keys

from . import BackendError, Completion, contract_completion

MAX_TOKENS = 16000
NO_PKG = "install dockitchen[litellm]"


def _redact(text: str) -> str:
    """Hide the value of any known key in the environment."""
    for name in keys.KNOWN:
        value = os.environ.get(name)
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
        keys.export_known()
        start = time.monotonic()
        try:
            resp = litellm.completion(
                model=model, max_tokens=MAX_TOKENS,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
            text = resp.choices[0].message.content or ""
        except Exception as e:  # litellm raises provider-specific classes
            msg = _redact(str(e))
            raise BackendError(f"{type(e).__name__}: {msg}", stderr=msg) from None
        usage = getattr(resp, "usage", None)
        try:
            cost = litellm.completion_cost(resp)
            cost = float(cost) if cost is not None else None
        except Exception:
            cost = None
        return Completion(text=text, model=getattr(resp, "model", None) or model,
                          input_tokens=getattr(usage, "prompt_tokens", None) or 0,
                          output_tokens=getattr(usage, "completion_tokens", None) or 0,
                          duration_s=time.monotonic() - start, command=[], cost_usd=cost)
