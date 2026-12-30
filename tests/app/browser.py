"""Browser tests (Step 2.5, Design call 14): the web app in a real Chromium through Playwright (dev-only).

`app_server(ws, env)` runs `python -m dockitchen serve --config <f>` (single-user, the fake backend) on workspace `ws` as
a child process, makes its owner the documented way (`serve admin add --password-stdin`, B7), waits for its `ready`
line and signs in over HTTP, so `http.get`/`post` work on the result too. The `page` fixture is a Chromium page whose
context aborts every request not made to the app's origin (the site preview is on it, at /preview/) (and records it: a test that made one fails);
a browser whose executable is missing skips the test with the install command, any other launch failure is an error.
`open_app(page, proc, path)` opens `path` (signing in with the owner's password on the sign-in page when the page has
no session yet)."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from server.harness import OWNER_EMAIL, OWNER_PASSWORD, free_port

from .http import get, sign_in_raw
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
    """A running `dockitchen serve`: `.port`, `.cookies` and `.csrf` are what `http.get`/`post` take."""
    proc: subprocess.Popen
    url: str                        # http://127.0.0.1:<port>
    port: int
    cookies: str = ""
    csrf: str = ""
    base: Path = Path(".")
    site_url: str | None = None
    lines: list[str] = field(default_factory=list)
    stderr: list[str] = field(default_factory=list)
    _readers: list = field(default_factory=list)

    @property
    def origin(self) -> str:
        return self.url

    def stop(self) -> None:
        if self.proc.poll() is None:
            if os.name == "nt":
                # No SIGINT for a child on Windows (send_signal refuses it): end the whole tree, which is the venv's
                # python.exe launcher, the interpreter it runs, its UTF-8 rerun and that one's Postgres.
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.proc.pid)], capture_output=True)
            else:
                self.proc.send_signal(signal.SIGINT)
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        readers = dict(self._readers)
        for t in readers.values():
            t.join(timeout=5)
        for pipe in (self.proc.stdout, self.proc.stderr):
            # A pipe a reader still reads stays open: closing it waits for that read (Windows), which ends only when
            # the last process holding the pipe's other end does.
            if pipe and not (pipe in readers and readers[pipe].is_alive()):
                pipe.close()
        _stop_orphan_postgres(self.base / "state" / "pgdata")
        shutil.rmtree(self.base, ignore_errors=True)

    def drain(self) -> None:
        """Read the child's stdout and stderr in threads from now on, so a full pipe can never block it."""
        for pipe, sink in ((self.proc.stdout, self.lines), (self.proc.stderr, self.stderr)):
            t = threading.Thread(target=lambda p=pipe, k=sink: k.extend(iter(p.readline, "")), daemon=True)
            t.start()
            self._readers.append((pipe, t))


def _stop_orphan_postgres(pgdata: Path) -> None:
    """A server killed with SIGKILL leaves its embedded Postgres running: stop it (fast shutdown) by its pid file.
    Windows: os.kill ends it (TerminateProcess). Never `os.kill(pid, 0)` to probe: on Windows 0 is CTRL_C_EVENT."""
    import time

    import psutil
    try:
        pid = int((pgdata / "postmaster.pid").read_text().splitlines()[0])
        os.kill(pid, signal.SIGINT)
    except (OSError, ValueError, IndexError):
        return
    for _ in range(100):
        if not psutil.pid_exists(pid):
            return
        time.sleep(0.1)


def app_server(ws: Path, env: dict, new_session: bool = False, welcome: bool = False,
               laptop: bool = False) -> AppProc:
    """Start `dockitchen serve` on workspace `ws` with `env` added to the environment; returns once it printed `ready`
    and the owner is signed in. `new_session`: the server leads its own process group, as a command typed in a terminal
    does (Ctrl-C there signals the whole group: `os.killpg(proc.proc.pid, SIGINT)`). `laptop`: a `laptop: true`
    server (0.5.3); open it with `open_laptop`."""
    base = Path(tempfile.mkdtemp(prefix="dkapp-"))
    port = free_port()
    cfg = base / "serve.yaml"
    cfg.write_text(yaml.safe_dump({"instance": "default", "port": port, "single_user": True, "state_dir": str(base / "state"),
                                   "workspace": str(ws), "models": {"backend": "fake"},
                                   "welcome": welcome, **({"laptop": True} if laptop else {}),
                                   # the test's public index (else off): a server takes packs: public_index from its config
                                   "packs": {"public_index": env.get("DOCKITCHEN_PUBLIC_INDEX")
                                             or os.environ.get("DOCKITCHEN_PUBLIC_INDEX") or "off"}}))
    if not (env.get("WRITER_FAKE_RESPONSES") or os.environ.get("WRITER_FAKE_RESPONSES")):
        (base / "responses.json").write_text("[]")      # a server runs the fake backend only where this is set
        env = {**env, "WRITER_FAKE_RESPONSES": str(base / "responses.json")}
    full = {**os.environ, **env, "PYTHONUNBUFFERED": "1", "DOCKITCHEN_WORKSPACE": str(ws),
            "DOCKITCHEN_PORTS_DIR": str(base / "ports")}
    seed = subprocess.run([sys.executable, "-m", "dockitchen", "serve", "--config", str(cfg), "admin", "add",
                           OWNER_EMAIL, "--user-id", "pat", "--name", "Pat", "--password-stdin"], input=OWNER_PASSWORD + "\n", capture_output=True,
                          text=True, cwd=ws, env=full, timeout=180)
    assert seed.returncode == 0, seed.stderr
    p = subprocess.Popen([sys.executable, "-m", "dockitchen", "serve", "--config", str(cfg)], cwd=ws, env=full,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                         start_new_session=new_session)
    lines: list[str] = []
    while True:
        line = p.stdout.readline()
        if not line:
            err = p.stderr.read()
            p.wait()
            _stop_orphan_postgres(base / "state" / "pgdata")
            raise AssertionError(f"dockitchen serve exited {p.returncode} before it was ready:\n{''.join(lines)}{err}")
        lines.append(line)
        if line.startswith("ready "):
            break
    out = AppProc(p, f"http://127.0.0.1:{port}", port, base=base, lines=lines)
    out.drain()
    try:
        out.cookies, out.csrf = sign_in_raw(port)
        site = get(out, "/api/documents?per=10").json().get("site_url")       # the preview's path on the app's own origin
        out.site_url = out.url + site.rstrip("/") if site else None
    except BaseException:       # never a server nobody will stop (0.6.2): the caller gets no AppProc to stop
        out.stop()
        raise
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
    the app's, which also serves the site preview); `page.dk_blocked` the requests it refused. The test fails if any was refused."""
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


def open_laptop(page, proc: AppProc, path: str = "/"):
    """`open_app` for a laptop server (`app_server(..., laptop=True)`): signs in with a one-time launch link, as the
    owner of a laptop does."""
    from dockitchen.server import laptop
    page.dk_allowed.add(proc.origin)
    page.goto(proc.url + "/signin/launch?t=" + laptop.mint_launch_token(proc.base / "state"))
    page.goto(proc.url + path)
    page.wait_for_selector("html[data-dk-ready]")
    return page


def wait_for_async(page, fn: str, arg=None, timeout: float = 30.0) -> None:
    """Wait until the async function `fn` (a page function that returns a Promise, such as one that fetches) resolves
    to something truthy. Not `page.wait_for_function`: Playwright takes the Promise itself as the truthy answer and
    returns at once, before the fetch has answered (0.7.3: the welcome test then raced the page's save). `page.evaluate`
    awaits the Promise; it is asked again every 100 ms until `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while True:
        last = page.evaluate(fn, arg)
        if last:
            return
        if time.monotonic() > deadline:
            raise AssertionError(f"still not true after {timeout} s ({last!r}): {fn}")
        time.sleep(0.1)


def open_app(page, proc: AppProc, path: str = "/"):
    """Open `path` in the browser (signing in as the owner on the sign-in page when the page has no session yet);
    waits until the shell has drawn its first page."""
    page.dk_allowed.add(proc.origin)
    def sign_in() -> None:
        page.goto(proc.url + "/signin")
        page.fill("input[name=email]", OWNER_EMAIL)
        page.fill("input[name=password]", OWNER_PASSWORD)
        page.click("button[type=submit]")
        page.wait_for_function("() => location.pathname !== '/signin'")

    # Sign in on the sign-in page first, not by following the redirect from `path`: a redirect drops a #fragment, and a
    # route a test put on `path` would catch the redirected sign-in page instead of the app's.
    if not any(c["name"].endswith("_session") for c in page.context.cookies(proc.url)):
        sign_in()
    page.goto(proc.url + path)
    if urlsplit(page.url).path == "/signin":            # a session another server (an earlier test's) made: not ours
        sign_in()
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
