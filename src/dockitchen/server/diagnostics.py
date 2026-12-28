"""What `dockitchen serve` adds to uvicorn to stay up and be diagnosable (0.7).

- `GuardedServer` installs `loop_guard` on the loop it serves on. A transport whose `close()` raised (seen: an
  IndexError from the selector in `_remove_reader` while uvicorn closed an idle keep-alive connection) is left marked
  closing with its fd still registered and open: the selector reports the fd readable on every pass and serve spins at
  100% CPU. The guard notices that one case, unregisters the fd, lets the transport finish closing (the socket is
  closed and the protocol told), and logs it.
- `dump_threads_on_sigusr1`: `kill -USR1 <pid>` writes every thread's stack to serve's stderr (serve.log under the
  service).
- `log_config`: uvicorn's logging with a timestamp on every line, and the same format for every other logger
  (asyncio's included)."""
from __future__ import annotations

import asyncio
import copy
import faulthandler
import logging
import signal
import sys
from asyncio import selector_events

import uvicorn

LOG = logging.getLogger("dockitchen.server")

LINE = "%(asctime)s %(levelname)s %(name)s: %(message)s"

try:
    _CLOSE_CODE = selector_events._SelectorTransport.close.__code__
except AttributeError:          # not CPython's selector loop: nothing to guard
    _CLOSE_CODE = None


def _raised_in_close(exc: BaseException | None) -> bool:
    tb = exc.__traceback__ if exc is not None else None
    while tb is not None:
        if tb.tb_frame.f_code is _CLOSE_CODE:
            return True
        tb = tb.tb_next
    return False


def _transport_of(context: dict):
    """The selector transport the failed callback belongs to: the callback's own object, or its `transport`."""
    handle = context.get("handle")
    owner = getattr(getattr(handle, "_callback", None), "__self__", None)
    for t in (owner, getattr(owner, "transport", None), context.get("transport")):
        if isinstance(t, selector_events._SelectorTransport):
            return t
    return None


def recover_failed_close(loop: asyncio.AbstractEventLoop, transport) -> bool:
    """Finish closing `transport` after its `close()` raised: unregister its fd from the loop's selector (errors
    ignored: the selector's entry may be what broke), then force the close, which closes the socket and calls the
    protocol's `connection_lost`. False when there is nothing left to do."""
    sock = getattr(transport, "_sock", None)
    fd = getattr(transport, "_sock_fd", -1)
    if sock is None or fd < 0 or transport._conn_lost:
        return False
    selector = getattr(loop, "_selector", None)
    if selector is not None:
        try:
            key = selector.get_key(fd)
            for h in key.data if isinstance(key.data, tuple) else ():
                if isinstance(h, asyncio.Handle):
                    h.cancel()
        except Exception:       # noqa: BLE001 - the selector's entry may be the broken part
            pass
        try:
            selector.unregister(fd)
        except Exception:       # noqa: BLE001
            pass
    try:
        transport._force_close(None)
    except Exception:           # noqa: BLE001 - last resort: at least the socket goes
        LOG.exception("finishing the close of fd %d failed; closing its socket", fd)
        try:
            sock.close()
        except OSError:
            pass
    return True


def describe_key(loop: asyncio.AbstractEventLoop, fd: int) -> str:
    """What the loop's selector holds for `fd`, read straight from its map, for the log. The one failure seen (0.6.5,
    personal server) was `key.data` raising IndexError in `_remove_reader`: a `SelectorKey` that is a namedtuple of four
    fields came back with fewer than four items, which no Python code in the process makes (it takes memory corruption
    or an interpreter bug). The next occurrence's line shows the entry's type, length and contents."""
    try:
        key = getattr(getattr(loop, "_selector", None), "_fd_to_key", {}).get(fd)
        if key is None:
            return "none"
        n = len(key) if isinstance(key, tuple) else "-"
        return f"{type(key).__module__}.{type(key).__qualname__} len={n} {tuple.__repr__(key) if isinstance(key, tuple) else repr(key)}"[:500]
    except Exception as e:      # noqa: BLE001 - only for the log
        return f"unreadable ({type(e).__name__})"


def loop_guard(loop: asyncio.AbstractEventLoop, context: dict) -> None:
    """A loop exception handler: recovers a transport whose `close()` raised, then hands the context on to the
    default handler (which logs the traceback)."""
    exc = context.get("exception")
    if _CLOSE_CODE is not None and _raised_in_close(exc):
        transport = _transport_of(context)
        if transport is not None:
            fd = transport._sock_fd
            key = describe_key(loop, fd)
            try:
                if recover_failed_close(loop, transport):
                    LOG.warning("a connection's close failed (%s: %s): fd %d unregistered and closed; its selector "
                                "entry was: %s", type(exc).__name__, exc, fd, key)
            except Exception:   # noqa: BLE001 - the handler itself must never raise
                LOG.exception("recovering a connection whose close failed (fd %d) failed", fd)
    loop.default_exception_handler(context)


class GuardedServer(uvicorn.Server):
    """uvicorn's server with `loop_guard` on its loop, put there when it starts (on the loop it runs on)."""

    async def startup(self, sockets=None) -> None:
        loop = asyncio.get_running_loop()
        if loop.get_exception_handler() is None:
            loop.set_exception_handler(loop_guard)
        await super().startup(sockets)


def dump_threads_on_sigusr1() -> bool:
    """`kill -USR1 <serve pid>` writes every thread's Python stack to stderr. False where there is no SIGUSR1."""
    if not hasattr(signal, "SIGUSR1") or not hasattr(faulthandler, "register"):
        return False
    try:
        faulthandler.register(signal.SIGUSR1, file=sys.stderr, all_threads=True)
    except (ValueError, OSError, RuntimeError, AttributeError):     # stderr without a file descriptor
        return False
    return True


def log_config() -> dict:
    """uvicorn's logging configuration with a timestamp before every line, plus a root handler on stderr in the same
    style, so asyncio's and DocKitchen's records get one too."""
    from uvicorn.config import LOGGING_CONFIG
    cfg = copy.deepcopy(LOGGING_CONFIG)
    for f in cfg["formatters"].values():
        if "fmt" in f and not f["fmt"].startswith("%(asctime)s"):
            f["fmt"] = "%(asctime)s " + f["fmt"]
    cfg["formatters"]["dockitchen"] = {"format": LINE}
    cfg["handlers"]["dockitchen"] = {"formatter": "dockitchen", "class": "logging.StreamHandler",
                                     "stream": "ext://sys.stderr"}
    cfg["root"] = {"handlers": ["dockitchen"], "level": "WARNING"}
    return cfg
