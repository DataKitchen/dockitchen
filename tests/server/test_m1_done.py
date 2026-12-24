"""Step 2.6 M1, Task 26: the M1 Done-when. A person drafts, reviews, picks and publishes from the web app (a real
Chromium) and over MCP (OAuth and a personal token); an anonymous MCP client is refused; and two `serve` instances from
two venvs of one built wheel run side by side without seeing each other.

`dockitchen app` being gone is Task 25b's `test_app_command_gone`; it is cited, not repeated. Every publish here goes to
a destination inside the test's own workspace (`out/<slug>.md`, or over MCP, which publishes drafts only since 0.6.2,
the website destination's `site/pages/<slug>.md`), never to a site repo."""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
import yaml

from app.browser import SKIP, _skip_if_no_browser, page  # noqa: F401 - `page` is a fixture
from app.test_done_when import _flow, example  # noqa: F401 - the web test reuses the 2.5 Done-when's workspace
from dockitchen import portable
from server.mcp_helpers import ACCEPT, VersionedRaw, token_for

pytestmark = pytest.mark.skipif(portable.WINDOWS, reason="POSIX server")

DRAFT = "# Larder\n\n## Intro\n\nThe pantry check.\n\n## FAQ\n\nWhat does it check?\n"
POINTS = "<text>1. [high] Cut the intro.\n2. [low] Add a link.</text>"


# ---- the web app

@pytest.fixture
def _chromium():
    """tests/app's `_chromium` is package-scoped and keeps Playwright's sync loop alive in this thread until the package
    ends; the MCP SDK tests below run asyncio here, so this module's browser lives for one test."""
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


@pytest.mark.trust_gate
def test_draft_to_publish_in_web_app(page, _chromium, example):  # noqa: F811
    """Start from a template, review, switch a pick and rebuild, pick a version and publish, all in Chromium against
    a real `dockitchen serve` subprocess (the Step 2.5 Done-when flow, now served by `serve`)."""
    from app.browser import app_server
    ws, env, short = example
    proc = app_server(ws, env)
    try:
        assert proc.site_url, proc.lines
        _flow(page, proc, ws, env, short)
    finally:
        proc.stop()


# ---- MCP

def responses(s: dict, *texts: str) -> None:
    (s["cfg"].state_dir.parent / f"responses-{s['cfg'].instance}.json").write_text(json.dumps(list(texts)))


def _flow_over_mcp(s: dict, token: str, doc: str, slug: str) -> None:
    """New document, draft, review, pick points and apply them, publish a draft to the website destination (0.6.2:
    MCP publishes drafts only; a person publishes live from the app)."""
    from .test_agents_never_publish_live import with_website
    with_website(s)
    raw = VersionedRaw(s["url"], token)
    try:
        raw.initialize()
        assert "post" in {t["name"] for t in raw.tool("list_templates")["structuredContent"]["result"]}
        r = raw.tool("new_document", doc=doc, template="post", inputs={"title": "Larder", "audience": "engineers"})
        assert not r["isError"], r
        responses(s, f"<text>{DRAFT}</text>")
        st = raw.wait(raw.tool("draft", doc=doc, instruction="Write it for engineers.")["structuredContent"]["job"])
        assert st["status"] == "done", st
        responses(s, POINTS)
        st = raw.wait(raw.tool("review", doc=doc, reviewers=["editor"])["structuredContent"]["job"])
        assert st["status"] == "done", st
        pts = raw.tool("review_points", doc=doc, step=st["step"])["structuredContent"]
        assert pts["points"], pts
        responses(s, f"<text>{DRAFT}\nTightened.\n</text>")
        applied = raw.wait(raw.tool("apply_points", doc=doc, review_step=st["step"],
                                    points=pts["points"][0]["text"])["structuredContent"]["job"])
        assert applied["status"] == "done", applied
        main = raw.tool("status", doc=doc)["structuredContent"]["main"]
        assert main == applied["step"], (main, applied)
        r = raw.tool("request_publish", doc=doc, target="web", settings={"slug": slug})
        assert not r["isError"], r
        assert raw.wait(r["structuredContent"]["job"])["status"] == "done"
    finally:
        raw.close()
    out = s["cfg"].workspace / "site" / "pages" / f"{slug}.md"
    end = time.monotonic() + 60
    while not out.is_file() and time.monotonic() < end:
        time.sleep(0.1)
    assert "Tightened." in out.read_text() and "\ndraft: true\n" in out.read_text()


def test_draft_to_publish_over_mcp_oauth(served):
    s = served()
    _flow_over_mcp(s, token_for(s), "oauth-doc", "via-oauth")


def test_draft_to_publish_over_mcp_token(served):
    s = served()
    pat = s["pat"]()
    assert pat.startswith("dkp_")
    _flow_over_mcp(s, pat, "token-doc", "via-token")


def test_anonymous_mcp_401(served):
    s = served()
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
    r = httpx.post(s["url"] + "/mcp", json=init, headers={"Accept": ACCEPT}, timeout=30)
    assert r.status_code == 401
    assert f'resource_metadata="{s["url"]}/.well-known/oauth-protected-resource/mcp"' in r.headers["www-authenticate"]


# ---- two instances, side by side, from two venvs of one built wheel (C21)

ROOT = Path(__file__).resolve().parents[2]
OWNER = ("owner@example.com", "correct horse battery")


class Instance:
    """One real `<venv>/bin/dockitchen serve --config <file>` subprocess; `stop()` ends it and its Postgres."""

    def __init__(self, name: str, venv: Path, base: Path, port: int, ports_dir: Path):
        from app.workspace import build_app_ws
        import json_cases as jc
        self.name, self.venv, self.port = name, venv, port
        self.bin = venv / "bin" / "dockitchen"
        self.url = f"http://127.0.0.1:{port}"
        self.proc: subprocess.Popen | None = None
        self.state = base / f"state-{name}"
        self.ws = build_app_ws(base / f"ws-{name}")
        t = self.ws.root / "org" / "templates"        # a template and a document only this instance has
        shutil.copytree(t / "notes", t / f"only-{name}")
        tf = t / f"only-{name}" / "template.yaml"
        tf.write_text(tf.read_text().replace("name: notes", f"name: only-{name}"))
        code, out, err = jc.run_json(["new", f"only-{name}-doc", "--template", f"only-{name}", "--input",
                                      "sources=x", "--json"], self.ws.env, self.ws.root)
        assert code == 0, (out, err)
        self.cfg = base / f"{name}.yaml"
        self.cfg.write_text(yaml.safe_dump({"instance": name, "port": port, "single_user": True,
                                            "state_dir": str(self.state), "workspace": str(self.ws.root),
                                            "models": {"backend": "fake"}}))
        # the venv's own interpreter and packages only: nothing of this checkout reaches the child
        env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME")}
        self.env = {**env, **self.ws.env, "DOCKITCHEN_PORTS_DIR": str(ports_dir), "PYTHONUNBUFFERED": "1",
                    "PATH": f"{venv / 'bin'}{os.pathsep}{env.get('PATH', '')}"}
        self.lines: list[str] = []
        self.err: list[str] = []

    def seed_owner(self) -> None:
        r = subprocess.run([str(self.bin), "serve", "--config", str(self.cfg), "admin", "add", OWNER[0],
                            "--password-stdin"], input=OWNER[1] + "\n", capture_output=True, text=True, timeout=180,
                           env=self.env, cwd=self.ws.root)
        assert r.returncode == 0, r.stderr

    def start(self) -> None:
        import threading
        self.proc = subprocess.Popen([str(self.bin), "serve", "--config", str(self.cfg)], env=self.env,
                                     cwd=self.ws.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        ready = threading.Event()

        def read_out() -> None:
            for line in self.proc.stdout:
                self.lines.append(line.strip())
                if line.startswith("ready "):
                    ready.set()

        threading.Thread(target=read_out, daemon=True).start()
        threading.Thread(target=lambda: self.err.extend(self.proc.stderr), daemon=True).start()
        assert ready.wait(120), f"{self.name} never printed ready: {self.lines} {''.join(self.err)}"

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            if os.name == "nt":             # no SIGINT for a child on Windows (send_signal refuses it): end it
                self.proc.terminate()
            else:
                self.proc.send_signal(signal.SIGINT)
            try:
                self.proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        if self.proc is not None:
            for pipe in (self.proc.stdout, self.proc.stderr):      # the reader threads end at EOF
                if pipe:
                    pipe.close()
        pid_file = self.state / "pgdata" / "postmaster.pid"      # a server that was killed leaves its Postgres
        try:
            pid = int(pid_file.read_text().splitlines()[0])
        except (OSError, ValueError, IndexError):
            return
        try:
            os.kill(pid, signal.SIGINT)
        except OSError:
            return
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except OSError:
                return
            time.sleep(0.1)
        os.kill(pid, signal.SIGKILL)

    def installed_version(self) -> str:
        out = subprocess.run([str(self.venv / "bin" / "python"), "-I", "-c",
                              "import dockitchen; print(dockitchen.__version__); print(dockitchen.__file__)"],
                             capture_output=True, text=True, check=True).stdout.split("\n")
        assert str(self.venv) in out[1], out            # imported from the venv's site-packages, not this checkout
        return out[0]


@pytest.fixture
def two_instances(tmp_path_factory):
    from server.harness import free_port
    base = tmp_path_factory.mktemp("two")
    dist = base / "dist"
    built = subprocess.run(["uv", "build", "--wheel", "--out-dir", str(dist), str(ROOT)], capture_output=True,
                           text=True, timeout=600)
    assert built.returncode == 0, built.stderr
    (wheel,) = dist.glob("dockitchen-*.whl")
    venvs = {}
    for name in ("team", "chris"):
        v = base / f"venv-{name}"
        subprocess.run(["uv", "venv", "-q", "--python", sys.executable, str(v)], check=True, capture_output=True)
        r = subprocess.run(["uv", "pip", "install", "-q", "--python", str(v / "bin" / "python"), str(wheel)],
                           capture_output=True, text=True, timeout=900)      # a wheel, not an editable install
        assert r.returncode == 0, r.stderr
        venvs[name] = v
    ports = base / "ports"
    made: list[Instance] = []
    try:
        for name in ("team", "chris"):
            made.append(Instance(name, venvs[name], base, free_port(), ports))
        for inst in made:
            inst.seed_owner()
        for inst in made:
            inst.start()
        yield {i.name: i for i in made}
    finally:
        for inst in made:
            inst.stop()


def _oauth_token(inst: Instance, cookies: str, csrf: str) -> str:
    """An access token for the owner of `inst`, through its own register, consent and token endpoints."""
    from server.mcp_helpers import CSRF, REDIRECT, VERIFIER, s256
    from urllib.parse import parse_qs, urlparse
    with httpx.Client(base_url=inst.url, timeout=30) as c:
        r = c.post("/oauth/register", json={"client_name": "Claude Code (two)", "redirect_uris": [REDIRECT],
                                            "token_endpoint_auth_method": "none"})
        assert r.status_code == 201, r.text
        cid = r.json()["client_id"]
        params = {"response_type": "code", "client_id": cid, "redirect_uri": REDIRECT, "state": "st",
                  "code_challenge": s256(VERIFIER), "code_challenge_method": "S256", "resource": inst.url + "/mcp"}
        r = c.post("/oauth/authorize", json={**params, "decision": "allow"},
                   headers={"Cookie": cookies, "Origin": inst.url, CSRF: csrf})
        assert r.status_code == 200, r.text
        code = parse_qs(urlparse(r.json()["redirect"]).query)["code"][0]
        r = c.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
                                         "code_verifier": VERIFIER, "client_id": cid, "resource": inst.url + "/mcp"})
        assert r.status_code == 200, r.text
        return r.json()["access_token"]


async def _sdk_listing(inst: Instance, token: str) -> tuple[str, list[str]]:
    from server.mcp_helpers import sdk_session
    async with sdk_session(inst.url, token) as (session, init):
        res = await session.call_tool("list_documents", {})
        return init.serverInfo.name, [d["name"] for d in res.structuredContent["documents"]]


@pytest.mark.slow
def test_two_instances_side_by_side(two_instances):
    import asyncio
    from app.http import get
    from app.http import Session
    team, chris = two_instances["team"], two_instances["chris"]
    assert team.port != chris.port and team.state != chris.state and team.ws.root != chris.ws.root

    from app.http import sign_in_raw
    t_cookies, t_csrf = sign_in_raw(team.port)
    # 1. a browser signed in to `team` is not signed in to `chris` (cookies are per host, not per port: the jar
    #    holds team's cookies when chris is asked; their names carry the instance)
    assert get(Session(team.port, t_cookies, t_csrf), "/api/documents").status == 200
    assert "dk_team_session" in t_cookies and "dk_chris_session" not in t_cookies
    assert get(Session(chris.port, t_cookies, t_csrf), "/api/documents").status == 401
    c_cookies, c_csrf = sign_in_raw(chris.port)
    assert "dk_chris_session" in c_cookies
    assert get(Session(chris.port, f"{t_cookies}; {c_cookies}", c_csrf), "/api/documents").status == 200

    # 2. each one's templates and documents are its own
    def names(inst, cookies, csrf):
        s = Session(inst.port, cookies, csrf)
        docs = {d["doc"] for d in get(s, "/api/documents").json()["documents"]}
        templates = {t["name"] for t in get(s, "/api/templates").json()["templates"]}
        return docs, templates
    t_docs, t_tpls = names(team, t_cookies, t_csrf)
    c_docs, c_tpls = names(chris, c_cookies, c_csrf)
    assert "only-team-doc" in t_docs and "only-chris-doc" not in t_docs
    assert "only-chris-doc" in c_docs and "only-team-doc" not in c_docs
    assert "only-team" in t_tpls and "only-chris" not in t_tpls
    assert "only-chris" in c_tpls and "only-team" not in c_tpls

    # 3. an SDK MCP client on each lists that instance's documents under its own server name
    t_token, c_token = _oauth_token(team, t_cookies, t_csrf), _oauth_token(chris, c_cookies, c_csrf)
    t_name, t_listed = asyncio.run(_sdk_listing(team, t_token))
    c_name, c_listed = asyncio.run(_sdk_listing(chris, c_token))
    assert (t_name, c_name) == ("dockitchen-team", "dockitchen-chris")
    assert "only-team-doc" in t_listed and "only-chris-doc" not in t_listed
    assert "only-chris-doc" in c_listed and "only-team-doc" not in c_listed

    # 4. a team token is refused by chris
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
    for inst, token, other in ((chris, t_token, team), (team, c_token, chris)):
        r = httpx.post(inst.url + "/mcp", json=init, headers={"Accept": ACCEPT, "Authorization": f"Bearer {token}"},
                       timeout=30)
        assert r.status_code == 401, (other.name, r.status_code, r.text)

    # 5. each /api/version names its own instance and the version installed in its own venv
    for inst in (team, chris):
        v = httpx.get(inst.url + "/api/version", timeout=30).json()
        assert v == {"version": inst.installed_version(), "instance": inst.name, "draining": False}, v
