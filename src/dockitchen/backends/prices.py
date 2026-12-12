"""Anthropic model prices, USD per million tokens: (input, output, cache read). Cache write is 1.25x input."""
from __future__ import annotations

PRICES = {
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-fable-5-2": (8.0, 40.0, 0.20),
}
CACHE_WRITE_FACTOR = 1.25


def price(model: str) -> tuple[float, float, float] | None:
    return PRICES.get(model)


def cost(model: str, input_tokens: int, output_tokens: int, cache_creation: int = 0,
         cache_read: int = 0) -> float | None:
    """USD for one call, or None for a model without a known price. input_tokens excludes the cache counts."""
    p = price(model)
    if p is None:
        return None
    in_price, out_price, cache_price = p
    return (input_tokens * in_price + cache_creation * CACHE_WRITE_FACTOR * in_price
            + cache_read * cache_price + output_tokens * out_price) / 1_000_000
