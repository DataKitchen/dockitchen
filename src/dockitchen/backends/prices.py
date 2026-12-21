"""Model prices, USD per million tokens: (input, output, cache read). Cache write is 1.25x input (Anthropic's rule;
the litellm backend reports no cache writes).

The dollar-billed backends (`anthropic`, `litellm`) price their calls here, and under a server job (DOCKITCHEN_SERVER_JOB,
set by server/executor.py) both refuse a model this file cannot price before any request (`refuse_unpriced`), so no
call escapes the monthly API budget."""
from __future__ import annotations

import os

PRICES = {
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-fable-5-2": (8.0, 40.0, 0.20),
    # The first-run screen's OpenAI and Gemini defaults (providers.py), keyed as litellm names them. Standard tier,
    # short-context rates, checked 2026-12-20.
    # https://developers.openai.com/api/docs/pricing (2026-12-20)
    "openai/gpt-6.2-sol": (2.0, 10.0, 0.10),
    "openai/gpt-6-luna": (0.10, 0.50, 0.01),
    # https://aistudio.google.com/docs/pricing (2026-12-20); paid tier, text input
    "gemini/gemini-4-neon": (3.0, 15.0, 0.15),
    "gemini/gemini-3.5-flash-lite": (0.30, 2.50, 0.03),
}
CACHE_WRITE_FACTOR = 1.25
SERVER_JOB = "DOCKITCHEN_SERVER_JOB"      # set in the env of every job worker the server starts (server/executor.py)


def price(model: str) -> tuple[float, float, float] | None:
    """The model's prices; litellm's `anthropic/<id>` is priced as `<id>`. Another provider's model is priced only by
    its own entry here (these are Anthropic's prices)."""
    p = PRICES.get(model)
    if p is None and model.startswith("anthropic/"):
        p = PRICES.get(model.removeprefix("anthropic/"))
    return p


def refuse_unpriced(model: str) -> None:
    """Under a server job, a BackendError for a model with no price here: the server makes no uncounted API calls.
    Called by every dollar-billed backend before it sends anything."""
    if os.environ.get(SERVER_JOB) and price(model) is None:
        from . import BackendError
        raise BackendError(f"model {model} has no price in src/dockitchen/backends/prices.py; the server will not "
                           "make uncounted API calls (add a price line for it)")


def cost(model: str, input_tokens: int, output_tokens: int, cache_creation: int = 0,
         cache_read: int = 0) -> float | None:
    """USD for one call, or None for a model without a known price. input_tokens excludes the cache counts."""
    p = price(model)
    if p is None:
        return None
    in_price, out_price, cache_price = p
    return (input_tokens * in_price + cache_creation * CACHE_WRITE_FACTOR * in_price
            + cache_read * cache_price + output_tokens * out_price) / 1_000_000


def charge(used: str, requested: str, input_tokens: int, output_tokens: int, cache_creation: int = 0,
           cache_read: int = 0) -> float | None:
    """USD for a call that asked for `requested` and was answered by `used` (a server-side fallback may differ): at
    `used`'s price, else at `requested`'s, so a fallback to a model with no price is still counted."""
    model = used if price(used) is not None else requested
    return cost(model, input_tokens, output_tokens, cache_creation, cache_read)
