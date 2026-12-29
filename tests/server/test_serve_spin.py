"""A connection whose close fails inside the event loop is recovered (0.7). Seen on a server: `transport.close()` raised
in `_remove_reader` while uvicorn closed an idle keep-alive connection. The transport was marked closing but its fd
stayed registered and open, so the selector reported it readable forever and serve spun at 100% CPU. Here the same
fault is injected once; serve's loop guard must unregister the fd, close the socket and let the loop go idle."""
from __future__ import annotations

import asyncio
import logging
import socket
import sys
import threading
import time
from asyncio import selector_events

import pytest

from dockitchen.server import diagnostics


async def _app(scope, receive, send):
    if scope["type"] != "http":
        return
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"2")]})
    await send({"type": "http.response.body", "body": b"ok"})


@pytest.mark.skipif(sys.platform == "win32", reason="Windows serves on the proactor loop, which has no _remove_reader")
def test_failed_keepalive_close_is_recovered(monkeypatch, caplog):
    import uvicorn

    orig = selector_events.BaseSelectorEventLoop._remove_reader
    armed = threading.Event()
    fault: dict = {}

    def remove_reader(self, fd):
        if armed.is_set() and "fd" not in fault:
            fault["fd"] = fd
            raise IndexError("tuple index out of range")
        return orig(self, fd)
    monkeypatch.setattr(selector_events.BaseSelectorEventLoop, "_remove_reader", remove_reader)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = diagnostics.GuardedServer(uvicorn.Config(
        _app, http="h11", loop="asyncio", lifespan="off", log_level="critical", timeout_keep_alive=1,
        timeout_graceful_shutdown=1))
    loops: list[asyncio.AbstractEventLoop] = []
    orig_startup = server.startup

    async def startup(sockets=None):
        loops.append(asyncio.get_running_loop())
        await orig_startup(sockets)
    server.startup = startup
    t = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    t.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        assert server.started
        caplog.set_level(logging.WARNING, logger="dockitchen.server")
        client = socket.create_connection(("127.0.0.1", port), timeout=5)
        armed.set()
        client.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        got = b""
        while not got.endswith(b"\r\n\r\nok"):      # the head and the body may come in separate reads
            more = client.recv(999)
            assert more, got
            got += more
        assert got.startswith(b"HTTP/1.1 200")
        client.settimeout(4)        # keep-alive is 1 s: the server must close its end, though its close failed
        try:
            eof = client.recv(999) == b""
        except (TimeoutError, socket.timeout):
            eof = False
        client.close()              # the peer gone: an fd still registered would now be readable on every pass
        assert "fd" in fault, "the fault was never injected"
        assert eof, "the server never closed the connection whose close failed"
        time.sleep(0.3)

        async def registered() -> bool:
            return fault["fd"] in asyncio.get_running_loop()._selector.get_map()
        assert not asyncio.run_coroutine_threadsafe(registered(), loops[0]).result(5), "the fd is still registered"

        cpu = time.process_time()
        time.sleep(1.5)
        share = (time.process_time() - cpu) / 1.5
        assert share < 0.5, f"the loop did not go idle: {share:.0%} of a core"
        lines = [r.getMessage() for r in caplog.records if "close failed" in r.getMessage()]
        assert len(lines) == 1, lines
        assert "selector entry was: selectors.SelectorKey len=4 " in lines[0], lines   # for the next real occurrence
    finally:
        server.should_exit = True
        t.join(5)


STAMP = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} "


def test_log_config_puts_a_timestamp_on_every_line(capsys):
    """uvicorn's own lines and every other logger's (asyncio's, DocKitchen's) start with a timestamp."""
    import logging.config
    import re

    cfg = diagnostics.log_config()
    assert all(f["fmt"].startswith("%(asctime)s ") for k, f in cfg["formatters"].items() if "fmt" in f)
    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    try:
        logging.config.dictConfig({**cfg, "disable_existing_loggers": False})
        logging.getLogger("asyncio").error("Exception in callback x")
        logging.getLogger("uvicorn.error").info("Application startup complete.")
        err = capsys.readouterr().err.splitlines()
    finally:
        root.handlers[:], _ = saved
        root.setLevel(saved[1])
    assert any(re.match(STAMP + r"ERROR asyncio: Exception in callback x$", line) for line in err), err
    assert any(re.match(STAMP + r"INFO: +Application startup complete\.$", line) for line in err), err


@pytest.mark.skipif(not hasattr(__import__("signal"), "SIGUSR1"), reason="no SIGUSR1")
def test_serve_logs_with_timestamps_and_dumps_threads_on_sigusr1(tmp_path):
    """A real `dockitchen serve`: its `ready` line is unchanged, uvicorn's lines carry a timestamp, and SIGUSR1 writes
    every thread's stack to its stderr without stopping it."""
    import re
    import signal
    import subprocess

    import serve_proc
    ws = tmp_path / "ws"
    ws.mkdir()
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    (tmp_path / "r.json").write_text("[]")
    with serve_proc.running(tmp_path / "srv", ws, env={"WRITER_FAKE_RESPONSES": str(tmp_path / "r.json")}) as served:
        served.proc.send_signal(signal.SIGUSR1)
        time.sleep(1)
        assert served.proc.poll() is None, "SIGUSR1 stopped the server"
    out = "".join(served.output).splitlines()
    assert any(line.startswith("ready default ") for line in out), out
    assert any(re.match(STAMP + r"INFO: +Application startup complete\.$", line) for line in out), out
    assert any(line.startswith(("Thread 0x", "Current thread 0x")) for line in out), out
