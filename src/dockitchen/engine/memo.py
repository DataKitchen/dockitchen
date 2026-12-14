"""Read caches that never serve stale data (0.2.2: the app's Documents and Templates pages were slow).

Two caches, both safe across the app server's threads:

- `safe_load(text)`: `yaml.safe_load` of a string, cached by the string itself. The same text always parses to the
  same value, so a hit is never stale, whatever the file's mtime; each call gets its own deep copy, so a caller may
  change what it gets. A text that does not parse is not cached (the error is raised again each time). Bounded:
  MAX_ENTRIES texts and MAX_CHARS characters in all (least recently used go first); a text over MAX_TEXT is parsed
  every time. Callers use it for the files they read; model output and other one-off texts call `yaml.safe_load`.
- `scope()`: a per-call memo for one read-only computation (a canvas build, a document's state, a page's listing).
  Inside it, `remember(key, fn)` runs `fn` once per key; outside it, `fn` runs every time. The memo belongs to the
  thread (a context variable) and ends with the outermost `scope()`, so nothing outlives the call. Code that writes
  a file the memo may hold (`steps.save_step`, `steps.delete_step`) calls `forget()`.
"""
from __future__ import annotations

import contextlib
import contextvars
import copy
import threading
from collections import OrderedDict
from typing import Any, Callable, Iterator

import yaml

MAX_ENTRIES = 4096          # parsed texts kept (least recently used go first)
MAX_TEXT = 256 * 1024       # a longer text is parsed every time
MAX_CHARS = 32 * 1024 * 1024    # all kept texts together

_parsed: OrderedDict[str, Any] = OrderedDict()
_chars = 0
_lock = threading.Lock()
_stats = {"parse": 0, "hit": 0}


def safe_load(text):
    """`yaml.safe_load(text)`, from the cache when this exact text parsed before. A stream is parsed every time."""
    global _chars
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        with _lock:
            _stats["parse"] += 1
        return yaml.safe_load(text)
    with _lock:
        found = text in _parsed
        if found:
            _parsed.move_to_end(text)
            value = _parsed[text]
            _stats["hit"] += 1
        else:
            _stats["parse"] += 1
    if not found:
        value = yaml.safe_load(text)        # raises on a bad text: nothing is cached
        with _lock:
            if text not in _parsed:
                _parsed[text] = value
                _chars += len(text)
            while len(_parsed) > MAX_ENTRIES or _chars > MAX_CHARS:
                old, _ = _parsed.popitem(last=False)
                _chars -= len(old)
    return _copy(value)


def _copy(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return copy.deepcopy(value)


def clear() -> None:
    """Drop every parsed text (tests)."""
    global _chars
    with _lock:
        _parsed.clear()
        _chars = 0


def stats() -> dict:
    """{parse: real yaml parses, hit: cache hits} since the process started (tests read the difference)."""
    with _lock:
        return dict(_stats)


# ---------- the per-call memo ----------

_memo: contextvars.ContextVar[dict | None] = contextvars.ContextVar("dockitchen_memo", default=None)


@contextlib.contextmanager
def scope() -> Iterator[None]:
    """A read-only computation: inside it, `remember` keeps what it computed until the outermost scope ends."""
    if _memo.get() is not None:         # nested: the outer scope's memo serves
        yield
        return
    token = _memo.set({})
    try:
        yield
    finally:
        _memo.reset(token)


def remember(key: tuple, fn: Callable[[], Any]) -> Any:
    """`fn()`, once per `key` inside a scope (every call outside one)."""
    m = _memo.get()
    if m is None:
        return fn()
    if key not in m:
        m[key] = fn()
    return m[key]


def forget(prefix: str | None = None) -> None:
    """Drop this scope's memo entries (those whose key starts with `prefix`, or all): a file they read changed."""
    m = _memo.get()
    if m is None:
        return
    for k in [k for k in m if prefix is None or (k and k[0] == prefix)]:
        del m[k]
