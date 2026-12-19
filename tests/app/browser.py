"""Browser tests (Step 2.5, Design call 14): the app in a real Chromium through Playwright (dev-only).

`app_server(ws, env)` runs `python -m dockitchen app --no-browser --port 0` as a child process and reads its link line.
The `page` fixture is a Chromium page whose context aborts every request not made to the app's or the site's origin
(and records it: a test that made one fails); a browser that cannot start skips the test with the install command.
`open_app(page, proc, path)` signs in with the printed link and opens `path`."""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from .workspace import assert_states

SKIP = "Playwright browsers not installed: uv run playwright install chromium"
LOCAL_SCHEMES = ("file", "data", "blob", "about")

# The autouse `_no_real_user_config` fixture points HOME at a temp dir for every test, and Playwright looks for its
# browsers under HOME, so a launch made inside a test (the first to ask for the package-scoped `_chromium`) found none.
# Pin the cache to the real one when this module is imported, before any test has changed HOME.
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path(os.path.expanduser("~")) / (
    "Library/Caches/ms-playwright" if sys.platform == "darwin" else
    "AppData/Local/ms-playwright" if sys.platform == "win32" else ".cache/ms-playwright")))


def _skip_if_no_browser(e: Exception) -> None:
    """Skip only when the browser executable is genuinely missing; any other launch failure is a real error."""
    if "Executable doesn't exist" in str(e):
        pytest.skip(SKIP)


@dataclass
class AppProc:
    proc: subprocess.Popen
    link: str
    url: str                        # http://127.0.0.1:<port>
    site_url: str | None = None
    lines: list[str] = field(default_factory=list)
    stderr: list[str] = field(default_factory=list)
    _readers: list = field(default_factory=list)

    @property
    def origin(self) -> str:
        return self.url

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGINT)
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        for t in self._readers:
            t.join(timeout=5)
        for pipe in (self.proc.stdout, self.proc.stderr):
            if pipe:
                pipe.close()

    def drain(self) -> None:
        """Read the child's stdout and stderr in threads from now on, so a full pipe can never block it."""
        for pipe, sink in ((self.proc.stdout, self.lines), (self.proc.stderr, self.stderr)):
            t = threading.Thread(target=lambda p=pipe, k=sink: k.extend(iter(p.readline, "")), daemon=True)
            t.start()
            self._readers.append(t)


def app_server(ws: Path, env: dict, new_session: bool = False) -> AppProc:
    """Start the app on workspace `ws` with `env` added to the environment; returns once it printed its link.
    `new_session`: the app leads its own process group, as a command typed in a terminal does (Ctrl-C there signals
    the whole group: `os.killpg(proc.proc.pid, SIGINT)`)."""
    full = {**os.environ, **env, "PYTHONUNBUFFERED": "1", "DOCKITCHEN_WORKSPACE": str(ws)}
    p = subprocess.Popen([sys.executable, "-m", "dockitchen", "app", "--no-browser", "--port", "0"], cwd=ws, env=full,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                         start_new_session=new_session)
    lines: list[str] = []
    link = site = None
    while True:
        line = p.stdout.readline()
        if not line:
            err = p.stderr.read()
            p.wait()
            raise AssertionError(f"dockitchen app exited {p.returncode} before printing its link:\n{''.join(lines)}{err}")
        lines.append(line)
        m = re.match(r"DocKitchen app: (http://127\.0\.0\.1:\d+)/\?t=\S+", line)
        if m:
            link = line.split(": ", 1)[1].strip()
        if line.startswith("Site: "):
            site = line.split(": ", 1)[1].strip().rstrip("/")
        if line.startswith("Press Ctrl-C"):
            break
    assert link, lines
    base = link.split("/?t=")[0]
    out = AppProc(p, link, base, site, lines)
    out.drain()
    return out


def _origin(url: str) -> str:
    u = urlsplit(url)
    return f"{u.scheme}://{u.netloc}"


# Package scope, not session: Playwright's sync API keeps an asyncio loop running in this thread until `pw.stop()`,
# so a later test in the same process that runs asyncio (test_mcp_sdk) would fail with "Already running asyncio in
# this thread". Torn down when the run leaves tests/app (started again if it comes back, as under xdist).
@pytest.fixture(scope="package")
def _chromium():
    pw_mod = pytest.importorskip("playwright.sync_api", reason=SKIP)
    pw = pw_mod.sync_playwright().start()
    try:
        browser = pw.chromium.launch()
    except Exception as e:
        pw.stop()
        _skip_if_no_browser(e)
        raise
    yield browser
    browser.close()
    pw.stop()


@pytest.fixture
def page(_chromium):
    """A Chromium page (light colour scheme, 1440x800). `page.dk_allowed` holds the origins it may reach (open_app adds
    the app's and the site's); `page.dk_blocked` the requests it refused. The test fails if any was refused."""
    ctx = _chromium.new_context(viewport={"width": 1440, "height": 800}, color_scheme="light", reduced_motion="reduce")
    allowed: set[str] = set()
    blocked: list[str] = []

    def guard(route):
        url = route.request.url
        if urlsplit(url).scheme in LOCAL_SCHEMES or _origin(url) in allowed:
            route.continue_()
        else:
            blocked.append(url)
            route.abort()

    ctx.route("**/*", guard)
    pg = ctx.new_page()
    pg.dk_allowed = allowed
    pg.dk_blocked = blocked
    errors: list[str] = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.dk_errors = errors
    yield pg
    ctx.close()
    assert not blocked, f"requests to other origins: {blocked}"
    assert not errors, f"uncaught page errors: {errors}"


def open_app(page, proc: AppProc, path: str = "/"):
    """Sign in with the link the app printed, then open `path`; waits until the shell has drawn its first page."""
    page.dk_allowed.add(proc.origin)
    if proc.site_url:
        page.dk_allowed.add(_origin(proc.site_url))
    page.goto(proc.link)
    if path != "/":
        page.goto(proc.url + path)
    page.wait_for_selector("html[data-dk-ready]")
    return page


@pytest.fixture(scope="package")
def proc(_chromium, app_ws):
    """One app server on the `app_ws` workspace while the app tests run (started only when a browser is available)."""
    p = app_server(app_ws.root, app_ws.env)
    assert_states(p, app_ws)
    yield p
    p.stop()
