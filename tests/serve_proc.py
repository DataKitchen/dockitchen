"""`dockitchen serve --single-user` as a child process, the way a person runs it (Task 25): a generated config file, the
owner made first with `serve admin add --password-stdin` (B7: no owner and no terminal exits 2), then `serve` until it
prints `ready <instance> <port>`. `running(...)` signs in as the owner and can make a personal access token, so a test
can drive the web app (cookies and CSRF) or the MCP (a bearer PAT) over real HTTP. Stopped with SIGTERM.

Used by the SECURITY.md claims (tests/test_security_claims.py) and the MCP SDK client tests (tests/test_mcp_sdk.py)."""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import yaml

OWNER_EMAIL = "owner@example.com"
OWNER_PASSWORD = "correct horse battery"
CSRF = "X-DocKitchen-CSRF"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class Served:
    port: int
    config: Path
    cookies: str = ""
    csrf: str = ""
    output: list[str] = field(default_factory=list)      # the server's stdout and stderr lines, as they came
    proc: subprocess.Popen | None = None                  # the `serve` process (a test may signal it itself)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def pat(self, name: str = "test", days: int = 30) -> str:
        """A personal access token of the owner, made through the token page's own API."""
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            conn.request("POST", "/api/tokens.create", body=json.dumps({"name": name, "days": days}),
                         headers={"Host": f"127.0.0.1:{self.port}", "Cookie": self.cookies, "Origin": self.url,
                                  "Content-Type": "application/json", CSRF: self.csrf})
            r = conn.getresponse()
            body = r.read().decode("utf-8")
            assert r.status == 201, (r.status, body)
            return json.loads(body)["token"]
        finally:
            conn.close()


def write_config(base: Path, workspace: Path, instance: str = "default", port: int | None = None) -> Path:
    """A single-user config for `workspace`, its state folder in `base` (never inside the workspace), the fake
    backend (the caller sets WRITER_FAKE_RESPONSES)."""
    cfg = base / f"{instance}.yaml"
    cfg.write_text(yaml.safe_dump({"instance": instance, "workspace": str(workspace), "state_dir": str(base / "state"),
                                   "single_user": True, "port": port or free_port(), "models": {"backend": "fake"},
                                   "welcome": False,
                                   "packs": {"public_index": os.environ.get("DOCKITCHEN_PUBLIC_INDEX") or "off"}}))
    return cfg


def _sign_in(port: int) -> tuple[str, str]:
    import http.client
    import re

    def call(method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            conn.request(method, path, body=body, headers={"Host": f"127.0.0.1:{port}", **(headers or {})})
            r = conn.getresponse()
            return r.status, r.getheaders(), r.read().decode("utf-8")
        finally:
            conn.close()

    def cookies(headers) -> dict[str, str]:
        out = {}
        for k, v in headers:
            if k.lower() == "set-cookie":
                name, _, rest = v.partition("=")
                out[name] = rest.split(";", 1)[0]
        return out
    status, headers, text = call("GET", "/signin")
    assert status == 200, text
    token = re.search(r'<meta name="dk-csrf" content="([^"]+)">', text).group(1)
    pre = cookies(headers)
    status, headers, text = call("POST", "/signin", {
        "Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json", CSRF: token,
        "Cookie": "; ".join(f"{k}={v}" for k, v in pre.items())},
        json.dumps({"email": OWNER_EMAIL, "password": OWNER_PASSWORD}))
    assert status == 200, (status, text)
    got = cookies(headers)
    return "; ".join(f"{k}={v}" for k, v in got.items()), next(v for k, v in got.items() if k.endswith("_csrf"))


def _env(env: dict, base: Path) -> dict:
    full = {**os.environ, **env}
    full.setdefault("DOCKITCHEN_PORTS_DIR", str(base / "ports"))
    full.pop("DOCKITCHEN_SERVER", None)          # the child is a server of its own: it sets it
    return full


@contextmanager
def running(base: Path, workspace: Path, env: dict | None = None, cwd: Path | None = None, instance: str = "default",
            owner_user_id: str | None = None, timeout: float = 120):
    """`dockitchen serve --config <generated> --single-user` on `workspace`, signed in as its owner: yields `Served`.
    `env` is added to os.environ for both child processes. On exit SIGTERM, then the output is complete."""
    base.mkdir(parents=True, exist_ok=True)
    cfg = write_config(base, workspace, instance)
    port = yaml.safe_load(cfg.read_text())["port"]
    full = _env(env or {}, base)
    cmd = [sys.executable, "-m", "dockitchen", "serve", "--config", str(cfg)]
    add = [*cmd, "admin", "add", OWNER_EMAIL, "--name", "Owner", "--password-stdin",
           *(["--user-id", owner_user_id] if owner_user_id else [])]
    made = subprocess.run(add, input=OWNER_PASSWORD + "\n", capture_output=True, text=True, env=full, cwd=cwd,
                          timeout=timeout)
    assert made.returncode == 0, made.stdout + made.stderr
    served = Served(port, cfg, output=[made.stdout, made.stderr])
    p = subprocess.Popen([*cmd, "--single-user"], env=full, cwd=cwd, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    served.proc = p
    ready = threading.Event()
    lines: list[str] = []

    def read(stream):
        for line in stream:
            lines.append(line)
            if line.startswith(f"ready {instance} "):
                ready.set()
    readers = [threading.Thread(target=read, args=(s,), daemon=True) for s in (p.stdout, p.stderr)]
    for t in readers:
        t.start()
    try:
        if not ready.wait(timeout) or p.poll() is not None:
            raise AssertionError("dockitchen serve never got ready:\n" + "".join(lines))
        served.cookies, served.csrf = _sign_in(port)
        yield served
    finally:
        if p.poll() is None:
            p.send_signal(signal.SIGTERM)
        try:
            p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        for t in readers:
            t.join(timeout=10)
        served.output.extend(lines)
