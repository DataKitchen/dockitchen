"""The `anthropic` backend: the official SDK, an optional extra (`pip install dockitchen[anthropic]`)."""
from __future__ import annotations

import base64
import importlib.util
import json
import time
from datetime import datetime
from pathlib import Path

from dockitchen import keys

from . import BackendError, Completion, contract_completion, limits, prices

MAX_TOKENS = 64000
BETAS = ["server-side-fallback-2026-07-01"]
MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
               ".gif": "image/gif"}       # explicit: mimetypes does not know .webp on every Python
IMAGE_SUFFIXES = tuple(MEDIA_TYPES)
NO_KEY = "no ANTHROPIC_API_KEY (dockitchen connect model anthropic)"
NO_SDK = "install dockitchen[anthropic]"


def _n(usage, field: str) -> int:
    return getattr(usage, field, None) or 0


def _images(read_dirs: list[str] | None) -> list[dict]:
    files = sorted(p for d in read_dirs or [] for p in Path(d).iterdir()
                   if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES)
    blocks = []
    for p in files:
        media = MEDIA_TYPES[p.suffix.lower()]
        data = base64.standard_b64encode(p.read_bytes()).decode("ascii")
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": data}})
    return blocks


def _http_error(e: Exception) -> str:
    """An SDK error as the JSON `limits.detect` reads for this backend: {"status", "headers", "body"}; "" for a
    non-HTTP error."""
    status = getattr(e, "status_code", None)
    if status is None:
        return ""
    resp = getattr(e, "response", None)
    headers = dict(getattr(resp, "headers", None) or {})
    body = getattr(e, "body", None)
    return json.dumps({"status": status, "headers": headers, "body": body if isinstance(body, dict) else {}})


class AnthropicBackend:
    name = "anthropic"

    def check(self) -> tuple[str, str]:
        if importlib.util.find_spec("anthropic") is None:
            return "skipped", NO_SDK
        if not keys.get("ANTHROPIC_API_KEY"):
            return "skipped", NO_KEY
        return "ok", "ANTHROPIC_API_KEY set"

    def price(self, model: str) -> tuple[float, float, float] | None:
        return prices.price(model)

    def complete(self, system: str, user: str, model: str,
                 read_dirs: list[str] | None = None) -> Completion:
        canned = contract_completion(model)
        if canned is not None:
            return canned
        try:
            import anthropic
        except ImportError:
            raise BackendError(f"the anthropic backend needs the SDK: {NO_SDK} "
                               "(or pick another backend: dockitchen connect model)") from None
        key = keys.get("ANTHROPIC_API_KEY")
        if not key:
            raise BackendError(f"{NO_KEY}: set ANTHROPIC_API_KEY or run `dockitchen connect model anthropic`")
        start = time.monotonic()
        try:
            content = [*_images(read_dirs), {"type": "text", "text": user}]     # an unreadable image: a BackendError
            client = anthropic.Anthropic(api_key=key)
            with client.beta.messages.stream(
                    model=model, max_tokens=MAX_TOKENS,
                    system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                    messages=[{"role": "user", "content": content}],
                    betas=BETAS, fallbacks="default") as stream:
                msg = stream.get_final_message()
        except BackendError:
            raise
        except Exception as e:  # the SDK's error classes all derive from Exception
            found = limits.detect(self.name, _http_error(e), datetime.now().astimezone())
            if found:
                raise found from e
            raise BackendError(f"{type(e).__name__}: {e}", stderr=str(e)) from e
        stop = getattr(msg, "stop_reason", None)
        if stop == "refusal":
            details = getattr(msg, "stop_details", None)
            category = (details.get("category") if isinstance(details, dict)
                        else getattr(details, "category", None)) or "unspecified"
            raise BackendError(f"model declined: {category}")
        if stop == "max_tokens":
            raise BackendError("output hit max_tokens")
        text = "".join(getattr(b, "text", "") or "" for b in msg.content
                       if getattr(b, "type", None) == "text")
        usage = msg.usage
        plain, created, read = (_n(usage, "input_tokens"), _n(usage, "cache_creation_input_tokens"),
                                _n(usage, "cache_read_input_tokens"))
        out = _n(usage, "output_tokens")
        used = getattr(msg, "model", None) or model
        return Completion(text=text, model=used, input_tokens=plain + created + read, output_tokens=out,
                          duration_s=time.monotonic() - start, command=[],
                          cost_usd=prices.cost(used, plain, out, created, read))
