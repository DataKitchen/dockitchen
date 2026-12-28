"""Real `dockitchen serve` child processes for the perf tests, and the clients that time them.

`serve(ws, base, responses)` runs a single-user server (http, the owner signed in); `serve(..., team=True)` a team
server over https with a self-signed certificate, its owner signed in with a code from the authenticator secret the
first sign-in hands out (a team admin must have one). `Server.add_people(n)` makes n `password` accounts through the
admin API and signs each in: every `Person` has a cookie session and a personal access token for the MCP. The server
is a child process, not a thread in pytest, so its CPU is its own and the load the test makes does not share its GIL.
`stop()` (always called: the fixture's teardown) stops it with SIGINT and stops its Postgres."""
from __future__ import annotations

import os
import re
import signal
import statistics
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import psutil
import yaml

from app.browser import _stop_orphan_postgres
from server.harness import OWNER_EMAIL, OWNER_PASSWORD, free_port, make_cert
from server.mcp_helpers import CSRF, Raw

PASSWORD = "a long perf test password"


def pct(values: list[float], p: float) -> float:
    """The p-th percentile (0..100), linear between the closest ranks."""
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * p / 100
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def summary(values: list[float]) -> dict:
    return {"p50": statistics.median(values), "p95": pct(values, 95), "max": max(values), "n": len(values)}


@dataclass
class Person:
    email: str
    user_id: str
    http: httpx.Client          # signed in (cookies kept by the client)
    csrf: str
    token: str = ""             # a personal access token, for the MCP
    mcp: Raw | None = None

    def close(self) -> None:
        self.http.close()
        if self.mcp is not None:
            self.mcp.close()


@dataclass
class Server:
    proc: subprocess.Popen
    url: str
    port: int
    base: Path
    workspace: Path
    owner: Person | None = None
    people: list[Person] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)

    @property
    def origin(self) -> str:            # what app.browser.open_app takes
        return self.url

    @property
    def ps(self) -> psutil.Process:
        return psutil.Process(self.proc.pid)

    def cpu_seconds(self) -> float:
        t = self.ps.cpu_times()
        return t.user + t.system

    def cpu_share(self, seconds: float) -> float:
        """The share of one core serve used over the next `seconds` (its own process, not its workers)."""
        before, t0 = self.cpu_seconds(), time.monotonic()
        time.sleep(seconds)
        return (self.cpu_seconds() - before) / (time.monotonic() - t0)

    def mcp(self, who: Person) -> Raw:
        if who.mcp is None:
            who.mcp = Raw(self.url, who.token)
            who.mcp.initialize()
        return who.mcp

    def add_people(self, n: int) -> list[Person]:
        """n `password` accounts, made by the owner through the admin API, each signed in with a token."""
        out = []
        for i in range(len(self.people) + 1, len(self.people) + n + 1):
            email, uid = f"person{i}@example.org", f"person{i}"
            r = self.owner.http.post("/api/admin/accounts.create", json={
                "email": email, "name": f"Person {i}", "password": PASSWORD, "user_id": uid},
                headers=_writes(self.owner, self.url))
            assert r.status_code == 201, r.text
            who = sign_in(self.url, email, PASSWORD)
            who.user_id = uid
            who.token = make_token(who, self.url)
            out.append(who)
        self.people.extend(out)
        return out

    def stop(self) -> None:
        for who in [*self.people, *([self.owner] if self.owner else [])]:
            who.close()
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGINT)
            try:
                self.proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        _stop_orphan_postgres(self.base / "state" / "pgdata")


def _writes(who: Person, url: str) -> dict:
    return {"Origin": url, CSRF: who.csrf}


def _csrf_of(client: httpx.Client) -> str:
    return next(v for k, v in client.cookies.items() if k.endswith("_csrf"))


def sign_in(url: str, email: str, password: str) -> Person:
    """Sign in through the sign-in page's own steps; a team admin's first sign-in enrols its authenticator (the code
    computed here from the secret the answer carries)."""
    from dockitchen.server import totp
    c = httpx.Client(base_url=url, verify=False, follow_redirects=False, timeout=60)
    page = c.get("/signin")
    assert page.status_code == 200, page.text
    token = re.search(r'<meta name="dk-csrf" content="([^"]+)">', page.text).group(1)
    r = c.post("/signin", json={"email": email, "password": password}, headers={"Origin": url, CSRF: token})
    assert r.status_code == 200, (r.status_code, r.text)
    body = r.json()
    if body.get("totp_enroll") or body.get("totp"):
        assert body.get("totp_enroll"), "the perf owner has a secret this test does not know"
        code = totp.code(body["secret"], int(time.time()))
        r = c.post("/signin/totp", json={"ticket": body["ticket"], "code": code}, headers={"Origin": url, CSRF: token})
        assert r.status_code == 200, (r.status_code, r.text)
    return Person(email, "", c, _csrf_of(c))


def make_token(who: Person, url: str) -> str:
    r = who.http.post("/api/tokens.create", json={"name": "perf", "days": 1}, headers=_writes(who, url))
    assert r.status_code == 201, r.text
    return r.json()["token"]


@contextmanager
def serve(ws: Path, base: Path, responses: Path, team: bool = False, caps: dict | None = None):
    """A `dockitchen serve` on `ws` (the fake backend answering from `responses`), its owner signed in; yields a
    Server and stops it on exit."""
    base.mkdir(parents=True, exist_ok=True)
    port = free_port()
    scheme = "https" if team else "http"
    conf = {"instance": "perf", "port": port, "single_user": not team, "state_dir": str(base / "state"),
            "workspace": str(ws), "models": {"backend": "fake"}, "welcome": False,
            "public_url": f"{scheme}://127.0.0.1:{port}",
            "budgets": {"daily_calls": 100000}, "packs": {"public_index": "off"}}
    if caps:
        conf["caps"] = caps
    if team:
        cert, key = make_cert(base / "tls")
        conf.update(tls_cert=str(cert), tls_key=str(key))
    cfg = base / "serve.yaml"
    cfg.write_text(yaml.safe_dump(conf))
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "DOCKITCHEN_WORKSPACE": str(ws), "WRITER_FAKE_RESPONSES": str(responses),
           "DOCKITCHEN_PORTS_DIR": str(base / "ports")}
    env.pop("DOCKITCHEN_SERVER", None)
    cmd = [sys.executable, "-m", "dockitchen", "serve", "--config", str(cfg)]
    seed = subprocess.run([*cmd, "admin", "add", OWNER_EMAIL, "--user-id", "pat", "--name", "Pat", "--password-stdin"],
                          input=OWNER_PASSWORD + "\n", capture_output=True, text=True, cwd=ws, env=env, timeout=180)
    assert seed.returncode == 0, seed.stdout + seed.stderr
    p = subprocess.Popen(cmd, cwd=ws, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    s = Server(p, f"{scheme}://127.0.0.1:{port}", port, base, ws)
    ready = threading.Event()

    def read() -> None:
        for line in p.stdout:
            s.lines.append(line)
            if line.startswith("ready "):
                ready.set()
    threading.Thread(target=read, daemon=True).start()
    try:
        deadline = time.monotonic() + 180
        while not ready.wait(0.2):
            if p.poll() is not None or time.monotonic() > deadline:
                raise AssertionError("dockitchen serve never got ready:\n" + "".join(s.lines))
        s.owner = sign_in(s.url, OWNER_EMAIL, OWNER_PASSWORD)
        s.owner.user_id = "pat"
        s.owner.token = make_token(s.owner, s.url)
        yield s
    finally:
        s.stop()


def timed_get(who: Person, path: str) -> tuple[float, httpx.Response]:
    t0 = time.perf_counter()
    r = who.http.get(path)
    return time.perf_counter() - t0, r


# ---- the MCP tools an agent calls

def paragraphs(root: Path, doc: str, step: str) -> dict[str, str]:
    """The body paragraphs of `doc` as `step` made it: id -> text."""
    from dockitchen.engine import heads
    from dockitchen.engine.document import Document
    path = heads._run_document(root / "docs" / doc, step)
    assert path is not None, step
    return {e.id: e.text for e in Document.parse(path.read_text(encoding="utf-8")).elements
            if e.id and e.id.startswith("p") and e.text.strip()}


def submit(mcp, name: str, **args) -> dict:
    """Call a tool that starts a job; while the document is still busy with the last one, ask again."""
    deadline = time.monotonic() + 120
    while True:
        out = mcp.tool(name, **args)["structuredContent"]
        if not out.get("busy"):
            assert "job" in out, out
            return out
        assert time.monotonic() < deadline, out
        time.sleep(0.1)


def finish(mcp, job: str) -> None:
    st = mcp.wait(job)
    assert st["status"] == "done", st
